"""Уведомление о смене точек группы: PATCH /events/{id} ставит строку в `notifications`."""

import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Event, JobStatus, Notification, NotifyKind, User
from tests.api.conftest import auth_headers
from tests.factories import make_event, make_membership
from tests.helpers.contract import assert_contract

# значения по умолчанию из фабрики make_event — с ними PATCH «те же значения» ничего не меняет
MEETING_POINT = {"address": "Терминал D", "lat": 55.97, "lon": 37.41}
DESTINATION = {"address": "Отель", "lat": 55.75, "lon": 37.62}


async def event_notifications(db_session: AsyncSession, event: Event) -> list[Notification]:
    stmt = select(Notification).where(Notification.event_id == event.id)
    return list((await db_session.scalars(stmt)).all())


async def test_patch_points_enqueues_single_notification(
    api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event = await make_event(db_session, admin_id=user.id)

    response = await api_client.patch(
        f"/events/{event.id}",
        json={
            "meeting_point": {"address": "Терминал B", "lat": 55.8, "lon": 37.3},
            "destination": {"address": "Новый отель"},
        },
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert_contract(response, "PATCH", "/events/{event_id}")
    rows = await event_notifications(db_session, event)
    assert len(rows) == 1
    assert rows[0].kind == NotifyKind.EVENT_POINTS_CHANGED
    assert rows[0].status == JobStatus.PENDING
    assert rows[0].trip_id is None


async def test_patch_title_only_skips_notification(
    api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event = await make_event(db_session, admin_id=user.id)

    response = await api_client.patch(
        f"/events/{event.id}", json={"title": "Новое имя"}, headers=auth_headers()
    )

    assert response.status_code == 200
    assert_contract(response, "PATCH", "/events/{event_id}")
    assert await event_notifications(db_session, event) == []


async def test_patch_same_values_skip_notification(
    api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event = await make_event(
        db_session,
        admin_id=user.id,
        pickup_point={"address": "П2", "lat": None, "lon": None},
        meeting_instruction="У стойки информации",
    )

    response = await api_client.patch(
        f"/events/{event.id}",
        json={
            "meeting_point": MEETING_POINT,
            "pickup_point": {"address": "П2", "lat": None, "lon": None},
            "destination": DESTINATION,
            "meeting_instruction": "У стойки информации",
        },
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert_contract(response, "PATCH", "/events/{event_id}")
    assert await event_notifications(db_session, event) == []


async def test_patch_points_twice_keeps_single_notification(
    api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event = await make_event(db_session, admin_id=user.id)

    first = await api_client.patch(
        f"/events/{event.id}",
        json={"meeting_point": {"address": "Терминал B"}},
        headers=auth_headers(),
    )
    assert first.status_code == 200
    assert_contract(first, "PATCH", "/events/{event_id}")
    second = await api_client.patch(
        f"/events/{event.id}",
        json={"destination": {"address": "Другой отель"}},
        headers=auth_headers(),
    )
    assert second.status_code == 200
    assert_contract(second, "PATCH", "/events/{event_id}")

    rows = await event_notifications(db_session, event)
    assert len(rows) == 1


async def test_patch_meeting_instruction_enqueues_notification(
    api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event = await make_event(db_session, admin_id=user.id)

    response = await api_client.patch(
        f"/events/{event.id}",
        json={"meeting_instruction": "Новая инструкция"},
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert_contract(response, "PATCH", "/events/{event_id}")
    rows = await event_notifications(db_session, event)
    assert len(rows) == 1
    assert rows[0].kind == NotifyKind.EVENT_POINTS_CHANGED


async def test_patch_null_pickup_point_enqueues_notification(
    api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event = await make_event(
        db_session, admin_id=user.id, pickup_point={"address": "П2", "lat": None, "lon": None}
    )

    response = await api_client.patch(
        f"/events/{event.id}", json={"pickup_point": None}, headers=auth_headers()
    )

    assert response.status_code == 200
    assert_contract(response, "PATCH", "/events/{event_id}")
    rows = await event_notifications(db_session, event)
    assert len(rows) == 1


async def test_patch_pickup_point_from_empty_enqueues_notification(
    api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event = await make_event(db_session, admin_id=user.id)  # pickup_point пуст

    response = await api_client.patch(
        f"/events/{event.id}",
        json={"pickup_point": {"address": "Парковка П2", "lat": 55.9, "lon": 37.4}},
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert_contract(response, "PATCH", "/events/{event_id}")
    rows = await event_notifications(db_session, event)
    assert len(rows) == 1


async def test_patch_join_open_skips_notification(
    api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event = await make_event(db_session, admin_id=user.id)

    response = await api_client.patch(
        f"/events/{event.id}", json={"join_open": False}, headers=auth_headers()
    )

    assert response.status_code == 200
    assert_contract(response, "PATCH", "/events/{event_id}")
    assert await event_notifications(db_session, event) == []


async def test_patch_by_participant_is_403_without_notification(
    api_client: AsyncClient, db_session: AsyncSession, user: User, other_user: User
) -> None:
    event = await make_event(db_session, admin_id=other_user.id)
    await make_membership(db_session, event_id=event.id, user_id=user.id)

    response = await api_client.patch(
        f"/events/{event.id}",
        json={"meeting_point": {"address": "Взлом"}},
        headers=auth_headers(),
    )

    assert response.status_code == 403
    assert_contract(response, "PATCH", "/events/{event_id}")
    assert await event_notifications(db_session, event) == []


async def test_notification_references_created_event(
    api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event_id = uuid.uuid4()  # известный заранее id: фабрика может и явный
    event = await make_event(db_session, admin_id=user.id, id=event_id)

    response = await api_client.patch(
        f"/events/{event.id}",
        json={"meeting_point": {"address": "Терминал C"}},
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert_contract(response, "PATCH", "/events/{event_id}")
    rows = await event_notifications(db_session, event)
    assert len(rows) == 1
    assert rows[0].event_id == event_id
