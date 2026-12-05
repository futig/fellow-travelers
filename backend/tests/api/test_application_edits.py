"""Правка назначенной заявки и исправление «Уехал» (M-02).

Назначенная заявка меняется без 409: совместимая с попутчиками правка остаётся в трансфере,
несовместимая выходит из него и снова ищет, `seek_companions=false` уводит в solo. Отметка
«Уехал» отменяется `departed=false`: назад в активный совместимый трансфер, иначе в поиск;
уехавший трансфер не восстанавливается, solo остаётся solo. Каждый мутационный шаг проверяется
на инварианты подбора (`assert_invariants` из e2e-сценария). `assert_invariants` делает
`expire_all`, поэтому после него читаются id, захваченные заранее, а не атрибуты ORM.
"""

import uuid
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Event, TransferStatus, Trip, User
from app.services.jobs import JobOutcome, process_next
from tests.api.conftest import USER_TELEGRAM_ID, auth_headers
from tests.api.test_applications import (
    BASE_ARRIVAL,
    apply,
    body,
    error_code,
    join,
    put_app,
    transfer_status,
)
from tests.api.test_trips import patch_trip
from tests.e2e.test_pre_mvp import assert_invariants
from tests.factories import make_event, make_membership, make_trip, make_user
from tests.helpers.audit_replay import assert_history_matches_transfers, audit_rows
from tests.helpers.contract import assert_contract
from tests.helpers.jobs import jobs_of, shared_session_factory

MATE_TELEGRAM_ID = 101
THIRD_TELEGRAM_ID = 102
ADMIN_TELEGRAM_ID = 500
APP_PATH = "/events/{event_id}/my-application"


# ---------------------------------------------------------------- хелперы


async def arrival_trip(session: AsyncSession, event: Event, minutes: int = 0) -> Trip:
    """Рейс прилёта в SVO через `minutes` после базового времени."""
    return await make_trip(
        session, event_id=event.id, scheduled_arrival=BASE_ARRIVAL + timedelta(minutes=minutes)
    )


async def get_application(
    client: AsyncClient, event_id: uuid.UUID, telegram_id: int = USER_TELEGRAM_ID
) -> dict[str, Any]:
    response = await client.get(
        f"/events/{event_id}/my-application", headers=auth_headers(telegram_id)
    )
    assert_contract(response, "GET", APP_PATH)
    data: dict[str, Any] = response.json()
    return data


async def set_marks(
    client: AsyncClient,
    event_id: uuid.UUID,
    payload: dict[str, Any],
    telegram_id: int = USER_TELEGRAM_ID,
) -> Response:
    """Отметки без локальной проверки целостности: она не знает про уехавший трансфер-«остаток»."""
    response = await client.put(
        f"/events/{event_id}/my-application/marks", json=payload, headers=auth_headers(telegram_id)
    )
    assert_contract(response, "PUT", f"{APP_PATH}/marks")
    return response


async def my_trip(client: AsyncClient, event_id: uuid.UUID, telegram_id: int) -> dict[str, Any]:
    response = await client.get(f"/events/{event_id}/my-trip", headers=auth_headers(telegram_id))
    assert_contract(response, "GET", "/events/{event_id}/my-trip")
    data: dict[str, Any] = response.json()
    return data


async def _depart(client: AsyncClient, event_id: uuid.UUID, telegram_id: int) -> None:
    await set_marks(client, event_id, {"departed": True}, telegram_id)


@pytest.fixture
async def event(db_session: AsyncSession, user: User) -> Event:
    """Группа с чужим админом; `user` (telegram 42, с телефоном) — её участник."""
    created = await make_event(db_session)
    await make_membership(db_session, event_id=created.id, user_id=user.id)
    return created


@pytest.fixture
async def p2(db_session: AsyncSession, event: Event) -> User:
    return await join(db_session, event, MATE_TELEGRAM_ID)


@pytest.fixture
async def p3(db_session: AsyncSession, event: Event) -> User:
    return await join(db_session, event, THIRD_TELEGRAM_ID)


@pytest.fixture
async def admin(db_session: AsyncSession) -> User:
    return await make_user(db_session, telegram_id=ADMIN_TELEGRAM_ID, phone="+79990000500")


# ---------------------------------------------------------------- правка назначенной


async def test_compatible_edit_stays_assigned(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    p2: User,
) -> None:
    event_id = event.id
    await apply(api_client, db_session, event, USER_TELEGRAM_ID)
    pair = await apply(api_client, db_session, event, MATE_TELEGRAM_ID, minutes=5)
    transfer_id = pair.json()["transfer_id"]

    new_trip = await arrival_trip(db_session, event, 10)
    response = await put_app(api_client, db_session, event, body(new_trip.id))

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "assigned"
    assert data["transfer_id"] == transfer_id
    assert data["trip"]["id"] == str(new_trip.id)
    await assert_invariants(db_session, event_id)
    # попутчик видит новый рейс заявки на своём экране поездки
    view = await my_trip(api_client, event_id, MATE_TELEGRAM_ID)
    (mate_entry,) = [m for m in view["transfer"]["members"] if not m["is_me"]]
    assert mate_entry["application_id"] == data["id"]
    assert mate_entry["trip_number"] == new_trip.number


async def test_incompatible_edit_leaves_and_others_stay(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    p2: User,
    p3: User,
) -> None:
    event_id = event.id
    await apply(api_client, db_session, event, USER_TELEGRAM_ID)
    pair = await apply(api_client, db_session, event, MATE_TELEGRAM_ID)
    third = await apply(api_client, db_session, event, THIRD_TELEGRAM_ID, minutes=5)
    transfer_id = pair.json()["transfer_id"]
    assert third.json()["transfer_id"] == transfer_id

    later = await arrival_trip(db_session, event, 180)  # на 3 часа позже при ожидании 15
    response = await put_app(api_client, db_session, event, body(later.id))

    assert response.status_code == 200
    data = response.json()
    assert (data["status"], data["transfer_id"]) == ("searching", None)
    for telegram_id in (MATE_TELEGRAM_ID, THIRD_TELEGRAM_ID):
        other = await get_application(api_client, event_id, telegram_id)
        assert other["status"] == "assigned"
        assert other["transfer_id"] == transfer_id
    # изменение применено сразу, без очереди: заданий пересчёта нет
    assert await jobs_of(db_session, event_id) == []
    await assert_invariants(db_session, event_id)
    history = await audit_rows(db_session, event_id)
    assert [(row.action, row.reason, row.actor_kind) for row in history[-2:]] == [
        ("transfer_left", "incompatible_after_change", "participant"),
        ("application_updated", None, "participant"),
    ]
    assert history[-2].application_id == uuid.UUID(data["id"])
    assert set(history[-1].details["changed_fields"]) == {"trip_id", "status"}


async def test_seek_false_on_assigned_goes_solo(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    p2: User,
    p3: User,
) -> None:
    event_id = event.id
    await apply(api_client, db_session, event, USER_TELEGRAM_ID)
    pair = await apply(api_client, db_session, event, MATE_TELEGRAM_ID)
    await apply(api_client, db_session, event, THIRD_TELEGRAM_ID, minutes=5)
    transfer_id = pair.json()["transfer_id"]

    trip = await arrival_trip(db_session, event, 1)
    response = await put_app(api_client, db_session, event, body(trip.id, seek_companions=False))

    assert response.status_code == 200
    data = response.json()
    assert (data["status"], data["transfer_id"]) == ("solo", None)
    for telegram_id in (MATE_TELEGRAM_ID, THIRD_TELEGRAM_ID):
        other = await get_application(api_client, event_id, telegram_id)
        assert other["status"] == "assigned"
        assert other["transfer_id"] == transfer_id
    await assert_invariants(db_session, event_id)
    history = await audit_rows(db_session, event_id)
    assert [(row.action, row.reason, row.actor_kind) for row in history[-2:]] == [
        ("transfer_left", "go_solo", "participant"),
        ("application_updated", None, "participant"),
    ]


async def test_edit_ignores_departed_companion(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    p2: User,
    p3: User,
) -> None:
    event_id = event.id
    await apply(api_client, db_session, event, USER_TELEGRAM_ID)
    pair = await apply(api_client, db_session, event, MATE_TELEGRAM_ID)
    third = await apply(api_client, db_session, event, THIRD_TELEGRAM_ID, max_wait_minutes=240)
    transfer_id = pair.json()["transfer_id"]
    assert third.json()["transfer_id"] == transfer_id
    # 101 уехал: совместимость правки 42 решают только неуехавшие (102, ждёт до 4 часов)
    await _depart(api_client, event_id, MATE_TELEGRAM_ID)

    later = await arrival_trip(db_session, event, 180)
    response = await put_app(api_client, db_session, event, body(later.id))

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "assigned"
    assert data["transfer_id"] == transfer_id
    assert data["trip"]["id"] == str(later.id)
    await assert_invariants(db_session, event_id)


async def test_edit_after_departure_conflict(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    p2: User,
) -> None:
    event_id = event.id
    first = await apply(api_client, db_session, event, USER_TELEGRAM_ID)
    pair = await apply(api_client, db_session, event, MATE_TELEGRAM_ID, minutes=5)
    assert pair.json()["status"] == "assigned"
    await _depart(api_client, event_id, USER_TELEGRAM_ID)
    trip_id = (await arrival_trip(db_session, event, 1)).id

    response = await put_app(api_client, db_session, event, body(trip_id))

    assert response.status_code == 409
    assert error_code(response) == "ALREADY_DEPARTED"
    data = await get_application(api_client, event_id)
    assert data["trip"]["id"] == first.json()["trip"]["id"]  # без изменений
    assert data["status"] == "assigned"


# ---------------------------------------------------------------- исправление «Уехал»


async def test_undo_departure_returns_to_active_compatible_transfer(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    p2: User,
) -> None:
    event_id = event.id
    await apply(api_client, db_session, event, USER_TELEGRAM_ID)
    pair = await apply(api_client, db_session, event, MATE_TELEGRAM_ID, minutes=5)
    transfer_id = pair.json()["transfer_id"]
    await _depart(api_client, event_id, USER_TELEGRAM_ID)

    undone = await set_marks(api_client, event_id, {"departed": False})

    assert undone.status_code == 200
    data = undone.json()
    assert data["departed_at"] is None
    assert data["status"] == "assigned"
    assert data["transfer_id"] == transfer_id
    await assert_invariants(db_session, event_id)
    history = await audit_rows(db_session, event_id)
    assert [row.details for row in history[-2:]] == [
        {"at_meeting_point": False, "departed": True},
        {"at_meeting_point": False, "departed": False},
    ]


async def test_undo_departure_when_transfer_became_incompatible(
    api_client: AsyncClient,
    db_session: AsyncSession,
    user: User,
    admin: User,
) -> None:
    event = await make_event(db_session, admin_id=admin.id)
    event_id = event.id
    await make_membership(db_session, event_id=event_id, user_id=user.id)
    await join(db_session, event, MATE_TELEGRAM_ID)
    await apply(api_client, db_session, event, USER_TELEGRAM_ID)
    pair = await apply(api_client, db_session, event, MATE_TELEGRAM_ID, minutes=5)
    mate_trip_id = uuid.UUID(pair.json()["trip"]["id"])
    await _depart(api_client, event_id, USER_TELEGRAM_ID)
    # пока 42 «уехал», рейс попутчика задержали на 3 часа: воркер пересчитал, состав не совместим
    patched = await patch_trip(
        api_client,
        mate_trip_id,
        {"estimated_arrival": "2026-11-12T08:05:00+00:00"},
        ADMIN_TELEGRAM_ID,
    )
    assert patched.status_code == 200
    assert await process_next(shared_session_factory(db_session)) == JobOutcome.DONE

    undone = await set_marks(api_client, event_id, {"departed": False})

    assert undone.status_code == 200
    data = undone.json()
    assert (data["status"], data["transfer_id"]) == ("searching", None)
    mate_app = await get_application(api_client, event_id, MATE_TELEGRAM_ID)
    assert (mate_app["status"], mate_app["transfer_id"]) == ("searching", None)
    await assert_invariants(db_session, event_id)
    history = await audit_rows(db_session, event_id)
    assert [(row.action, row.reason) for row in history[-3:]] == [
        ("transfer_left", "incompatible_after_change"),  # 42 вышел при исправлении отметки
        ("transfer_left", "member_left"),  # 101 остался один
        ("transfer_dissolved", "member_left"),
    ]


async def test_undo_departure_after_transfer_departed(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    p2: User,
) -> None:
    event_id = event.id
    await apply(api_client, db_session, event, USER_TELEGRAM_ID)
    pair = await apply(api_client, db_session, event, MATE_TELEGRAM_ID, minutes=5)
    transfer_id = uuid.UUID(pair.json()["transfer_id"])
    await _depart(api_client, event_id, USER_TELEGRAM_ID)
    await _depart(api_client, event_id, MATE_TELEGRAM_ID)
    assert (await transfer_status(db_session, transfer_id)) == TransferStatus.DEPARTED
    await assert_invariants(db_session, event_id)

    undone = await set_marks(api_client, event_id, {"departed": False})

    assert undone.status_code == 200
    data = undone.json()
    assert (data["status"], data["transfer_id"]) == ("searching", None)
    # уехавший трансфер не восстановился и не сломался: попутчик остался в нём уехавшим
    mate_app = await get_application(api_client, event_id, MATE_TELEGRAM_ID)
    assert mate_app["status"] == "assigned"
    assert mate_app["transfer_id"] == str(transfer_id)
    assert mate_app["departed_at"] is not None
    assert (await transfer_status(db_session, transfer_id)) == TransferStatus.DEPARTED
    # полный инвариант «в трансфере >= 2» здесь неприменим: уехавший трансфер с одним
    # уехавшим участником — легальный остаток; составы по истории восстанавливаются
    await assert_history_matches_transfers(db_session, event_id)


async def test_undo_departure_keeps_solo(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
) -> None:
    event_id = event.id
    await apply(api_client, db_session, event, USER_TELEGRAM_ID, seek_companions=False)
    await _depart(api_client, event_id, USER_TELEGRAM_ID)

    undone = await set_marks(api_client, event_id, {"departed": False})

    assert undone.status_code == 200
    data = undone.json()
    assert (data["status"], data["departed_at"], data["transfer_id"]) == ("solo", None, None)
    await assert_invariants(db_session, event_id)


async def test_repeat_departed_is_idempotent(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    p2: User,
) -> None:
    event_id = event.id
    await apply(api_client, db_session, event, USER_TELEGRAM_ID)
    pair = await apply(api_client, db_session, event, MATE_TELEGRAM_ID, minutes=5)
    transfer_id = pair.json()["transfer_id"]
    await _depart(api_client, event_id, USER_TELEGRAM_ID)
    first = await set_marks(api_client, event_id, {"departed": True})
    moment = first.json()["departed_at"]

    again = await set_marks(api_client, event_id, {"departed": True})

    assert again.status_code == 200
    assert again.json()["departed_at"] == moment
    assert again.json()["status"] == "assigned"
    assert again.json()["transfer_id"] == transfer_id


async def test_meeting_point_after_departure_conflict(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    p2: User,
) -> None:
    event_id = event.id
    await apply(api_client, db_session, event, USER_TELEGRAM_ID)
    await apply(api_client, db_session, event, MATE_TELEGRAM_ID, minutes=5)
    departed = await set_marks(api_client, event_id, {"departed": True})

    response = await set_marks(api_client, event_id, {"at_meeting_point": True})

    assert response.status_code == 409
    assert error_code(response) == "ALREADY_DEPARTED"
    assert (await get_application(api_client, event_id))["departed_at"] == (
        departed.json()["departed_at"]
    )
