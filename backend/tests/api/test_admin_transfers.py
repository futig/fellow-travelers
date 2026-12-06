"""Ручные составы трансферов и отметки отъезда админом (M-03a, CAP-11).

Каждый ответ проверяется по контракту (`assert_contract`); после каждого мутационного шага —
инварианты БД и восстановление составов по истории (`assert_invariants` из e2e-сценария).
Трансферы в setup собираются через API, чтобы составы переносились по истории. Помощники
принимают id группы, а не ORM-объект: `assert_invariants` делает `expire_all`, и обращение
к атрибутам объектов `AsyncSession` после него требует запроса.
"""

import uuid
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ActorKind,
    Application,
    ApplicationStatus,
    AuditAction,
    AuditReason,
    Event,
    JobStatus,
    Notification,
    NotifyKind,
    Transfer,
    TransferOrigin,
    TransferStatus,
    User,
)
from app.services.matching import match_application
from tests.api.conftest import OTHER_TELEGRAM_ID, USER_TELEGRAM_ID, auth_headers
from tests.api.test_admin import ADMIN_TELEGRAM_ID, BASE
from tests.e2e.test_pre_mvp import assert_invariants
from tests.factories import (
    get_location,
    make_application,
    make_event,
    make_membership,
    make_trip,
    make_user,
)
from tests.helpers.audit_replay import audit_rows
from tests.helpers.contract import assert_contract

PARTICIPANTS_PATH = "/events/{event_id}/admin/participants"
TRANSFERS_PATH = "/events/{event_id}/admin/transfers"
MEMBERS_PATH = "/events/{event_id}/admin/transfers/{transfer_id}/members"
TRANSFER_DEPARTED_PATH = "/events/{event_id}/admin/transfers/{transfer_id}/departed"
APPLICATION_DEPARTED_PATH = "/events/{event_id}/admin/applications/{application_id}/departed"

FEW_IDS_MESSAGE = "Нужно минимум две заявки"


@pytest.fixture
async def admin(db_session: AsyncSession) -> User:
    return await make_user(db_session, telegram_id=ADMIN_TELEGRAM_ID, first_name="Ivan")


@pytest.fixture
async def event(db_session: AsyncSession, admin: User) -> Event:
    return await make_event(db_session, admin_id=admin.id)


async def call(
    client: AsyncClient,
    method: str,
    template: str,
    *,
    expect: int,
    telegram_id: int = ADMIN_TELEGRAM_ID,
    json: Any = None,
    **path: str,
) -> Response:
    """Запрос к админскому эндпоинту: статус и контракт проверяются сразу."""
    response = await client.request(
        method, template.format(**path), json=json, headers=auth_headers(telegram_id)
    )
    assert response.status_code == expect, response.text
    assert_contract(response, method, template)
    return response


async def applicant(
    session: AsyncSession,
    event_id: uuid.UUID,
    name: str,
    minutes: int,
    *,
    arrival_code: str = "SVO",
    **kw: Any,
) -> Application:
    """Участник с заявкой: его рейс прилетает в `arrival_code` через `minutes` после BASE."""
    user = await make_user(session, first_name=name, phone=f"+7999{name}")
    await make_membership(session, event_id=event_id, user_id=user.id)
    trip = await make_trip(
        session,
        event_id=event_id,
        arrival_location_id=(await get_location(session, arrival_code)).id,
        scheduled_arrival=BASE + timedelta(minutes=minutes),
    )
    return await make_application(
        session, event_id=event_id, user_id=user.id, trip_id=trip.id, **kw
    )


async def gathered(
    client: AsyncClient,
    session: AsyncSession,
    event_id: uuid.UUID,
    *names: str,
    minutes: int = 0,
    spacing: int = 10,
) -> tuple[str, list[Application]]:
    """Трансфер, собранный через API: состав переносится по истории (нужно для инвариантов)."""
    apps = [
        await applicant(session, event_id, name, minutes + i * spacing)
        for i, name in enumerate(names)
    ]
    response = await call(
        client,
        "POST",
        TRANSFERS_PATH,
        expect=201,
        event_id=str(event_id),
        json={"application_ids": [str(a.id) for a in apps]},
    )
    assert len(response.json()["members"]) == len(apps)
    return str(response.json()["id"]), apps


async def pending_notifications(session: AsyncSession, event_id: uuid.UUID) -> list[Notification]:
    """Все уведомления группы: воркер в тестах не работает, поставленные остаются pending."""
    stmt = (
        select(Notification)
        .where(Notification.event_id == event_id)
        .order_by(Notification.created_at, Notification.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(stmt)).all())


def member_ids(response: Response) -> set[str]:
    return {m["application_id"] for m in response.json()["members"]}


# ---------------------------------------------------------------- POST /admin/transfers


async def test_create_pair_from_two_searching(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk, event_id = event.id, str(event.id)
    first = await applicant(db_session, event_pk, "Ann", 0)
    second = await applicant(db_session, event_pk, "Ben", 10)
    ids = {str(first.id), str(second.id)}

    response = await call(
        api_client,
        "POST",
        TRANSFERS_PATH,
        expect=201,
        event_id=event_id,
        json={"application_ids": [str(first.id), str(second.id)]},
    )

    await assert_invariants(db_session, event_pk)
    assert member_ids(response) == ids
    assert response.json()["passengers_total"] == 2
    transfer = (
        await db_session.scalars(
            select(Transfer)
            .where(Transfer.id == uuid.UUID(response.json()["id"]))
            .execution_options(populate_existing=True)
        )
    ).one()
    assert transfer.origin == TransferOrigin.ADMIN
    assert transfer.status == TransferStatus.ACTIVE
    for application in (first, second):
        await db_session.refresh(application)
        assert application.status == ApplicationStatus.ASSIGNED
        assert application.transfer_id == transfer.id
    listed = await call(api_client, "GET", TRANSFERS_PATH, expect=200, event_id=event_id)
    assert [t["id"] for t in listed.json()] == [response.json()["id"]]


async def test_create_needs_two_unique_applications(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk, event_id = event.id, str(event.id)
    first = await applicant(db_session, event_pk, "Ann", 0)
    await applicant(db_session, event_pk, "Ben", 10)
    one_id = str(first.id)

    payloads: list[dict[str, Any]] = [
        {"application_ids": []},
        {"application_ids": [one_id]},
        {"application_ids": [one_id, one_id]},
    ]
    for payload in payloads:
        response = await call(
            api_client, "POST", TRANSFERS_PATH, expect=422, event_id=event_id, json=payload
        )
        error = response.json()["error"]
        assert error["code"] == "VALIDATION_ERROR"
        assert error["details"] == {"fields": {"application_ids": FEW_IDS_MESSAGE}}
    listed = await call(api_client, "GET", TRANSFERS_PATH, expect=200, event_id=event_id)
    assert listed.json() == []
    await assert_invariants(db_session, event_pk)


async def test_create_three_passengers_fit(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk = event.id
    solo = await applicant(db_session, event_pk, "Ann", 0, baggage_count=0)
    duo = await applicant(db_session, event_pk, "Ben", 10, with_companion=True)

    response = await call(
        api_client,
        "POST",
        TRANSFERS_PATH,
        expect=201,
        event_id=str(event_pk),
        json={"application_ids": [str(solo.id), str(duo.id)]},
    )

    await assert_invariants(db_session, event_pk)
    assert response.json()["passengers_total"] == 3


async def test_create_four_passengers_is_capacity_exceeded(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk = event.id
    first = await applicant(db_session, event_pk, "Ann", 0, with_companion=True)
    second = await applicant(db_session, event_pk, "Ben", 10, with_companion=True)

    response = await call(
        api_client,
        "POST",
        TRANSFERS_PATH,
        expect=409,
        event_id=str(event_pk),
        json={"application_ids": [str(first.id), str(second.id)]},
    )

    assert response.json()["error"]["code"] == "CAPACITY_EXCEEDED"
    await assert_invariants(db_session, event_pk)


async def test_create_three_bags_is_capacity_exceeded(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk = event.id
    first = await applicant(db_session, event_pk, "Ann", 0)
    second = await applicant(db_session, event_pk, "Ben", 5)
    third = await applicant(db_session, event_pk, "Cara", 10)
    ids = [str(first.id), str(second.id), str(third.id)]

    response = await call(
        api_client,
        "POST",
        TRANSFERS_PATH,
        expect=409,
        event_id=str(event_pk),
        json={"application_ids": ids},
    )

    assert response.json()["error"]["code"] == "CAPACITY_EXCEEDED"
    await assert_invariants(db_session, event_pk)


async def test_create_different_airports_is_incompatible(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk = event.id
    svo = await applicant(db_session, event_pk, "Ann", 0)
    dme = await applicant(db_session, event_pk, "Ben", 0, arrival_code="DME")

    response = await call(
        api_client,
        "POST",
        TRANSFERS_PATH,
        expect=409,
        event_id=str(event_pk),
        json={"application_ids": [str(svo.id), str(dme.id)]},
    )

    assert response.json()["error"]["code"] == "INCOMPATIBLE_TRANSFER"
    await assert_invariants(db_session, event_pk)


async def test_create_incompatible_wait_is_incompatible(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk = event.id
    early = await applicant(db_session, event_pk, "Ann", 0)
    late = await applicant(db_session, event_pk, "Ben", 180)

    response = await call(
        api_client,
        "POST",
        TRANSFERS_PATH,
        expect=409,
        event_id=str(event_pk),
        json={"application_ids": [str(early.id), str(late.id)]},
    )

    assert response.json()["error"]["code"] == "INCOMPATIBLE_TRANSFER"
    await assert_invariants(db_session, event_pk)


async def test_create_rejects_member_of_another_transfer(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk = event.id
    _, (busy, _) = await gathered(api_client, db_session, event_pk, "Cora", "Dora")
    free = await applicant(db_session, event_pk, "Ann", 30)

    response = await call(
        api_client,
        "POST",
        TRANSFERS_PATH,
        expect=409,
        event_id=str(event_pk),
        json={"application_ids": [str(busy.id), str(free.id)]},
    )

    assert response.json()["error"]["code"] == "INCOMPATIBLE_TRANSFER"
    await assert_invariants(db_session, event_pk)


async def test_create_rejects_departed_cancelled_and_foreign(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk, event_id = event.id, str(event.id)
    departed = await applicant(db_session, event_pk, "Dan", 0, departed_at=BASE)
    cancelled = await applicant(db_session, event_pk, "Eve", 10, status=ApplicationStatus.CANCELLED)
    free = await applicant(db_session, event_pk, "Ann", 20)
    foreign = await make_application(db_session)  # заявка чужой группы

    for application, expected_status, expected_code in (
        (departed, 409, "INCOMPATIBLE_TRANSFER"),
        (cancelled, 409, "INCOMPATIBLE_TRANSFER"),
        (foreign, 404, "NOT_FOUND"),
    ):
        response = await call(
            api_client,
            "POST",
            TRANSFERS_PATH,
            expect=expected_status,
            event_id=event_id,
            json={"application_ids": [str(application.id), str(free.id)]},
        )
        assert response.json()["error"]["code"] == expected_code
    await assert_invariants(db_session, event_pk)


# ---------------------------------------------------------------- PUT .../members


async def test_set_members_adds_third(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk, event_id = event.id, str(event.id)
    transfer_id, (first, second) = await gathered(
        api_client, db_session, event_pk, "Ann", "Ben", spacing=5
    )
    third = await applicant(db_session, event_pk, "Cara", 10, baggage_count=0)

    response = await call(
        api_client,
        "PUT",
        MEMBERS_PATH,
        expect=200,
        event_id=event_id,
        transfer_id=transfer_id,
        json={"application_ids": [str(first.id), str(second.id), str(third.id)]},
    )

    await assert_invariants(db_session, event_pk)
    assert member_ids(response) == {str(first.id), str(second.id), str(third.id)}
    await db_session.refresh(third)
    assert (third.status, third.transfer_id) == (
        ApplicationStatus.ASSIGNED,
        uuid.UUID(transfer_id),
    )


async def test_set_members_pins_manual_composition(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    """Ручная правка автотрансфера фиксирует состав; автоподбор его не дополняет."""
    event_pk, event_id = event.id, str(event.id)
    first = await applicant(db_session, event_pk, "Ann", 0, baggage_count=0, max_wait_minutes=60)
    second = await applicant(db_session, event_pk, "Ben", 10, baggage_count=0, max_wait_minutes=60)
    third = await applicant(db_session, event_pk, "Cara", 20, baggage_count=0, max_wait_minutes=60)
    fourth = await applicant(db_session, event_pk, "Dan", 30, baggage_count=0, max_wait_minutes=60)
    await match_application(db_session, first)
    await match_application(db_session, second)
    await db_session.flush()
    transfer = await db_session.scalar(select(Transfer).where(Transfer.event_id == event_pk))
    assert transfer is not None
    initial_origin = transfer.origin
    assert initial_origin == TransferOrigin.AUTO

    await call(
        api_client,
        "PUT",
        MEMBERS_PATH,
        expect=200,
        event_id=event_id,
        transfer_id=str(transfer.id),
        json={"application_ids": [str(first.id), str(third.id)]},
    )
    await db_session.refresh(transfer)
    assert transfer.origin == TransferOrigin.ADMIN

    user = await db_session.get(User, fourth.user_id)
    assert user is not None
    response = await api_client.put(
        f"/events/{event.id}/my-application",
        headers=auth_headers(user.telegram_id),
        json={
            "trip_id": str(fourth.trip_id),
            "with_companion": False,
            "baggage_count": 0,
            "max_wait_minutes": 60,
            "seek_companions": True,
        },
    )
    assert response.status_code == 200
    assert_contract(response, "PUT", "/events/{event_id}/my-application")
    await db_session.refresh(fourth)
    assert fourth.transfer_id != transfer.id
    await assert_invariants(db_session, event_pk)


async def test_set_members_returns_removed_to_searching(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk, event_id = event.id, str(event.id)
    transfer_id, (first, second) = await gathered(
        api_client, db_session, event_pk, "Ann", "Ben", spacing=5
    )
    third = await applicant(db_session, event_pk, "Cara", 10, baggage_count=0)
    trio = {"application_ids": [str(first.id), str(second.id), str(third.id)]}
    pair = {"application_ids": [str(first.id), str(second.id)]}
    await call(
        api_client,
        "PUT",
        MEMBERS_PATH,
        expect=200,
        event_id=event_id,
        transfer_id=transfer_id,
        json=trio,
    )
    await assert_invariants(db_session, event_pk)

    response = await call(
        api_client,
        "PUT",
        MEMBERS_PATH,
        expect=200,
        event_id=event_id,
        transfer_id=transfer_id,
        json=pair,
    )

    await assert_invariants(db_session, event_pk)
    assert member_ids(response) == {str(first.id), str(second.id)}
    await db_session.refresh(third)
    assert (third.status, third.transfer_id) == (ApplicationStatus.SEARCHING, None)


async def test_empty_members_dissolves_transfer(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk, event_id = event.id, str(event.id)
    transfer_id, (first, second) = await gathered(api_client, db_session, event_pk, "Ann", "Ben")

    response = await call(
        api_client,
        "PUT",
        MEMBERS_PATH,
        expect=200,
        event_id=event_id,
        transfer_id=transfer_id,
        json={"application_ids": []},
    )

    await assert_invariants(db_session, event_pk)
    assert response.json()["members"] == []
    listed = await call(api_client, "GET", TRANSFERS_PATH, expect=200, event_id=event_id)
    assert listed.json() == []
    for application in (first, second):
        await db_session.refresh(application)
        assert (application.status, application.transfer_id) == (ApplicationStatus.SEARCHING, None)
    dissolved = [
        row
        for row in await audit_rows(db_session, event_pk)
        if row.action == AuditAction.TRANSFER_DISSOLVED
    ]
    assert len(dissolved) == 1
    assert dissolved[0].reason == AuditReason.ADMIN_EDIT
    assert dissolved[0].actor_kind == ActorKind.ADMIN
    assert set(dissolved[0].details["application_ids"]) == {str(first.id), str(second.id)}


async def test_departed_member_stays_after_set_members(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk, event_id = event.id, str(event.id)
    transfer_id, (first, second) = await gathered(api_client, db_session, event_pk, "Ann", "Ben")
    first.departed_at = BASE
    await db_session.flush()
    third = await applicant(db_session, event_pk, "Cara", 20, baggage_count=0)

    response = await call(
        api_client,
        "PUT",
        MEMBERS_PATH,
        expect=200,
        event_id=event_id,
        transfer_id=transfer_id,
        json={"application_ids": [str(second.id), str(third.id)]},
    )

    await assert_invariants(db_session, event_pk)
    # уехавший не указан в списке, но остаётся в составе
    assert member_ids(response) == {str(first.id), str(second.id), str(third.id)}
    await db_session.refresh(first)
    assert (first.status, first.transfer_id) == (
        ApplicationStatus.ASSIGNED,
        uuid.UUID(transfer_id),
    )


async def test_set_members_on_departed_transfer_is_locked(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk, event_id = event.id, str(event.id)
    transfer_id, (first, second) = await gathered(api_client, db_session, event_pk, "Ann", "Ben")
    await call(
        api_client,
        "POST",
        TRANSFER_DEPARTED_PATH,
        expect=200,
        event_id=event_id,
        transfer_id=transfer_id,
    )

    response = await call(
        api_client,
        "PUT",
        MEMBERS_PATH,
        expect=409,
        event_id=event_id,
        transfer_id=transfer_id,
        json={"application_ids": [str(first.id), str(second.id)]},
    )

    assert response.json()["error"]["code"] == "APPLICATION_LOCKED"
    await assert_invariants(db_session, event_pk)


# ---------------------------------------------------------------- отметки отъезда


async def test_mark_application_departed(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk, event_id = event.id, str(event.id)
    transfer_id, (first, second) = await gathered(api_client, db_session, event_pk, "Ann", "Ben")

    response = await call(
        api_client,
        "POST",
        APPLICATION_DEPARTED_PATH,
        expect=200,
        event_id=event_id,
        application_id=str(first.id),
    )

    await assert_invariants(db_session, event_pk)
    assert response.json()["departed_at"] is not None
    participants = await call(api_client, "GET", PARTICIPANTS_PATH, expect=200, event_id=event_id)
    marked = [
        p["application"]
        for p in participants.json()["participants"]
        if p["application"] is not None and p["application"]["id"] == str(first.id)
    ]
    assert marked[0]["departed_at"] == response.json()["departed_at"]

    # повтор идемпотентен
    again = await call(
        api_client,
        "POST",
        APPLICATION_DEPARTED_PATH,
        expect=200,
        event_id=event_id,
        application_id=str(first.id),
    )
    assert again.json()["departed_at"] == response.json()["departed_at"]

    # последняя заявка уехала — трансфер уехал целиком
    await call(
        api_client,
        "POST",
        APPLICATION_DEPARTED_PATH,
        expect=200,
        event_id=event_id,
        application_id=str(second.id),
    )
    await assert_invariants(db_session, event_pk)
    transfers = await call(api_client, "GET", TRANSFERS_PATH, expect=200, event_id=event_id)
    assert [t["id"] for t in transfers.json()] == [transfer_id]
    assert [t["status"] for t in transfers.json()] == ["departed"]


async def test_mark_cancelled_application_is_locked(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    cancelled = await applicant(db_session, event.id, "Fay", 0, status=ApplicationStatus.CANCELLED)

    response = await call(
        api_client,
        "POST",
        APPLICATION_DEPARTED_PATH,
        expect=409,
        event_id=str(event.id),
        application_id=str(cancelled.id),
    )

    assert response.json()["error"]["code"] == "APPLICATION_LOCKED"
    assert response.json()["error"]["message"] == "Участие отменено"


async def test_mark_transfer_departed(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk, event_id = event.id, str(event.id)
    transfer_id, _ = await gathered(api_client, db_session, event_pk, "Ann", "Ben")

    response = await call(
        api_client,
        "POST",
        TRANSFER_DEPARTED_PATH,
        expect=200,
        event_id=event_id,
        transfer_id=transfer_id,
    )

    await assert_invariants(db_session, event_pk)
    assert response.json()["status"] == "departed"
    assert all(m["departed_at"] is not None for m in response.json()["members"])

    # повтор идемпотентен
    again = await call(
        api_client,
        "POST",
        TRANSFER_DEPARTED_PATH,
        expect=200,
        event_id=event_id,
        transfer_id=transfer_id,
    )
    assert again.json()["status"] == "departed"
    assert member_ids(again) == member_ids(response)
    await assert_invariants(db_session, event_pk)


# ---------------------------------------------------------------- доступ


ACCESS_CASES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("POST", TRANSFERS_PATH, {"application_ids": []}),
    ("PUT", MEMBERS_PATH, {"application_ids": []}),
    ("POST", APPLICATION_DEPARTED_PATH, None),
    ("POST", TRANSFER_DEPARTED_PATH, None),
]


@pytest.fixture
async def transfer_ids(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> dict[str, str]:
    transfer_id, (first, _) = await gathered(api_client, db_session, event.id, "Ann", "Ben")
    return {
        "event_id": str(event.id),
        "transfer_id": transfer_id,
        "application_id": str(first.id),
    }


@pytest.mark.parametrize(("method", "template", "payload"), ACCESS_CASES)
async def test_member_gets_403_and_stranger_404(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    user: Any,
    transfer_ids: dict[str, str],
    method: str,
    template: str,
    payload: Any,
) -> None:
    await make_membership(db_session, event_id=event.id, user_id=user.id)

    member = await call(
        api_client,
        method,
        template,
        expect=403,
        telegram_id=USER_TELEGRAM_ID,
        json=payload,
        **transfer_ids,
    )
    assert member.json()["error"]["code"] == "FORBIDDEN"
    stranger = await call(
        api_client,
        method,
        template,
        expect=404,
        telegram_id=OTHER_TELEGRAM_ID,
        json=payload,
        **transfer_ids,
    )
    assert stranger.json()["error"]["code"] == "NOT_FOUND"


# ---------------------------------------------------------------- уведомления


async def test_composition_changes_enqueue_once(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk, event_id = event.id, str(event.id)
    assert await pending_notifications(db_session, event_pk) == []
    first = await applicant(db_session, event_pk, "Ann", 0)
    second = await applicant(db_session, event_pk, "Ben", 5)
    created = await call(
        api_client,
        "POST",
        TRANSFERS_PATH,
        expect=201,
        event_id=event_id,
        json={"application_ids": [str(first.id), str(second.id)]},
    )
    transfer_id = created.json()["id"]
    await assert_invariants(db_session, event_pk)

    rows = await pending_notifications(db_session, event_pk)
    assert len(rows) == 1
    assert rows[0].kind == NotifyKind.TRANSFERS_CHANGED
    assert rows[0].status == JobStatus.PENDING

    # изменение состава: ждущее уведомление уже покрывает его, дубля нет
    third = await applicant(db_session, event_pk, "Cara", 10, baggage_count=0)
    await call(
        api_client,
        "PUT",
        MEMBERS_PATH,
        expect=200,
        event_id=event_id,
        transfer_id=transfer_id,
        json={"application_ids": [str(first.id), str(second.id), str(third.id)]},
    )
    await assert_invariants(db_session, event_pk)
    assert len(await pending_notifications(db_session, event_pk)) == 1

    # отметки отъезда новых уведомлений не ставят
    await call(
        api_client,
        "POST",
        APPLICATION_DEPARTED_PATH,
        expect=200,
        event_id=event_id,
        application_id=str(first.id),
    )
    await assert_invariants(db_session, event_pk)
    assert len(await pending_notifications(db_session, event_pk)) == 1
    await call(
        api_client,
        "POST",
        TRANSFER_DEPARTED_PATH,
        expect=200,
        event_id=event_id,
        transfer_id=transfer_id,
    )
    await assert_invariants(db_session, event_pk)
    assert len(await pending_notifications(db_session, event_pk)) == 1


async def test_application_departure_alone_enqueues_nothing(
    api_client: AsyncClient, db_session: AsyncSession, event: Event
) -> None:
    event_pk = event.id
    # состав не менялся и уведомлений нет; отъезд одной заявки состав не меняет
    _, (first, _) = await gathered(api_client, db_session, event_pk, "Ann", "Ben")
    # сборка через API сама ставит transfers_changed — убираем её и смотрим только на отъезд
    await db_session.execute(delete(Notification).where(Notification.event_id == event_pk))
    await db_session.flush()

    await call(
        api_client,
        "POST",
        APPLICATION_DEPARTED_PATH,
        expect=200,
        event_id=str(event_pk),
        application_id=str(first.id),
    )

    await assert_invariants(db_session, event_pk)
    assert await pending_notifications(db_session, event_pk) == []
