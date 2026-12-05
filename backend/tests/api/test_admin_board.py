"""Табло администратора: GET /events/{event_id}/admin/board (M-03b)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Application, ApplicationStatus, Event, Trip, TripStatus, User
from tests.api.conftest import USER_TELEGRAM_ID, auth_headers
from tests.factories import (
    get_location,
    make_application,
    make_event,
    make_membership,
    make_trip,
    make_user,
)
from tests.helpers.contract import assert_contract

MISSING_ID = "6f1b7a52-3c9e-4f5a-9d44-1a2b3c4d5e6f"
BOARD_PATH = "/events/{event_id}/admin/board"
PARTICIPANTS_PATH = "/events/{event_id}/admin/participants"
ADMIN_TELEGRAM_ID = 600
BASE = datetime(2026, 11, 12, 5, 5, tzinfo=UTC)


async def get_board(
    client: AsyncClient,
    event_id: uuid.UUID | str,
    telegram_id: int = ADMIN_TELEGRAM_ID,
    params: Any = None,
) -> Response:
    response = await client.get(
        f"/events/{event_id}/admin/board", params=params, headers=auth_headers(telegram_id)
    )
    assert_contract(response, "GET", BOARD_PATH)
    return response


@pytest.fixture
async def admin(db_session: AsyncSession) -> User:
    return await make_user(db_session, telegram_id=ADMIN_TELEGRAM_ID, first_name="Ivan")


@pytest.fixture
async def event(db_session: AsyncSession, admin: User) -> Event:
    return await make_event(db_session, admin_id=admin.id)


async def trip_at(session: AsyncSession, event: Event, minutes: int = 0, **kw: Any) -> Trip:
    return await make_trip(
        session, event_id=event.id, scheduled_arrival=BASE + timedelta(minutes=minutes), **kw
    )


async def person(session: AsyncSession, event: Event, name: str) -> User:
    user = await make_user(session, first_name=name, phone=f"+7999{name}")
    await make_membership(session, event_id=event.id, user_id=user.id)
    return user


async def applied(
    session: AsyncSession,
    event: Event,
    name: str,
    trip: Trip,
    status: ApplicationStatus = ApplicationStatus.SEARCHING,
    **kw: Any,
) -> Application:
    """Заявка участника группы на конкретный рейс."""
    user = await person(session, event, name)
    return await make_application(
        session, event_id=event.id, user_id=user.id, trip_id=trip.id, status=status, **kw
    )


# ---------------------------------------------------------------- доступ


async def test_unknown_event_gets_404(api_client: AsyncClient, admin: User) -> None:
    response = await api_client.get(
        f"/events/{MISSING_ID}/admin/board", headers=auth_headers(ADMIN_TELEGRAM_ID)
    )

    assert response.status_code == 404
    assert_contract(response, "GET", BOARD_PATH)


async def test_stranger_gets_404(api_client: AsyncClient, event: Event, other_user: User) -> None:
    assert (await get_board(api_client, event.id, 43)).status_code == 404


async def test_member_gets_403(
    api_client: AsyncClient, db_session: AsyncSession, event: Event, user: User
) -> None:
    await make_membership(db_session, event_id=event.id, user_id=user.id)

    response = await api_client.get(
        f"/events/{event.id}/admin/board", headers=auth_headers(USER_TELEGRAM_ID)
    )

    assert response.status_code == 403
    assert_contract(response, "GET", BOARD_PATH)


async def test_requires_auth(api_client: AsyncClient) -> None:
    response = await api_client.get(BOARD_PATH.format(event_id=MISSING_ID))

    assert response.status_code == 401
    assert_contract(response, "GET", BOARD_PATH)


# ---------------------------------------------------------------- рейсы и люди


async def test_empty_group(api_client: AsyncClient, event: Event) -> None:
    response = await get_board(api_client, event.id)

    assert response.status_code == 200
    data = response.json()
    assert data["trips"] == []
    assert data["counters"] == {
        "expected": 0,
        "searching": 0,
        "assigned": 0,
        "solo": 0,
        "at_meeting_point": 0,
        "departed": 0,
    }


async def test_people_counts_companions_and_skips_cancelled(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    trip = await trip_at(db_session, event, 0)
    ann = await applied(db_session, event, "Ann", trip, with_companion=True)
    bob = await applied(db_session, event, "Bob", trip, ApplicationStatus.SOLO)
    await applied(db_session, event, "Cat", trip, ApplicationStatus.CANCELLED, with_companion=True)
    dan = await applied(db_session, event, "Dan", trip)

    response = await get_board(api_client, event.id)

    assert response.status_code == 200
    trips = response.json()["trips"]
    assert len(trips) == 1
    board_trip = trips[0]
    assert board_trip["trip"]["id"] == str(trip.id)
    # Ann со спутником = 2, Bob solo = 1, Dan = 1; отменённая Cat не в счёте
    assert board_trip["people"] == 4
    assert set(board_trip["application_ids"]) == {str(ann.id), str(bob.id), str(dan.id)}


async def test_trip_without_applications(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    trip = await trip_at(db_session, event, 5)

    response = await get_board(api_client, event.id)

    assert response.status_code == 200
    trips = response.json()["trips"]
    assert [t["trip"]["id"] for t in trips] == [str(trip.id)]
    assert trips[0]["people"] == 0
    assert trips[0]["application_ids"] == []


async def test_other_group_same_trip_number_not_mixed(
    api_client: AsyncClient, db_session: AsyncSession, event: Event, admin: User
) -> None:
    trip = await trip_at(db_session, event, 0, number="SU1234")
    ann = await applied(db_session, event, "Ann", trip)

    other = await make_event(db_session, admin_id=admin.id)
    foreign = await make_trip(db_session, event_id=other.id, number="SU1234")
    await applied(db_session, other, "Alien", foreign, with_companion=True)

    response = await get_board(api_client, event.id)

    assert response.status_code == 200
    trips = response.json()["trips"]
    assert [t["trip"]["id"] for t in trips] == [str(trip.id)]
    assert trips[0]["application_ids"] == [str(ann.id)]
    assert trips[0]["people"] == 1


async def test_order_by_effective_arrival(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    late = await trip_at(db_session, event, 200)
    early = await make_trip(
        db_session,
        event_id=event.id,
        scheduled_arrival=BASE + timedelta(minutes=150),
        estimated_arrival=BASE + timedelta(minutes=1),
    )
    middle = await trip_at(db_session, event, 100)

    response = await get_board(api_client, event.id)

    assert [t["trip"]["id"] for t in response.json()["trips"]] == [
        str(early.id),
        str(middle.id),
        str(late.id),
    ]


# ---------------------------------------------------------------- фильтры рейсов


async def test_filter_keeps_only_matching_status(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    scheduled = await trip_at(db_session, event, 0)
    await applied(db_session, event, "Ann", scheduled)
    delayed = await trip_at(db_session, event, 30, status=TripStatus.DELAYED)
    bob = await applied(db_session, event, "Bob", delayed)

    response = await get_board(api_client, event.id, params={"trip_status": "delayed"})

    assert response.status_code == 200
    trips = response.json()["trips"]
    assert [t["trip"]["id"] for t in trips] == [str(delayed.id)]
    assert trips[0]["people"] == 1
    assert trips[0]["application_ids"] == [str(bob.id)]


async def test_filter_accepts_multiple_statuses(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    scheduled = await trip_at(db_session, event, 0)
    await trip_at(db_session, event, 30, status=TripStatus.DELAYED)
    cancelled = await trip_at(db_session, event, 60, status=TripStatus.CANCELLED)
    await trip_at(db_session, event, 90, status=TripStatus.LANDED)

    response = await get_board(
        api_client, event.id, params={"trip_status": ["scheduled", "cancelled"]}
    )

    assert response.status_code == 200
    assert {t["trip"]["id"] for t in response.json()["trips"]} == {
        str(scheduled.id),
        str(cancelled.id),
    }


async def test_invalid_trip_status_is_422(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    await trip_at(db_session, event, 0)

    response = await get_board(api_client, event.id, params={"trip_status": "bogus"})

    assert response.status_code == 422


async def test_filter_by_arrival_location(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    svo = (await get_location(db_session, "SVO")).id
    to_svo = await trip_at(db_session, event, 0)  # рейс по умолчанию прибывает в SVO
    ann = await applied(db_session, event, "Ann", to_svo)
    dme = (await get_location(db_session, "DME")).id
    to_dme = await trip_at(db_session, event, 30, arrival_location_id=dme)
    ben = await applied(db_session, event, "Ben", to_dme)
    unfiltered = (await get_board(api_client, event.id)).json()

    by_svo = await get_board(api_client, event.id, params={"arrival_location_id": str(svo)})
    by_dme = await get_board(api_client, event.id, params={"arrival_location_id": str(dme)})

    assert [t["trip"]["id"] for t in by_svo.json()["trips"]] == [str(to_svo.id)]
    assert by_svo.json()["trips"][0]["application_ids"] == [str(ann.id)]
    assert [t["trip"]["id"] for t in by_dme.json()["trips"]] == [str(to_dme.id)]
    assert by_dme.json()["trips"][0]["people"] == 1
    assert by_dme.json()["trips"][0]["application_ids"] == [str(ben.id)]
    # counters считают всю группу и фильтром не меняются
    assert by_svo.json()["counters"] == by_dme.json()["counters"] == unfiltered["counters"]


async def test_invalid_arrival_location_is_422(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    await trip_at(db_session, event, 0)

    response = await get_board(api_client, event.id, params={"arrival_location_id": "not-a-uuid"})

    assert response.status_code == 422


# ---------------------------------------------------------------- counters


async def test_counters_match_participants(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    t1 = await trip_at(db_session, event, 0)
    await applied(db_session, event, "Ann", t1, with_companion=True)
    await applied(db_session, event, "Bob", t1, ApplicationStatus.SOLO)
    t2 = await trip_at(db_session, event, 30)
    await applied(db_session, event, "Cat", t2, ApplicationStatus.CANCELLED, with_companion=True)
    await applied(db_session, event, "Dan", t2)

    board = (await get_board(api_client, event.id)).json()
    participants = await api_client.get(
        f"/events/{event.id}/admin/participants", headers=auth_headers(ADMIN_TELEGRAM_ID)
    )
    assert_contract(participants, "GET", PARTICIPANTS_PATH)

    # Ann = 2, Bob = 1, Dan = 1; отменённая Cat не в expected
    assert board["counters"] == participants.json()["counters"]
    assert board["counters"]["expected"] == 4
