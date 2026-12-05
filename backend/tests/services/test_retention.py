"""Правило хранения (M-06): `delete_expired_events` и часовой скан в цикле воркера.

`delete_expired_events` не коммитит — в сервисных тестах удаление живёт в транзакции
`db_session` и откатывается в конце; путь воркера (commit и метрика) проверяется на
`shared_session_factory`: коммит освобождает savepoint внешней транзакции. Время передаётся
параметром `now`, даты данных фиксированы относительно него — детерминированно.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import app.worker as worker
from app.db import get_session
from app.models import (
    Application,
    ApplicationStatus,
    AuditLog,
    BackgroundJob,
    Event,
    Membership,
    Notification,
    User,
)
from app.services.retention import RETENTION_AFTER, delete_expired_events
from tests.api.conftest import auth_headers
from tests.factories import (
    make_application,
    make_audit_log,
    make_event,
    make_job,
    make_membership,
    make_notification,
    make_user,
)
from tests.helpers.jobs import shared_session_factory
from tests.helpers.metrics import total

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
OLD_DEPARTURE = NOW - RETENTION_AFTER - timedelta(days=1)
RECENT_DEPARTURE = NOW - timedelta(days=1)
OLD_END = (NOW - RETENTION_AFTER - timedelta(days=1)).date()
LIVE_END = (NOW + timedelta(days=1)).date()
CODE = "ABC234"
ADMIN_TELEGRAM_ID = 42  # под этим telegram_id подписаны auth_headers()
TIMEOUT = 5.0

# таблицы, уходящие каскадом вместе с группой
CASCADE_TABLES: tuple[type[Any], ...] = (
    Membership,
    Application,
    AuditLog,
    BackgroundJob,
    Notification,
)


@pytest.fixture
async def api_client(app: FastAPI, db_session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """Копия фикстуры из `tests/api/conftest.py`: приложение поверх того же `db_session`."""

    async def override_session() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_session] = override_session
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test/api/v1") as c:
        yield c
    app.dependency_overrides.clear()


async def rows_for(session: AsyncSession, model: type[Any], event_id: uuid.UUID) -> int:
    """Число строк таблицы, относящихся к группе."""
    value = await session.scalar(
        select(func.count()).select_from(model).where(model.event_id == event_id)
    )
    return int(value or 0)


async def departed_event(session: AsyncSession, **kw: Any) -> Event:
    """Группа с одной заявкой, уехавшей `OLD_DEPARTURE` (или другой датой через `departed`)."""
    departure = kw.pop("departed", OLD_DEPARTURE)
    if "admin_id" not in kw:
        kw["admin_id"] = (await make_user(session)).id
    event = await make_event(session, **kw)
    await make_application(session, event_id=event.id, departed_at=departure)
    return event


# ---------------------------------------------------------------- правило (а): от отъезда


async def test_week_old_departure_deletes_group_but_not_other_or_profile(
    db_session: AsyncSession, api_client: AsyncClient
) -> None:
    """Отъезд старше недели: группа удалена целиком, вторая группа того же админа и профиль живы."""
    admin = await make_user(db_session, telegram_id=ADMIN_TELEGRAM_ID)
    old = await departed_event(
        db_session, admin_id=admin.id, invite_code=CODE, starts_on=OLD_END, ends_on=OLD_END
    )
    await make_membership(db_session, event_id=old.id, user_id=admin.id)
    await make_audit_log(db_session, event_id=old.id)
    await make_job(db_session, event_id=old.id)
    await make_notification(db_session, event_id=old.id)
    recent = await departed_event(db_session, admin_id=admin.id, departed=RECENT_DEPARTURE)
    users_before = await db_session.scalar(select(func.count()).select_from(User))
    assert users_before is not None

    assert await delete_expired_events(db_session, now=NOW) == 1

    # группа удалена: и админ, и старый код приглашения получают 404 без деталей
    detail = await api_client.get(f"/events/{old.id}", headers=auth_headers())
    assert detail.status_code == 404
    assert detail.json()["error"]["code"] == "NOT_FOUND"
    invite = await api_client.get(f"/invites/{CODE}", headers=auth_headers())
    assert invite.status_code == 404
    assert invite.json()["error"]["code"] == "INVITE_NOT_FOUND"
    for model in CASCADE_TABLES:
        assert await rows_for(db_session, model, old.id) == 0

    # вторая группа того же админа с недавним отъездом жива, включая её данные
    alive = await api_client.get(f"/events/{recent.id}", headers=auth_headers())
    assert alive.status_code == 200
    assert await rows_for(db_session, Application, recent.id) == 1
    # профиль пользователя не тронут
    users_after = await db_session.scalar(select(func.count()).select_from(User))
    assert users_after == users_before


async def test_yesterday_departure_keeps_group(db_session: AsyncSession) -> None:
    event = await departed_event(db_session, departed=RECENT_DEPARTURE)

    assert await delete_expired_events(db_session, now=NOW) == 0
    assert await db_session.get(Event, event.id) is not None


async def test_old_departure_beats_old_ends_on(db_session: AsyncSession) -> None:
    """Старый отъезд и старый `ends_on`: удаляется по правилу отъезда (а)."""
    event = await departed_event(db_session, starts_on=OLD_END - timedelta(days=2), ends_on=OLD_END)

    assert await delete_expired_events(db_session, now=NOW) == 1
    assert await db_session.get(Event, event.id) is None


async def test_recent_departure_with_old_ends_on_keeps_group(db_session: AsyncSession) -> None:
    """Отъезд был недавно, а `ends_on` давно: правило (а) не выполнено, (б) не применяется."""
    event = await departed_event(db_session, departed=RECENT_DEPARTURE, ends_on=OLD_END)

    assert await delete_expired_events(db_session, now=NOW) == 0
    assert await db_session.get(Event, event.id) is not None


async def test_departure_exactly_after_a_week_is_kept(db_session: AsyncSession) -> None:
    event = await departed_event(db_session, departed=NOW - RETENTION_AFTER)

    assert await delete_expired_events(db_session, now=NOW) == 0
    assert await db_session.get(Event, event.id) is not None


# ---------------------------------------------------------------- правило (б): от ends_on


async def test_no_departures_and_old_ends_on_deletes_group(db_session: AsyncSession) -> None:
    event = await make_event(db_session, starts_on=OLD_END - timedelta(days=2), ends_on=OLD_END)

    assert await delete_expired_events(db_session, now=NOW) == 1
    assert await db_session.get(Event, event.id) is None


async def test_no_departures_and_live_event_keeps_group(db_session: AsyncSession) -> None:
    event = await make_event(db_session, starts_on=NOW.date() - timedelta(days=1), ends_on=LIVE_END)

    assert await delete_expired_events(db_session, now=NOW) == 0
    assert await db_session.get(Event, event.id) is not None


async def test_ends_on_exactly_a_week_ago_is_kept(db_session: AsyncSession) -> None:
    ends = (NOW - RETENTION_AFTER).date()
    event = await make_event(db_session, starts_on=ends, ends_on=ends)

    assert await delete_expired_events(db_session, now=NOW) == 0
    assert await db_session.get(Event, event.id) is not None


async def test_cancelled_applications_count_as_no_departures(db_session: AsyncSession) -> None:
    """Все отменили участие (departed_at пуст): группа живёт по правилу `ends_on`."""
    event = await make_event(db_session, starts_on=OLD_END, ends_on=OLD_END)
    for _ in range(2):
        await make_application(db_session, event_id=event.id, status=ApplicationStatus.CANCELLED)

    assert await delete_expired_events(db_session, now=NOW) == 1
    assert await db_session.get(Event, event.id) is None


# ---------------------------------------------------------------- подключение в run


async def no_snapshot(session_factory: object) -> None:
    return None


async def no_jobs(session_factory: object) -> None:
    return None


async def no_notifications(session_factory: object) -> bool:
    return False


class FakeSession:
    """Сессия без БД: `delete_expired_events` подменён, `commit` — пустышка."""

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def commit(self) -> None:
        return None


def install_empty_queues(monkeypatch: pytest.MonkeyPatch, factory: object) -> None:
    monkeypatch.setattr(worker, "get_session_factory", lambda: factory)
    monkeypatch.setattr(worker, "observe_queue", no_snapshot)
    monkeypatch.setattr(worker, "process_next", no_jobs)
    monkeypatch.setattr(worker, "has_pending_notification", no_notifications)


async def test_worker_commits_deletion_and_increments_metric(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Часовой скан воркера: удаление закоммичено, счётчик `ft_events_deleted_total` вырос."""
    admin = await make_user(db_session)
    event = await departed_event(db_session, admin_id=admin.id)
    deleted_seen = asyncio.Event()

    async def real_delete(session: AsyncSession) -> int:
        deleted = await delete_expired_events(session)
        deleted_seen.set()
        return deleted

    install_empty_queues(monkeypatch, shared_session_factory(db_session))
    monkeypatch.setattr(worker, "delete_expired_events", real_delete)
    counter_before = total("ft_events_deleted_total")
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        worker.run(stop, poll_interval=60, flight_provider_factory=lambda: None)
    )

    await asyncio.wait_for(deleted_seen.wait(), TIMEOUT)
    stop.set()
    await asyncio.wait_for(task, TIMEOUT)

    assert total("ft_events_deleted_total") == counter_before + 1
    # commit прошёл: удаление видно из сессии теста, а не только из транзакции скана
    still_there = await db_session.scalar(
        select(Event.id).where(Event.id == event.id).execution_options(populate_existing=True)
    )
    assert still_there is None


async def test_worker_scans_retention_on_first_pass_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Первый проход делает скан хранения, повторные в течение часа — нет."""
    passes: list[int] = []

    async def counting_snapshot(session_factory: object) -> None:
        passes.append(1)

    scans: list[object] = []

    async def fake_delete(session: object) -> int:
        scans.append(session)
        return 0

    install_empty_queues(monkeypatch, FakeSession)
    monkeypatch.setattr(worker, "observe_queue", counting_snapshot)
    monkeypatch.setattr(worker, "delete_expired_events", fake_delete)
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        worker.run(stop, poll_interval=0.01, flight_provider_factory=lambda: None)
    )

    for _ in range(300):
        if len(passes) >= 3:
            break
        await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, TIMEOUT)

    assert len(passes) >= 3  # цикл тикал несколько раз...
    assert len(scans) == 1  # ...а скан хранения выполнился один раз — на первом проходе


async def test_worker_retention_error_does_not_break_the_loop(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Сбой скана хранения пишется на WARNING и цикл продолжает тикать."""
    passes: list[int] = []

    async def counting_snapshot(session_factory: object) -> None:
        passes.append(1)

    async def broken_delete(session: object) -> int:
        raise ConnectionError("db is down")

    install_empty_queues(monkeypatch, FakeSession)
    monkeypatch.setattr(worker, "observe_queue", counting_snapshot)
    monkeypatch.setattr(worker, "delete_expired_events", broken_delete)
    caplog.set_level(logging.WARNING)
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        worker.run(stop, poll_interval=0.01, flight_provider_factory=lambda: None)
    )

    for _ in range(300):
        if len(passes) >= 3:
            break
        await asyncio.sleep(0.01)
    assert not task.done()  # сбой скана не завершил воркер
    stop.set()
    await asyncio.wait_for(task, TIMEOUT)

    assert len(passes) >= 2  # после сбоя цикл продолжился
    (record,) = [
        r for r in caplog.records if r.name == worker.__name__ and r.levelno == logging.WARNING
    ]
    assert record.exc_info is not None
    assert record.exc_info[0] is ConnectionError


def test_retention_after_is_a_week() -> None:
    assert timedelta(days=7) == RETENTION_AFTER
