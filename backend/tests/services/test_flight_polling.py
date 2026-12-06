"""Опрос рейсов у поставщика воркером: `poll_after`, `poll_due_trips` и подключение в `run`.

`poll_due_trips` работает в своих сессиях на общем соединении теста (`shared_session_factory`),
поэтому данные `db_session` ему видны, а в конце всё откатывается. Поставщик — фейк, считающий
вызовы `fetch`: повтор скана после недоступности проверяется честно, без сети и часов.
"""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import app.worker as worker
from app.flights import FlightInfo, ProviderUnavailableError
from app.models import (
    ActorKind,
    Application,
    ApplicationStatus,
    AuditAction,
    AuditReason,
    Event,
    JobKind,
    JobStatus,
    Notification,
    NotifyKind,
    Trip,
    TripSource,
    TripStatus,
)
from app.services import flights as flights_service
from app.services.flights import poll_after, poll_due_trips
from app.services.jobs import JobOutcome, process_next
from app.services.matching import match_application
from tests.factories import make_application, make_event, make_trip, make_user
from tests.helpers.audit_replay import audit_rows
from tests.helpers.jobs import jobs_of, shared_session_factory
from tests.helpers.metrics import sample

DEPARTURE = datetime(2026, 11, 12, 2, 30, tzinfo=UTC)
ARRIVAL = datetime(2026, 11, 12, 5, 5, tzinfo=UTC)
DELAYED_ARRIVAL = datetime(2026, 11, 12, 6, 30, tzinfo=UTC)
SHIFTED_ARRIVAL = datetime(2026, 11, 12, 5, 40, tzinfo=UTC)
NOW = datetime(2026, 11, 12, 1, 30, tzinfo=UTC)  # за час до вылета: интервал 15 минут
OLD_UPDATED = datetime(2026, 11, 12, 1, 0, tzinfo=UTC)  # NOW − 30 минут: дью для всех интервалов
ADMIN_TELEGRAM_ID = 700
TIMEOUT = 5.0


@pytest.fixture(autouse=True)
def reset_poll_backoff() -> Iterator[None]:
    """Бэкофф опроса — память процесса: тест начинается и кончается без чужих пауз."""
    flights_service._poll_backoff_until.clear()
    flights_service._poll_backoff_failures.clear()
    yield
    flights_service._poll_backoff_until.clear()
    flights_service._poll_backoff_failures.clear()


@pytest.fixture
async def event(db_session: AsyncSession) -> Event:
    return await make_event(db_session)


class FakeProvider:
    """Фейковый поставщик: отдаёт заготовленные данные по `provider_ref` и считает вызовы."""

    def __init__(
        self,
        flights: dict[str, FlightInfo | None] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.flights = flights if flights is not None else {}
        self.error = error
        self.fetch_calls: list[str] = []

    async def search(self, number: str, on_date: date) -> list[FlightInfo]:
        return []

    async def fetch(self, provider_ref: str) -> FlightInfo | None:
        self.fetch_calls.append(provider_ref)
        if self.error is not None:
            raise self.error
        result: FlightInfo | None = self.flights.get(provider_ref)
        return result


class _StubProvider:
    """Пустой поставщик для цикла воркера: `poll_due_trips` подменён, до данных не доходит."""

    async def search(self, number: str, on_date: date) -> list[FlightInfo]:
        return []

    async def fetch(self, provider_ref: str) -> FlightInfo | None:
        return None


def flight_info(
    *,
    provider_ref: str = "ref-1",
    scheduled_departure: datetime = DEPARTURE,
    scheduled_arrival: datetime = ARRIVAL,
    estimated_arrival: datetime | None = None,
    status: TripStatus = TripStatus.SCHEDULED,
) -> FlightInfo:
    return FlightInfo(
        provider_ref=provider_ref,
        departure_code="SVX",
        arrival_code="SVO",
        scheduled_departure=scheduled_departure,
        scheduled_arrival=scheduled_arrival,
        estimated_arrival=estimated_arrival,
        status=status,
    )


async def provider_trip(session: AsyncSession, event: Event, **kw: Any) -> Trip:
    """Provider-рейс с устаревшим `updated_at`: дью для всех интервалов при `NOW`."""
    kw.setdefault("source", TripSource.PROVIDER)
    kw.setdefault("provider_ref", "ref-1")
    kw.setdefault("updated_at", OLD_UPDATED)
    return await make_trip(session, event_id=event.id, **kw)


async def fresh_trip(session: AsyncSession, trip_id: uuid.UUID) -> Trip:
    stmt = select(Trip).where(Trip.id == trip_id).execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one()


async def trip_changed_of(session: AsyncSession, event_id: uuid.UUID) -> list[Notification]:
    stmt = (
        select(Notification)
        .where(Notification.event_id == event_id, Notification.kind == NotifyKind.TRIP_CHANGED)
        .order_by(Notification.created_at, Notification.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(stmt)).all())


# ---------------------------------------------------------------- poll_after


@pytest.mark.parametrize(
    ("status", "updated_at", "now", "expected"),
    [
        # ровно 24 часа до вылета — интервал ещё часовой (1 ч − порог «не пора»)
        pytest.param(
            TripStatus.SCHEDULED,
            datetime(2026, 11, 11, 1, 30, tzinfo=UTC),
            datetime(2026, 11, 11, 2, 30, tzinfo=UTC),
            True,
            id="at-24h-hour-interval-due",
        ),
        pytest.param(
            TripStatus.SCHEDULED,
            datetime(2026, 11, 11, 1, 30, 1, tzinfo=UTC),
            datetime(2026, 11, 11, 2, 30, tzinfo=UTC),
            False,
            id="at-24h-hour-interval-not-due",
        ),
        # чуть меньше суток — получасовой интервал
        pytest.param(
            TripStatus.SCHEDULED,
            datetime(2026, 11, 11, 2, 0, 1, tzinfo=UTC),
            datetime(2026, 11, 11, 2, 30, 1, tzinfo=UTC),
            True,
            id="just-under-24h-half-hour-interval-due",
        ),
        pytest.param(
            TripStatus.SCHEDULED,
            datetime(2026, 11, 11, 2, 0, 2, tzinfo=UTC),
            datetime(2026, 11, 11, 2, 30, 1, tzinfo=UTC),
            False,
            id="just-under-24h-half-hour-interval-not-due",
        ),
        # ровно 6 часов — ещё получасовой интервал
        pytest.param(
            TripStatus.SCHEDULED,
            datetime(2026, 11, 11, 20, 0, tzinfo=UTC),
            datetime(2026, 11, 11, 20, 30, tzinfo=UTC),
            True,
            id="at-6h-half-hour-interval-due",
        ),
        pytest.param(
            TripStatus.SCHEDULED,
            datetime(2026, 11, 11, 20, 0, 1, tzinfo=UTC),
            datetime(2026, 11, 11, 20, 30, tzinfo=UTC),
            False,
            id="at-6h-half-hour-interval-not-due",
        ),
        # чуть меньше 6 часов — пятнадцатиминутный интервал
        pytest.param(
            TripStatus.SCHEDULED,
            datetime(2026, 11, 11, 20, 15, 1, tzinfo=UTC),
            datetime(2026, 11, 11, 20, 30, 1, tzinfo=UTC),
            True,
            id="just-under-6h-quarter-hour-interval-due",
        ),
        pytest.param(
            TripStatus.SCHEDULED,
            datetime(2026, 11, 11, 20, 15, 2, tzinfo=UTC),
            datetime(2026, 11, 11, 20, 30, 1, tzinfo=UTC),
            False,
            id="just-under-6h-quarter-hour-interval-not-due",
        ),
        # в полёте пятнадцатиминутный ритм включается за полчаса до расчётного прибытия
        pytest.param(
            TripStatus.DEPARTED,
            OLD_UPDATED,
            datetime(2026, 11, 12, 4, 34, 59, tzinfo=UTC),
            False,
            id="departed-before-half-hour-window",
        ),
        pytest.param(
            TripStatus.DEPARTED,
            datetime(2026, 11, 12, 4, 20, tzinfo=UTC),
            datetime(2026, 11, 12, 4, 35, tzinfo=UTC),
            True,
            id="departed-at-half-hour-window-due",
        ),
        pytest.param(
            TripStatus.DEPARTED,
            datetime(2026, 11, 12, 4, 20, 1, tzinfo=UTC),
            datetime(2026, 11, 12, 4, 35, tzinfo=UTC),
            False,
            id="departed-at-half-hour-window-recently-polled",
        ),
        pytest.param(
            TripStatus.LANDED,
            OLD_UPDATED,
            datetime(2026, 11, 12, 4, 35, tzinfo=UTC),
            False,
            id="landed-never",
        ),
        pytest.param(
            TripStatus.CANCELLED,
            OLD_UPDATED,
            datetime(2026, 11, 12, 4, 35, tzinfo=UTC),
            False,
            id="cancelled-never",
        ),
        # через два часа после расчётного прибытия обновления прекращены
        pytest.param(
            TripStatus.SCHEDULED,
            OLD_UPDATED,
            datetime(2026, 11, 12, 7, 5, 1, tzinfo=UTC),
            False,
            id="past-arrival-plus-two-hours",
        ),
        pytest.param(
            TripStatus.DEPARTED,
            OLD_UPDATED,
            datetime(2026, 11, 12, 7, 5, 1, tzinfo=UTC),
            False,
            id="past-arrival-plus-two-hours-departed-too",
        ),
        # граница строгая: ровно +2 часа ещё опрашивается по остаточному интервалу
        pytest.param(
            TripStatus.SCHEDULED,
            datetime(2026, 11, 12, 6, 50, tzinfo=UTC),
            datetime(2026, 11, 12, 7, 5, tzinfo=UTC),
            True,
            id="exactly-arrival-plus-two-hours-due",
        ),
        # опрошенный только что рейс не дью ни для одного интервала
        pytest.param(
            TripStatus.SCHEDULED,
            datetime(2026, 11, 11, 1, 30, tzinfo=UTC),
            datetime(2026, 11, 11, 1, 30, tzinfo=UTC),
            False,
            id="freshly-updated-far",
        ),
        pytest.param(
            TripStatus.SCHEDULED,
            datetime(2026, 11, 11, 14, 30, tzinfo=UTC),
            datetime(2026, 11, 11, 14, 30, tzinfo=UTC),
            False,
            id="freshly-updated-mid",
        ),
        pytest.param(
            TripStatus.SCHEDULED,
            datetime(2026, 11, 12, 1, 30, tzinfo=UTC),
            datetime(2026, 11, 12, 1, 30, tzinfo=UTC),
            False,
            id="freshly-updated-close",
        ),
        pytest.param(
            TripStatus.DEPARTED,
            datetime(2026, 11, 12, 4, 40, tzinfo=UTC),
            datetime(2026, 11, 12, 4, 40, tzinfo=UTC),
            False,
            id="freshly-updated-departed",
        ),
    ],
)
def test_poll_after(
    status: TripStatus, updated_at: datetime, now: datetime, expected: bool
) -> None:
    assert poll_after(status, DEPARTURE, ARRIVAL, updated_at, now) is expected


# ---------------------------------------------------------------- poll_due_trips


async def test_changed_estimated_arrival_updates_trip_history_job_and_notification(
    db_session: AsyncSession, event: Event
) -> None:
    trip = await provider_trip(db_session, event)
    provider = FakeProvider(
        {"ref-1": flight_info(estimated_arrival=DELAYED_ARRIVAL, status=TripStatus.DELAYED)}
    )

    polled = await poll_due_trips(shared_session_factory(db_session), provider, now=NOW)

    assert polled == 1
    fresh = await fresh_trip(db_session, trip.id)
    assert (fresh.estimated_arrival, fresh.status) == (DELAYED_ARRIVAL, TripStatus.DELAYED)
    assert fresh.source == TripSource.PROVIDER

    (row,) = await audit_rows(db_session, event.id)
    assert (row.action, row.reason, row.actor_kind) == (
        AuditAction.TRIP_UPDATED,
        AuditReason.PROVIDER_UPDATE,
        ActorKind.SYSTEM,
    )
    assert (row.trip_id, row.actor_user_id) == (trip.id, None)
    assert row.details["changed_fields"] == ["estimated_arrival", "status"]
    assert row.details["effective_arrival_before"] == ARRIVAL.isoformat()
    assert row.details["effective_arrival_after"] == DELAYED_ARRIVAL.isoformat()

    (job,) = await jobs_of(db_session, event.id)
    assert (job.kind, job.status, job.attempts) == (
        JobKind.RECONCILE_TRIP,
        JobStatus.PENDING,
        0,
    )
    assert job.trip_id == trip.id

    (notification,) = await trip_changed_of(db_session, event.id)
    assert (notification.status, notification.trip_id) == (JobStatus.PENDING, trip.id)


async def test_same_data_moves_updated_at_and_writes_nothing(
    db_session: AsyncSession, event: Event
) -> None:
    trip = await provider_trip(
        db_session, event, estimated_arrival=DELAYED_ARRIVAL, status=TripStatus.DELAYED
    )
    provider = FakeProvider(
        {"ref-1": flight_info(estimated_arrival=DELAYED_ARRIVAL, status=TripStatus.DELAYED)}
    )
    factory = shared_session_factory(db_session)

    assert await poll_due_trips(factory, provider, now=NOW) == 1

    fresh = await fresh_trip(db_session, trip.id)
    assert (fresh.estimated_arrival, fresh.status) == (DELAYED_ARRIVAL, TripStatus.DELAYED)
    assert fresh.updated_at == NOW  # время последнего опроса сдвинуто
    assert await audit_rows(db_session, event.id) == []
    assert await jobs_of(db_session, event.id) == []
    count = await db_session.scalar(select(func.count()).select_from(Notification))
    assert count == 0

    # рейс опрошен только что: повторный скан его не берёт
    assert await poll_due_trips(factory, provider, now=NOW) == 0
    assert provider.fetch_calls == ["ref-1"]


async def test_provider_cancellation_updates_status_and_notifies(
    db_session: AsyncSession, event: Event
) -> None:
    trip = await provider_trip(
        db_session, event, estimated_arrival=DELAYED_ARRIVAL, status=TripStatus.DELAYED
    )
    provider = FakeProvider(
        {"ref-1": flight_info(estimated_arrival=None, status=TripStatus.CANCELLED)}
    )

    assert await poll_due_trips(shared_session_factory(db_session), provider, now=NOW) == 1

    fresh = await fresh_trip(db_session, trip.id)
    assert (fresh.status, fresh.estimated_arrival) == (TripStatus.CANCELLED, None)
    (row,) = await audit_rows(db_session, event.id)
    assert row.details["changed_fields"] == ["estimated_arrival", "status"]
    # расчётное прибытие откатилось к расписанию — пересчёт нужен
    (job,) = await jobs_of(db_session, event.id)
    assert (job.kind, job.trip_id) == (JobKind.RECONCILE_TRIP, trip.id)
    (notification,) = await trip_changed_of(db_session, event.id)
    assert notification.trip_id == trip.id


async def test_provider_unavailable_backs_off_and_counts_error(
    db_session: AsyncSession, event: Event
) -> None:
    trip = await provider_trip(db_session, event)
    provider = FakeProvider({}, error=ProviderUnavailableError("boom"))
    factory = shared_session_factory(db_session)
    errors_before = sample("ft_flight_polls_total", outcome="error")

    assert await poll_due_trips(factory, provider, now=NOW) == 0

    fresh = await fresh_trip(db_session, trip.id)
    assert (fresh.status, fresh.estimated_arrival) == (TripStatus.SCHEDULED, None)
    assert fresh.updated_at == OLD_UPDATED  # время опроса не двигалось: рейс остаётся дью
    assert sample("ft_flight_polls_total", outcome="error") == errors_before + 1

    # бэкофф: рейс всё ещё дью, но поставщик для него больше не вызывается
    assert await poll_due_trips(factory, provider, now=NOW) == 0
    assert provider.fetch_calls == ["ref-1"]


async def test_manual_trip_is_not_polled(db_session: AsyncSession, event: Event) -> None:
    await make_trip(db_session, event_id=event.id)  # source=manual, без provider_ref
    provider = FakeProvider({"ref-1": flight_info(estimated_arrival=DELAYED_ARRIVAL)})

    assert await poll_due_trips(shared_session_factory(db_session), provider, now=NOW) == 0
    assert provider.fetch_calls == []


async def test_manual_source_with_provider_ref_is_replaced_by_provider(
    db_session: AsyncSession, event: Event
) -> None:
    """Ручная правка provider-рейса не отменяет опрос: данные поставщика снова главные (CAP-05)."""
    trip = await provider_trip(
        db_session,
        event,
        source=TripSource.MANUAL,
        estimated_arrival=SHIFTED_ARRIVAL,
        status=TripStatus.DELAYED,
    )
    provider = FakeProvider(
        {"ref-1": flight_info(estimated_arrival=DELAYED_ARRIVAL, status=TripStatus.DELAYED)}
    )

    assert await poll_due_trips(shared_session_factory(db_session), provider, now=NOW) == 1

    fresh = await fresh_trip(db_session, trip.id)
    assert (
        fresh.estimated_arrival,
        fresh.status,
        fresh.source,
    ) == (DELAYED_ARRIVAL, TripStatus.DELAYED, TripSource.PROVIDER)
    (row,) = await audit_rows(db_session, event.id)
    assert row.details["changed_fields"] == ["estimated_arrival"]
    (notification,) = await trip_changed_of(db_session, event.id)
    assert notification.trip_id == trip.id


async def test_manual_source_flips_to_provider_without_data_change(
    db_session: AsyncSession, event: Event
) -> None:
    """Совпавшие данные не создают сообщение, но источник всё равно становится provider."""
    trip = await provider_trip(
        db_session,
        event,
        source=TripSource.MANUAL,
        estimated_arrival=DELAYED_ARRIVAL,
        status=TripStatus.DELAYED,
    )
    provider = FakeProvider(
        {"ref-1": flight_info(estimated_arrival=DELAYED_ARRIVAL, status=TripStatus.DELAYED)}
    )

    assert await poll_due_trips(shared_session_factory(db_session), provider, now=NOW) == 1

    fresh = await fresh_trip(db_session, trip.id)
    assert fresh.source == TripSource.PROVIDER
    assert fresh.updated_at == NOW
    assert await audit_rows(db_session, event.id) == []
    assert await jobs_of(db_session, event.id) == []
    assert await trip_changed_of(db_session, event.id) == []


async def test_poll_shift_then_worker_excludes_changed_member(
    db_session: AsyncSession,
) -> None:
    admin = await make_user(db_session, telegram_id=ADMIN_TELEGRAM_ID)
    event = await make_event(db_session, admin_id=admin.id)
    poll_trip = await provider_trip(db_session, event)
    other_trip = await make_trip(
        db_session,
        event_id=event.id,
        scheduled_departure=DEPARTURE + timedelta(minutes=10),
        scheduled_arrival=ARRIVAL + timedelta(minutes=10),
    )
    changed = await make_application(db_session, event_id=event.id, trip_id=poll_trip.id)
    waiting = await make_application(db_session, event_id=event.id, trip_id=other_trip.id)
    assert await match_application(db_session, waiting) is not None

    provider = FakeProvider({"ref-1": flight_info(estimated_arrival=SHIFTED_ARRIVAL)})
    assert await poll_due_trips(shared_session_factory(db_session), provider, now=NOW) == 1

    # опрос состав не пересчитывает: только задание, это дело воркера
    (job,) = await jobs_of(db_session, event.id)
    assert job.trip_id == poll_trip.id
    still = (
        await db_session.scalars(
            select(Application)
            .where(Application.event_id == event.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert {app.status for app in still} == {ApplicationStatus.ASSIGNED}

    assert await process_next(shared_session_factory(db_session)) == JobOutcome.DONE
    assert await jobs_of(db_session, event.id) == []

    apps = (
        await db_session.scalars(
            select(Application)
            .where(Application.event_id == event.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert {app.status for app in apps} == {ApplicationStatus.SEARCHING}
    assert all(app.transfer_id is None for app in apps)

    left = [
        row
        for row in await audit_rows(db_session, event.id)
        if row.action == AuditAction.TRANSFER_LEFT
        and row.reason == AuditReason.INCOMPATIBLE_AFTER_CHANGE
    ]
    assert len(left) == 1
    assert left[0].application_id == changed.id
    assert left[0].trip_id == poll_trip.id  # видно, какая правка рейса вызвала исключение
    assert left[0].job_id == job.id  # записи воркера помечены заданием


# ---------------------------------------------------------------- подключение в run


def _install_empty_queues(monkeypatch: pytest.MonkeyPatch) -> object:
    """Очереди пусты и БД не нужна: снимок, задания и уведомления подменены."""

    async def no_snapshot(session_factory: object) -> None:
        return None

    async def no_jobs(session_factory: object) -> None:
        return None

    async def no_notifications(session_factory: object) -> bool:
        return False

    factory = object()
    monkeypatch.setattr(worker, "get_session_factory", lambda: factory)
    monkeypatch.setattr(worker, "observe_queue", no_snapshot)
    monkeypatch.setattr(worker, "process_next", no_jobs)
    monkeypatch.setattr(worker, "has_pending_notification", no_notifications)
    return factory


async def test_worker_scans_flights_on_first_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = _install_empty_queues(monkeypatch)
    provider = _StubProvider()
    scanned = asyncio.Event()
    seen: list[tuple[object, _StubProvider]] = []

    async def fake_poll(session_factory: object, provider_arg: _StubProvider) -> int:
        seen.append((session_factory, provider_arg))
        scanned.set()
        return 0

    monkeypatch.setattr(worker, "poll_due_trips", fake_poll)
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        worker.run(stop, poll_interval=60, flight_provider_factory=lambda: provider)
    )

    await asyncio.wait_for(scanned.wait(), TIMEOUT)
    stop.set()
    await asyncio.wait_for(task, TIMEOUT)

    assert seen == [(factory, provider)]


async def test_worker_without_token_does_not_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_empty_queues(monkeypatch)
    factories: list[bool] = []
    polls: list[object] = []

    def factory() -> None:
        factories.append(True)
        return None

    async def fake_poll(session_factory: object, provider_arg: object) -> int:
        polls.append((session_factory, provider_arg))
        return 0

    monkeypatch.setattr(worker, "poll_due_trips", fake_poll)
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        worker.run(stop, poll_interval=0.01, flight_provider_factory=factory)
    )

    await asyncio.sleep(0.1)
    stop.set()
    await asyncio.wait_for(task, TIMEOUT)

    assert factories == [True]  # фабрика вызвана один раз при старте
    assert polls == []
