"""Пошаговые e2e-проверки pre-MVP (docs/Capabilities_Poputchiki.md).

Всё идёт через HTTP API; телефон участники передают через сервис бота `save_phone`,
как бот после получения контакта. Каждый ответ проверяется по контракту, мутации
проверяются по БД, инвариантам и истории аудита.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Application,
    AuditAction,
    AuditLog,
    Membership,
    Transfer,
    User,
)
from app.services.retention import delete_expired_events
from tests.e2e.helpers import (
    ADMIN,
    ALICE,
    BORIS,
    DESTINATION,
    DIMA,
    ERIK,
    GLEB,
    IGOR,
    INSTRUCTION,
    STRANGER,
    VERA,
    act,
    add_trip,
    admin_participants,
    admin_transfers,
    airport_id,
    application_row,
    apply,
    by_name,
    call,
    create_event,
    create_event_with_members,
    event_row,
    join,
    mark,
    member_names,
    membership_row,
    my_application,
    my_trip,
    share_phone,
    transfer_row,
    trip_row,
)
from tests.helpers.audit_replay import audit_rows

# ---------------------------------------------------------------- группа и вступление


async def test_admin_creates_event_and_gets_invite(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Создание группы сохраняет данные и выдаёт код приглашения со ссылкой."""
    c, s = api_client, db_session

    # Подготовка: админ заполняет карточку новой группы.
    payload: dict[str, Any] = {
        "title": "Конференция",
        "starts_on": "2026-11-12",
        "ends_on": "2026-11-14",
        "destination": DESTINATION,
        "meeting_instruction": INSTRUCTION,
    }

    # Действие: админ создаёт группу.
    created = await call(c, "POST", "/events", ADMIN, expect=201, json=payload)
    data = created.json()
    event_id = str(data["id"])
    assert data["is_admin"] is True
    assert data["is_participant"] is False
    assert data["title"] == "Конференция"
    assert data["starts_on"] == "2026-11-12"
    assert data["ends_on"] == "2026-11-14"
    assert data["destination"] == DESTINATION
    assert data["meeting_instruction"] == INSTRUCTION
    assert data["join_open"] is True

    # Проверка: группа и её админ сохранены в БД.
    row = await event_row(s, event_id)
    assert row is not None
    admin_user = await s.scalar(select(User).where(User.telegram_id == ADMIN.telegram_id))
    assert admin_user is not None
    assert row.admin_id == admin_user.id
    assert row.title == "Конференция"
    assert row.destination == DESTINATION
    assert row.meeting_instruction == INSTRUCTION

    # Действие: админ запрашивает приглашение группы.
    invite = await call(c, "GET", "/events/{event_id}/invite", ADMIN, expect=200, event_id=event_id)
    invite_data = invite.json()

    # Проверка: код из шести символов, ссылка ведёт на join_<код>, в БД тот же код.
    code = str(invite_data["code"])
    assert len(code) == 6
    assert invite_data["link"].endswith(f"?start=join_{code}")
    assert row.invite_code == code


async def test_invite_preview_is_available_without_phone(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Превью приглашения открывается без телефона и не делает пользователя участником."""
    c, s = api_client, db_session

    # Подготовка: админ создаёт группу и получает код приглашения.
    event_id, code = await create_event(c, "Конференция")

    # Действие: Дима без телефона открывает приглашение (код в нижнем регистре).
    preview = await call(c, "GET", "/invites/{code}", DIMA, expect=200, code=code.lower())
    data = preview.json()

    # Проверка: превью открыто, Дима ещё не участник, членства в БД нет.
    assert data["event_id"] == event_id
    assert data["title"] == "Конференция"
    assert data["join_open"] is True
    assert data["already_member"] is False
    assert await membership_row(s, event_id, DIMA) is None


async def test_join_without_phone_returns_phone_required(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Вступление без переданного боту телефона отклоняется с PHONE_REQUIRED."""
    c, s = api_client, db_session

    # Подготовка: админ создаёт группу.
    event_id, code = await create_event(c, "Конференция")

    # Действие: Дима без телефона пытается вступить по приглашению.
    denied = await call(c, "POST", "/invites/{code}/join", DIMA, expect=403, code=code.lower())

    # Проверка: ошибка PHONE_REQUIRED, членства нет, профиль без телефона, превью не врёт.
    assert denied.json()["error"]["code"] == "PHONE_REQUIRED"
    assert await membership_row(s, event_id, DIMA) is None
    me = await call(c, "GET", "/me", DIMA, expect=200)
    assert me.json()["has_phone"] is False
    preview = await call(c, "GET", "/invites/{code}", DIMA, expect=200, code=code)
    assert preview.json()["already_member"] is False


async def test_join_after_phone_shared_creates_membership(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """После передачи телефона боту участник вступает и видит группу в своих событиях."""
    c, s = api_client, db_session

    # Подготовка: админ создал группу, Дима поделился телефоном в боте.
    event_id, code = await create_event(c, "Конференция")
    await share_phone(s, DIMA)

    # Действие: Дима вступает по приглашению.
    joined = await call(c, "POST", "/invites/{code}/join", DIMA, expect=201, code=code.lower())
    data = joined.json()

    # Проверка ответа: группа та же, Дима участник, но не админ.
    assert data["id"] == event_id
    assert data["is_participant"] is True
    assert data["is_admin"] is False

    # Проверка БД: членство создано.
    assert await membership_row(s, event_id, DIMA) is not None

    # Проверка профиля: телефон сохранён.
    me = await call(c, "GET", "/me", DIMA, expect=200)
    assert (me.json()["has_phone"], me.json()["phone"]) == (True, DIMA.phone)

    # Проверка списка событий: группа видна как участническая, заявки пока нет.
    events = await call(c, "GET", "/me/events", DIMA, expect=200)
    assert [
        (e["id"], e["is_admin"], e["is_participant"], e["my_application_status"])
        for e in events.json()
    ] == [(event_id, False, True, None)]

    # Проверка: заявки ещё нет — my-application отвечает 404.
    await call(c, "GET", "/events/{event_id}/my-application", DIMA, expect=404, event_id=event_id)


# ---------------------------------------------------------------- рейсы


async def test_admin_adds_manual_flight_trip(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Ручной рейс сохраняется с нормализованным номером, таймзоной аэропорта и source=manual."""
    c, s = api_client, db_session

    # Подготовка: админ создал группу и нашёл аэропорты вылета и прилёта.
    event_id, _ = await create_event(c, "Конференция")
    departure_id = await airport_id(c, "LED")
    arrival_id = await airport_id(c, "SVO")
    payload: dict[str, Any] = {
        "mode": "flight",
        "number": "SU 100",
        "departure_location_id": departure_id,
        "arrival_location_id": arrival_id,
        "scheduled_departure": "2026-11-12T07:00:00",
        "scheduled_arrival": "2026-11-12T10:00:00",
    }

    # Действие: админ добавляет ручной рейс.
    created = await call(
        c,
        "POST",
        "/events/{event_id}/trips",
        ADMIN,
        expect=201,
        json=payload,
        event_id=event_id,
    )
    data = created.json()

    # Проверка ответа: номер нормализован, времена в смещении аэропортов (+03:00).
    assert data["mode"] == "flight"
    assert data["number"] == "SU100"
    assert data["source"] == "manual"
    assert data["status"] == "scheduled"
    assert data["departure_location"]["code"] == "LED"
    assert data["departure_location"]["kind"] == "airport"
    assert data["arrival_location"]["code"] == "SVO"
    assert data["arrival_location"]["kind"] == "airport"
    assert data["scheduled_departure"] == "2026-11-12T07:00:00+03:00"
    assert data["scheduled_arrival"] == "2026-11-12T10:00:00+03:00"
    assert data["estimated_arrival"] is None
    assert data["effective_arrival"] == "2026-11-12T10:00:00+03:00"

    # Проверка БД: рейс сохранён в UTC, расчётное прибытие не задано.
    row = await trip_row(s, data["id"])
    assert row.mode == "flight"
    assert row.number == "SU100"
    assert row.source == "manual"
    assert row.scheduled_departure == datetime(2026, 11, 12, 4, 0, tzinfo=UTC)
    assert row.scheduled_arrival == datetime(2026, 11, 12, 7, 0, tzinfo=UTC)
    assert row.estimated_arrival is None

    # Проверка: рейс виден в расписании группы.
    trips = await call(c, "GET", "/events/{event_id}/trips", ADMIN, expect=200, event_id=event_id)
    assert [trip["id"] for trip in trips.json()] == [data["id"]]


# ---------------------------------------------------------------- заявки и подбор


async def test_application_creates_searching_application(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Первая заявка создаётся в статусе searching и попадает в историю."""
    c, s = api_client, db_session

    # Подготовка: группа с Алисой и ручным рейсом.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE,))
    trip_id = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")

    # Действие: Алиса подаёт заявку с ожиданием 15 минут.
    response = await apply(c, s, event_id, ALICE, trip_id, wait=15)
    data = response.json()

    # Проверка ответа: заявка в поиске, пассажир один, трансфера нет.
    assert data["status"] == "searching"
    assert data["passengers"] == 1
    assert data["transfer_id"] is None
    assert data["trip"]["id"] == trip_id
    assert data["max_wait_minutes"] == 15

    # Проверка БД и истории: заявка searching, запись application_submitted участника.
    row = await application_row(s, event_id, ALICE)
    assert (row.status, row.transfer_id, row.trip_id) == (
        "searching",
        None,
        uuid.UUID(trip_id),
    )
    history = await audit_rows(s, uuid.UUID(event_id))
    assert [(r.action, r.reason, r.actor_kind, r.application_id) for r in history] == [
        ("application_submitted", None, "participant", row.id)
    ]


async def test_compatible_applications_form_pair(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Вторая совместимая заявка собирает пару в одном трансфере."""
    c, s = api_client, db_session

    # Подготовка: группа с Алисой и Борисом, два рейса в SVO с разницей 10 минут.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")

    # Подготовка: Алиса уже ждёт попутчиков.
    alice = await apply(c, s, event_id, ALICE, trip_a, wait=15)
    assert alice.json()["status"] == "searching"

    # Действие: Борис подаёт совместимую заявку.
    boris = await apply(c, s, event_id, BORIS, trip_b, wait=0)
    data = boris.json()

    # Проверка ответа: Борис собран в трансфер.
    assert data["status"] == "assigned"
    transfer_id = data["transfer_id"]
    assert transfer_id is not None

    # Проверка: Алиса в том же трансфере.
    alice_app = await my_application(c, event_id, ALICE)
    assert (alice_app["status"], alice_app["transfer_id"]) == ("assigned", transfer_id)

    # Проверка БД: один активный авто-трансфер, две assigned-заявки.
    transfer = await transfer_row(s, transfer_id)
    assert transfer is not None
    assert (transfer.event_id, transfer.status, transfer.origin) == (
        uuid.UUID(event_id),
        "active",
        "auto",
    )
    for who in (ALICE, BORIS):
        row = await application_row(s, event_id, who)
        assert (row.status, row.transfer_id) == ("assigned", uuid.UUID(transfer_id))
    transfer_count = await s.scalar(
        select(func.count()).select_from(Transfer).where(Transfer.event_id == uuid.UUID(event_id))
    )
    assert transfer_count == 1

    # Проверка истории: заявки и transfer_created auto_match от системы.
    history = await audit_rows(s, uuid.UUID(event_id))
    assert [(r.action, r.reason, r.actor_kind) for r in history] == [
        ("application_submitted", None, "participant"),
        ("application_submitted", None, "participant"),
        ("transfer_created", "auto_match", "system"),
    ]
    created = history[-1]
    assert created.transfer_id == uuid.UUID(transfer_id)
    assert sorted(created.details["application_ids"]) == sorted(
        [str(alice.json()["id"]), str(data["id"])]
    )


async def test_my_trip_shows_pair_contacts_and_event_details(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Участники пары видят в my-trip контакт попутчика, инструкцию и адрес."""
    c, s = api_client, db_session

    # Подготовка: группа с Алисой и Борисом, они собраны в пару.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    pair = await apply(c, s, event_id, BORIS, trip_b, wait=0)
    pair_id = str(pair.json()["transfer_id"])

    # Действие: каждый участник пары открывает экран «Моя поездка».
    for viewer, other in ((ALICE, BORIS), (BORIS, ALICE)):
        trip = await my_trip(c, event_id, viewer)

        # Проверка: событие отдаёт инструкцию и адрес.
        assert trip["event"]["meeting_instruction"] == INSTRUCTION
        assert trip["event"]["destination"] == DESTINATION

        # Проверка: трансфер активен, на двоих, виден контакт именно попутчика.
        transfer = trip["transfer"]
        assert transfer["id"] == pair_id
        assert transfer["status"] == "active"
        assert transfer["passengers_total"] == 2
        assert member_names(transfer) == ["Алиса", "Борис"]
        (mine,) = [m for m in transfer["members"] if m["is_me"]]
        (theirs,) = [m for m in transfer["members"] if not m["is_me"]]
        assert mine["contact"]["first_name"] == viewer.name
        assert theirs["contact"]["first_name"] == other.name
        assert theirs["contact"]["phone"] == other.phone


async def test_my_trip_hides_foreign_transfer_contacts(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Участник без трансфера не видит имён и телефонов чужой пары."""
    c, s = api_client, db_session

    # Подготовка: пара Алиса+Борис в SVO, Вера ищет попутчиков в DME.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS, VERA))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    trip_v = await add_trip(c, event_id, "DME", "2026-11-12T10:00:00", "S7 200")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    await apply(c, s, event_id, BORIS, trip_b, wait=0)
    await apply(c, s, event_id, VERA, trip_v, wait=15)

    # Действие: Вера запрашивает свой экран поездки.
    response = await call(
        c, "GET", "/events/{event_id}/my-trip", VERA, expect=200, event_id=event_id
    )
    data = response.json()

    # Проверка: своего трансфера нет, в ответе нет контактов Алисы и Бориса.
    assert data["transfer"] is None
    assert data["application"]["status"] == "searching"
    for hidden in (ALICE, BORIS):
        assert hidden.phone not in response.text
        assert hidden.name not in response.text


async def test_applications_with_different_arrival_airports_do_not_match(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Заявки с прибытием в разные аэропорты остаются в поиске без трансфера."""
    c, s = api_client, db_session

    # Подготовка: группа с Алисой и Верой, рейсы в SVO и DME на одно время.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, VERA))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_v = await add_trip(c, event_id, "DME", "2026-11-12T10:00:00", "S7 200")

    # Подготовка: Алиса уже ищет попутчиков.
    await apply(c, s, event_id, ALICE, trip_a, wait=15)

    # Действие: Вера подаёт заявку на рейс в другой аэропорт.
    vera = await apply(c, s, event_id, VERA, trip_v, wait=15)

    # Проверка: обе остаются в поиске без трансфера.
    assert (vera.json()["status"], vera.json()["transfer_id"]) == ("searching", None)
    alice_app = await my_application(c, event_id, ALICE)
    assert (alice_app["status"], alice_app["transfer_id"]) == ("searching", None)
    for who in (ALICE, VERA):
        row = await application_row(s, event_id, who)
        assert (row.status, row.transfer_id) == ("searching", None)
    transfer_count = await s.scalar(
        select(func.count()).select_from(Transfer).where(Transfer.event_id == uuid.UUID(event_id))
    )
    assert transfer_count == 0
    history = await audit_rows(s, uuid.UUID(event_id))
    assert [r.action for r in history] == ["application_submitted", "application_submitted"]


async def test_applications_with_large_arrival_gap_do_not_match(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Рейс на три часа позже не попадает в ожидание уже ждущей заявки."""
    c, s = api_client, db_session

    # Подготовка: группа с Алисой и Глебом, их рейсы в SVO с разницей три часа.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, GLEB))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_g = await add_trip(c, event_id, "SVO", "2026-11-12T13:00:00", "SU 300")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)

    # Действие: Глеб подаёт заявку на поздний рейс.
    gleb = await apply(c, s, event_id, GLEB, trip_g, wait=15, baggage=1)

    # Проверка: оба остаются в поиске, трансфер не создан.
    assert (gleb.json()["status"], gleb.json()["transfer_id"]) == ("searching", None)
    alice_app = await my_application(c, event_id, ALICE)
    assert (alice_app["status"], alice_app["transfer_id"]) == ("searching", None)
    for who in (ALICE, GLEB):
        row = await application_row(s, event_id, who)
        assert (row.status, row.transfer_id) == ("searching", None)
    transfer_count = await s.scalar(
        select(func.count()).select_from(Transfer).where(Transfer.event_id == uuid.UUID(event_id))
    )
    assert transfer_count == 0


async def test_companion_with_baggage_does_not_fit_waiting_application(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Спутник и два места багажа не дают влезть в машину к попутчику с одним багажом."""
    c, s = api_client, db_session

    # Подготовка: группа с Глебом и Димой, оба на рейсе в SVO; Глеб уже ждёт с багажом.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (GLEB, DIMA))
    trip_g = await add_trip(c, event_id, "SVO", "2026-11-12T13:00:00", "SU 300")
    gleb = await apply(c, s, event_id, GLEB, trip_g, wait=15, baggage=1)
    assert gleb.json()["status"] == "searching"

    # Действие: Дима подаёт заявку со спутником и двумя местами багажа на тот же рейс.
    dima = await apply(c, s, event_id, DIMA, trip_g, wait=15, companion=True, baggage=2)
    data = dima.json()

    # Проверка: пассажиров 1 + 2 = 3 влезают, но багаж 1 + 2 = 3 > 2 — Дима остаётся в поиске.
    assert (data["status"], data["transfer_id"], data["passengers"]) == (
        "searching",
        None,
        2,
    )
    assert (await my_trip(c, event_id, GLEB))["transfer"] is None
    gleb_app = await my_application(c, event_id, GLEB)
    assert (gleb_app["status"], gleb_app["transfer_id"]) == ("searching", None)
    transfer_count = await s.scalar(
        select(func.count()).select_from(Transfer).where(Transfer.event_id == uuid.UUID(event_id))
    )
    assert transfer_count == 0


async def test_compatible_edit_of_assigned_application_keeps_transfer(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Совместимая правка назначенной заявки сохраняет трансфер и меняет effective_arrival."""
    c, s = api_client, db_session

    # Подготовка: группа с Алисой и Борисом, два рейса в SVO с разницей 10 минут.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    await apply(c, s, event_id, ALICE, trip_a, wait=15, baggage=1)
    pair = await apply(c, s, event_id, BORIS, trip_b, wait=0, baggage=1)
    pair_id = str(pair.json()["transfer_id"])

    # Действие: Борис переходит на рейс Алисы (10:00) и увеличивает ожидание до 15 минут.
    edited = await apply(c, s, event_id, BORIS, trip_a, wait=15, baggage=1, expect=200)
    data = edited.json()

    # Проверка ответа: Борис остался в том же трансфере, но уже на рейсе Алисы.
    assert (data["status"], data["transfer_id"]) == ("assigned", pair_id)
    assert data["trip"]["id"] == trip_a

    # Проверка my-trip Алисы: у попутчика тот же application_id и новое расчётное прибытие.
    alice_view = await my_trip(c, event_id, ALICE)
    (boris_member,) = [m for m in alice_view["transfer"]["members"] if not m["is_me"]]
    assert boris_member["application_id"] == data["id"]
    assert boris_member["effective_arrival"] == "2026-11-12T10:00:00+03:00"

    # Проверка БД: заявка Бориса на новом рейсе в том же трансфере.
    boris_row = await application_row(s, event_id, BORIS)
    assert (boris_row.status, boris_row.trip_id, boris_row.transfer_id) == (
        "assigned",
        uuid.UUID(trip_a),
        uuid.UUID(pair_id),
    )
    assert await transfer_row(s, pair_id) is not None

    # Проверка истории: только application_updated, без выхода из трансфера.
    history = await audit_rows(s, uuid.UUID(event_id))
    assert [r.action for r in history] == [
        "application_submitted",
        "application_submitted",
        "transfer_created",
        "application_updated",
    ]
    updated = history[-1]
    assert (updated.actor_kind, updated.reason) == ("participant", None)
    assert set(updated.details["changed_fields"]) == {"max_wait_minutes", "trip_id"}
    assert updated.details["status"] == "assigned"


async def test_incompatible_edit_of_assigned_application_leaves_triple_as_pair(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Несовместимая правка назначенной заявки выводит её из тройки, двое остаются парой."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса, Борис, Глеб; рейсы 10:00, 10:10 и поздний 13:00.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS, GLEB))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    trip_late = await add_trip(c, event_id, "SVO", "2026-11-12T13:00:00", "SU 300")

    # Подготовка: Алиса, Борис и Глеб собраны в тройку.
    await apply(c, s, event_id, ALICE, trip_a, wait=15, baggage=1)
    pair = await apply(c, s, event_id, BORIS, trip_b, wait=15, baggage=1)
    pair_id = str(pair.json()["transfer_id"])
    third = await apply(c, s, event_id, GLEB, trip_b, wait=15)
    assert third.json()["transfer_id"] == pair_id

    # Действие: Борис правит назначенную заявку на поздний рейс.
    edited = await apply(c, s, event_id, BORIS, trip_late, wait=15, baggage=1, expect=200)
    data = edited.json()

    # Проверка ответа: Борис выведен в поиск без трансфера.
    assert (data["status"], data["transfer_id"]) == ("searching", None)
    assert data["trip"]["id"] == trip_late

    # Проверка: Алиса и Глеб остались парой в том же трансфере.
    for who in (ALICE, GLEB):
        app = await my_application(c, event_id, who)
        assert (app["status"], app["transfer_id"]) == ("assigned", pair_id)
    transfers = await admin_transfers(c, event_id)
    assert [t["id"] for t in transfers] == [pair_id]
    assert member_names(transfers[0]) == ["Алиса", "Глеб"]

    # Проверка БД: в трансфере две заявки, Борис в поиске на позднем рейсе.
    boris_row = await application_row(s, event_id, BORIS)
    assert (boris_row.status, boris_row.transfer_id, boris_row.trip_id) == (
        "searching",
        None,
        uuid.UUID(trip_late),
    )
    members = list(
        (
            await s.scalars(
                select(Application.id).where(Application.transfer_id == uuid.UUID(pair_id))
            )
        ).all()
    )
    assert len(members) == 2

    # Проверка истории: transfer_left incompatible_after_change и application_updated.
    history = await audit_rows(s, uuid.UUID(event_id))
    left = [row for row in history if row.action == AuditAction.TRANSFER_LEFT]
    assert len(left) == 1
    assert (
        left[0].reason,
        left[0].application_id,
        left[0].transfer_id,
        left[0].actor_kind,
    ) == (
        "incompatible_after_change",
        boris_row.id,
        uuid.UUID(pair_id),
        "participant",
    )
    assert history[-1].action == AuditAction.APPLICATION_UPDATED
    assert history[-1].details["status"] == "searching"
    assert "trip_id" in history[-1].details["changed_fields"]


async def test_compatible_edit_of_searching_application_joins_open_pair(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Совместимая правка заявки в поиске сажает её в открытую пару."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса, Борис, Глеб; рейсы 10:00, 10:10 и поздний 13:00.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS, GLEB))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    trip_late = await add_trip(c, event_id, "SVO", "2026-11-12T13:00:00", "SU 300")

    # Подготовка: тройка А+Б+Г, затем несовместимая правка Бориса выводит его в поиск.
    await apply(c, s, event_id, ALICE, trip_a, wait=15, baggage=1)
    pair = await apply(c, s, event_id, BORIS, trip_b, wait=15, baggage=1)
    pair_id = str(pair.json()["transfer_id"])
    await apply(c, s, event_id, GLEB, trip_b, wait=15)
    await apply(c, s, event_id, BORIS, trip_late, wait=15, baggage=1, expect=200)

    # Действие: Борис возвращается на совместимый рейс Алисы.
    back = await apply(c, s, event_id, BORIS, trip_a, wait=15, baggage=1, expect=200)
    data = back.json()

    # Проверка: Борис снова в том же трансфере, состав снова тройка А+Б+Г.
    assert (data["status"], data["transfer_id"]) == ("assigned", pair_id)
    transfers = await admin_transfers(c, event_id)
    assert [t["id"] for t in transfers] == [pair_id]
    assert member_names(transfers[0]) == ["Алиса", "Борис", "Глеб"]

    # Проверка истории: посадка в открытый трансфер — transfer_joined auto_match.
    history = await audit_rows(s, uuid.UUID(event_id))
    joined = history[-1]
    assert (joined.action, joined.reason, joined.actor_kind) == (
        "transfer_joined",
        "auto_match",
        "system",
    )
    assert joined.transfer_id == uuid.UUID(pair_id)
    assert joined.application_id == uuid.UUID(data["id"])


async def test_compatible_application_completes_pair_to_triple(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Третья совместимая заявка дополняет пару до тройки, не создавая новый трансфер."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса, Борис, Вера и три близких рейса в SVO.
    event_id, _ = await create_event_with_members(c, s, "Тройка", (ALICE, BORIS, VERA))
    trips = [
        await add_trip(c, event_id, "SVO", f"2026-11-12T10:0{i}:00", f"SU {i}") for i in range(3)
    ]
    await apply(c, s, event_id, ALICE, trips[0], wait=15)
    pair = await apply(c, s, event_id, BORIS, trips[1], wait=15)
    pair_id = str(pair.json()["transfer_id"])

    # Действие: Вера подаёт совместимую заявку.
    third = await apply(c, s, event_id, VERA, trips[2], wait=15)
    data = third.json()

    # Проверка ответа: Вера в том же трансфере пары.
    assert (data["status"], data["transfer_id"]) == ("assigned", pair_id)

    # Проверка: все трое видят полный состав и трёх пассажиров.
    for who in (ALICE, BORIS, VERA):
        view = await my_trip(c, event_id, who)
        assert view["transfer"]["id"] == pair_id
        assert view["transfer"]["passengers_total"] == 3
        assert member_names(view["transfer"]) == ["Алиса", "Борис", "Вера"]

    # Проверка БД: один трансфер на три assigned-заявки.
    transfer_count = await s.scalar(
        select(func.count()).select_from(Transfer).where(Transfer.event_id == uuid.UUID(event_id))
    )
    assert transfer_count == 1
    assigned_ids = list(
        (
            await s.scalars(
                select(Application.id).where(
                    Application.event_id == uuid.UUID(event_id),
                    Application.status == "assigned",
                )
            )
        ).all()
    )
    assert len(assigned_ids) == 3

    # Проверка истории: transfer_joined auto_match после transfer_created.
    history = await audit_rows(s, uuid.UUID(event_id))
    assert [(r.action, r.reason, r.actor_kind) for r in history] == [
        ("application_submitted", None, "participant"),
        ("application_submitted", None, "participant"),
        ("transfer_created", "auto_match", "system"),
        ("application_submitted", None, "participant"),
        ("transfer_joined", "auto_match", "system"),
    ]
    assert history[-1].application_id == uuid.UUID(data["id"])
    assert history[-1].transfer_id == uuid.UUID(pair_id)


async def test_go_solo_from_triple_keeps_pair_together(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Выход «Еду самостоятельно» из тройки оставляет двоих в том же трансфере."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса, Борис, Вера; собрана тройка.
    event_id, _ = await create_event_with_members(c, s, "Тройка", (ALICE, BORIS, VERA))
    trips = [
        await add_trip(c, event_id, "SVO", f"2026-11-12T10:0{i}:00", f"SU {i}") for i in range(3)
    ]
    await apply(c, s, event_id, ALICE, trips[0], wait=15)
    pair = await apply(c, s, event_id, BORIS, trips[1], wait=15)
    transfer_id = str(pair.json()["transfer_id"])
    third = await apply(c, s, event_id, VERA, trips[2], wait=15)
    assert third.json()["transfer_id"] == transfer_id

    # Действие: Борис нажимает «Еду самостоятельно».
    solo = await act(c, s, event_id, BORIS, "go-solo")
    data = solo.json()

    # Проверка ответа: Борис solo без трансфера.
    assert (data["status"], data["transfer_id"]) == ("solo", None)

    # Проверка: Алиса и Вера остались парой в том же трансфере.
    for who in (ALICE, VERA):
        view = await my_trip(c, event_id, who)
        assert view["application"]["status"] == "assigned"
        assert view["transfer"]["id"] == transfer_id
        assert member_names(view["transfer"]) == ["Алиса", "Вера"]
        assert view["transfer"]["passengers_total"] == 2
    assert (await my_trip(c, event_id, BORIS))["transfer"] is None
    transfers = await admin_transfers(c, event_id)
    assert [t["id"] for t in transfers] == [transfer_id]
    assert member_names(transfers[0]) == ["Алиса", "Вера"]

    # Проверка БД: трансфер жив, Борис solo без трансфера.
    assert await transfer_row(s, transfer_id) is not None
    boris_row = await application_row(s, event_id, BORIS)
    assert (boris_row.status, boris_row.transfer_id) == ("solo", None)

    # Проверка истории: последняя запись — transfer_left go_solo участника.
    history = await audit_rows(s, uuid.UUID(event_id))
    left = history[-1]
    assert (left.action, left.reason, left.actor_kind, left.application_id) == (
        "transfer_left",
        "go_solo",
        "participant",
        boris_row.id,
    )


async def test_new_compatible_application_refills_transfer_after_member_left(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Новая совместимая заявка занимает освободившееся место после выхода участника."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса, Борис, Вера, Игорь; после выхода Бориса осталась пара А+В.
    event_id, _ = await create_event_with_members(c, s, "Тройка", (ALICE, BORIS, VERA, IGOR))
    trips = [
        await add_trip(c, event_id, "SVO", f"2026-11-12T10:0{i}:00", f"SU {i}") for i in range(3)
    ]
    await apply(c, s, event_id, ALICE, trips[0], wait=15)
    pair = await apply(c, s, event_id, BORIS, trips[1], wait=15)
    transfer_id = str(pair.json()["transfer_id"])
    await apply(c, s, event_id, VERA, trips[2], wait=15)
    await act(c, s, event_id, BORIS, "go-solo")

    # Действие: Игорь подаёт совместимую заявку.
    late = await apply(c, s, event_id, IGOR, trips[0], wait=15)
    data = late.json()

    # Проверка ответа: Игорь дополняет тот же трансфер.
    assert (data["status"], data["transfer_id"]) == ("assigned", transfer_id)

    # Проверка: состав снова тройка — Алиса, Вера, Игорь.
    transfers = await admin_transfers(c, event_id)
    assert [t["id"] for t in transfers] == [transfer_id]
    assert member_names(transfers[0]) == ["Алиса", "Вера", "Игорь"]
    for who in (ALICE, VERA, IGOR):
        view = await my_trip(c, event_id, who)
        assert view["transfer"]["id"] == transfer_id
        assert member_names(view["transfer"]) == ["Алиса", "Вера", "Игорь"]

    # Проверка истории: Игорь посажен через transfer_joined auto_match.
    history = await audit_rows(s, uuid.UUID(event_id))
    joined = history[-1]
    assert (joined.action, joined.reason, joined.actor_kind) == (
        "transfer_joined",
        "auto_match",
        "system",
    )
    assert joined.application_id == uuid.UUID(data["id"])
    assert joined.transfer_id == uuid.UUID(transfer_id)


async def test_cancel_frees_place_for_waiting_application_with_auto_fill(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Отмена участника тройки освобождает место ожидающей заявке через auto_fill."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса, Вера, Игорь, Эрик; собрана тройка, Эрик ждёт в поиске.
    event_id, _ = await create_event_with_members(c, s, "Тройка", (ALICE, VERA, IGOR, ERIK))
    trips = [
        await add_trip(c, event_id, "SVO", f"2026-11-12T10:0{i}:00", f"SU {i}") for i in range(3)
    ]
    await apply(c, s, event_id, ALICE, trips[0], wait=15)
    pair = await apply(c, s, event_id, VERA, trips[1], wait=15)
    transfer_id = str(pair.json()["transfer_id"])
    await apply(c, s, event_id, IGOR, trips[2], wait=15)
    waiting = await apply(c, s, event_id, ERIK, trips[1], wait=15)
    assert (waiting.json()["status"], waiting.json()["transfer_id"]) == ("searching", None)

    # Действие: Алиса отменяет заявку.
    cancelled = await act(c, s, event_id, ALICE, "cancel")
    data = cancelled.json()

    # Проверка ответа: заявка отменена и снята с трансфера.
    assert (data["status"], data["transfer_id"]) == ("cancelled", None)

    # Проверка: Эрик автоматически занял место в том же трансфере.
    erik_app = await my_application(c, event_id, ERIK)
    assert (erik_app["status"], erik_app["transfer_id"]) == ("assigned", transfer_id)
    transfers = await admin_transfers(c, event_id)
    assert [t["id"] for t in transfers] == [transfer_id]
    assert member_names(transfers[0]) == ["Вера", "Игорь", "Эрик"]

    # Проверка БД: Алиса cancelled без трансфера, в трансфере три участника.
    alice_row = await application_row(s, event_id, ALICE)
    assert (alice_row.status, alice_row.transfer_id) == ("cancelled", None)
    member_ids = list(
        (
            await s.scalars(
                select(Application.id).where(Application.transfer_id == uuid.UUID(transfer_id))
            )
        ).all()
    )
    assert len(member_ids) == 3

    # Проверка истории: выход cancel и посадка auto_fill.
    history = await audit_rows(s, uuid.UUID(event_id))
    assert [
        (row.action, row.reason, row.actor_kind, row.application_id) for row in history[-2:]
    ] == [
        ("transfer_left", "cancel", "participant", alice_row.id),
        ("transfer_joined", "auto_fill", "system", uuid.UUID(erik_app["id"])),
    ]


async def test_go_solo_dissolves_pair_when_partner_already_departed(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Выход из пары с уже уехавшим попутчиком расформировывает её, оставляя обоих solo."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса и Борис, собрана пара.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    pair = await apply(c, s, event_id, BORIS, trip_b, wait=0)
    pair_id = str(pair.json()["transfer_id"])
    gone = await mark(c, s, event_id, ALICE, departed=True)
    assert gone.json()["departed_at"] is not None

    # Действие: Борис выходит из пары «Еду самостоятельно».
    solo = await act(c, s, event_id, BORIS, "go-solo")
    data = solo.json()

    # Проверка ответа: Борис solo без трансфера.
    assert (data["status"], data["transfer_id"]) == ("solo", None)

    # Проверка: Алиса, уже уехавшая, становится solo и в поиск не возвращается.
    alice_app = await my_application(c, event_id, ALICE)
    assert (alice_app["status"], alice_app["transfer_id"]) == ("solo", None)
    assert alice_app["departed_at"] is not None
    assert (await my_trip(c, event_id, ALICE))["transfer"] is None
    assert (await my_trip(c, event_id, BORIS))["transfer"] is None
    assert await admin_transfers(c, event_id) == []
    people = by_name(await admin_participants(c, event_id))
    assert people["Борис"]["application"]["status"] == "solo"
    assert people["Алиса"]["application"]["status"] == "solo"

    # Проверка БД: трансфер удалён, обе заявки solo без трансфера.
    assert await transfer_row(s, pair_id) is None
    for who in (ALICE, BORIS):
        row = await application_row(s, event_id, who)
        assert (row.status, row.transfer_id) == ("solo", None)
    assert (await application_row(s, event_id, ALICE)).departed_at is not None

    # Проверка истории: go_solo, member_left для Алисы и transfer_dissolved.
    history = await audit_rows(s, uuid.UUID(event_id))
    assert [(row.action, row.reason, row.actor_kind) for row in history] == [
        ("application_submitted", None, "participant"),
        ("application_submitted", None, "participant"),
        ("transfer_created", "auto_match", "system"),
        ("marks_changed", None, "participant"),
        ("transfer_left", "go_solo", "participant"),
        ("transfer_left", "member_left", "participant"),
        ("transfer_dissolved", "member_left", "participant"),
    ]
    assert history[-3].subject_user_id != history[-2].subject_user_id
    assert history[-3].actor_user_id == history[-2].actor_user_id == history[-1].actor_user_id
    assert history[-2].details == {"from_status": "assigned", "to_status": "solo"}


async def test_departed_application_is_excluded_from_matching(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Уехавшая заявка не участвует в новом подборе: новая совместимая остаётся в поиске."""
    c, s = api_client, db_session

    # Подготовка: группа с Верой, она подала заявку в DME и отметилась «Уехал»; Эрик вступил.
    event_id, code = await create_event_with_members(c, s, "Конференция", (VERA,))
    trip_v = await add_trip(c, event_id, "DME", "2026-11-12T10:00:00", "S7 200")
    await apply(c, s, event_id, VERA, trip_v, wait=15)
    gone = await mark(c, s, event_id, VERA, departed=True)
    assert gone.json()["departed_at"] is not None
    await join(c, s, ERIK, code)

    # Действие: Эрик подаёт совместимую заявку на тот же рейс.
    erik = await apply(c, s, event_id, ERIK, trip_v, wait=15)
    data = erik.json()

    # Проверка: Эрик остаётся в поиске, Вера тоже не получает трансфер.
    assert (data["status"], data["transfer_id"]) == ("searching", None)
    vera_app = await my_application(c, event_id, VERA)
    assert (vera_app["status"], vera_app["transfer_id"]) == ("searching", None)
    assert vera_app["departed_at"] is not None

    # Проверка БД: трансфера нет, обе заявки searching, у Веры отметка отъезда.
    for who in (VERA, ERIK):
        row = await application_row(s, event_id, who)
        assert (row.status, row.transfer_id) == ("searching", None)
    assert (await application_row(s, event_id, VERA)).departed_at is not None
    transfer_count = await s.scalar(
        select(func.count()).select_from(Transfer).where(Transfer.event_id == uuid.UUID(event_id))
    )
    assert transfer_count == 0
    history = await audit_rows(s, uuid.UUID(event_id))
    assert not [row for row in history if row.action == AuditAction.TRANSFER_CREATED]


# ---------------------------------------------------------------- отметки и видимость


async def test_at_meeting_point_mark_is_visible_to_partner_and_admin(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Отметка «Я на месте» видна попутчику и админу в participants и счётчиках."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса и Борис, они собраны в пару.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    await apply(c, s, event_id, BORIS, trip_b, wait=0)

    # Действие: Алиса отмечается «Я на месте».
    on_place = await mark(c, s, event_id, ALICE, at_meeting_point=True)
    data = on_place.json()

    # Проверка ответа: отметка установлена, отъезда нет.
    assert data["at_meeting_point"] is True
    assert data["departed_at"] is None

    # Проверка: Борис видит отметку Алисы в своём трансфере.
    (alice_for_boris,) = [
        m for m in (await my_trip(c, event_id, BORIS))["transfer"]["members"] if not m["is_me"]
    ]
    assert alice_for_boris["at_meeting_point"] is True
    assert alice_for_boris["departed_at"] is None

    # Проверка: админ видит отметку в списке участников и счётчиках.
    participants = await admin_participants(c, event_id)
    assert participants["counters"]["at_meeting_point"] == 1
    assert participants["counters"]["departed"] == 0
    assert by_name(participants)["Алиса"]["application"]["at_meeting_point"] is True

    # Проверка БД и истории: флаг в заявке и marks_changed участника.
    alice_row = await application_row(s, event_id, ALICE)
    assert alice_row.at_meeting_point is True
    history = await audit_rows(s, uuid.UUID(event_id))
    marks = [row for row in history if row.action == AuditAction.MARKS_CHANGED]
    assert len(marks) == 1
    assert (marks[0].actor_kind, marks[0].application_id, marks[0].details) == (
        "participant",
        alice_row.id,
        {"at_meeting_point": True, "departed": False},
    )


async def test_departed_mark_is_visible_to_partner_and_admin(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Отметка «Уехал» видна попутчику и админу, сохраняя отметку «Я на месте»."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса и Борис в паре; Алиса уже отметилась «Я на месте».
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    await apply(c, s, event_id, BORIS, trip_b, wait=0)
    await mark(c, s, event_id, ALICE, at_meeting_point=True)

    # Действие: Алиса отмечает отъезд.
    left = await mark(c, s, event_id, ALICE, departed=True)
    data = left.json()

    # Проверка ответа: время отъезда появилось, отметка на месте сохранена.
    assert data["departed_at"] is not None
    assert data["at_meeting_point"] is True

    # Проверка: Борис видит обе отметки Алисы.
    (alice_for_boris,) = [
        m for m in (await my_trip(c, event_id, BORIS))["transfer"]["members"] if not m["is_me"]
    ]
    assert alice_for_boris["at_meeting_point"] is True
    assert alice_for_boris["departed_at"] == data["departed_at"]

    # Проверка: админ видит отметки в счётчиках, участниках и трансфере.
    participants = await admin_participants(c, event_id)
    assert participants["counters"]["at_meeting_point"] == 1
    assert participants["counters"]["departed"] == 1
    assert by_name(participants)["Алиса"]["application"]["departed_at"] is not None
    (alice_for_admin,) = [
        m
        for m in (await admin_transfers(c, event_id))[0]["members"]
        if m["contact"]["first_name"] == "Алиса"
    ]
    assert alice_for_admin["at_meeting_point"] is True
    assert alice_for_admin["departed_at"] is not None

    # Проверка БД и истории: departed_at в заявке, marks_changed с departed=true.
    alice_row = await application_row(s, event_id, ALICE)
    assert alice_row.departed_at is not None
    history = await audit_rows(s, uuid.UUID(event_id))
    last = history[-1]
    assert (last.action, last.details) == (
        "marks_changed",
        {"at_meeting_point": True, "departed": True},
    )


async def test_clearing_departed_mark_returns_application_to_transfer(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Исправление ошибочной отметки «Уехал» возвращает заявку в тот же трансфер."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса и Борис в паре; Алиса ошибочно отметила отъезд.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    pair = await apply(c, s, event_id, BORIS, trip_b, wait=0)
    pair_id = str(pair.json()["transfer_id"])
    gone = await mark(c, s, event_id, ALICE, departed=True)
    assert gone.json()["departed_at"] is not None

    # Действие: Алиса снимает отметку «Уехал».
    back = await mark(c, s, event_id, ALICE, departed=False)
    data = back.json()

    # Проверка ответа: departed_at снят, заявка снова assigned в той же паре.
    assert data["departed_at"] is None
    assert (data["status"], data["transfer_id"]) == ("assigned", pair_id)

    # Проверка: Борис видит снятую отметку у Алисы.
    (alice_for_boris,) = [
        m for m in (await my_trip(c, event_id, BORIS))["transfer"]["members"] if not m["is_me"]
    ]
    assert alice_for_boris["departed_at"] is None

    # Проверка БД: отметка снята, заявка и трансфер на месте.
    alice_row = await application_row(s, event_id, ALICE)
    assert (alice_row.departed_at, alice_row.status, alice_row.transfer_id) == (
        None,
        "assigned",
        uuid.UUID(pair_id),
    )
    assert await transfer_row(s, pair_id) is not None

    # Проверка истории: marks_changed с departed=false.
    history = await audit_rows(s, uuid.UUID(event_id))
    assert (history[-1].action, history[-1].details) == (
        "marks_changed",
        {"at_meeting_point": False, "departed": False},
    )


# ---------------------------------------------------------------- админ, доступ, хранение


async def test_admin_participants_counts_people_and_shows_applications(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Админ видит всех участников, счётчики людьми (спутник = 2) и привязку к трансферу."""
    c, s = api_client, db_session

    # Подготовка: группа из пятерых; пара А+Б и три ожидающие заявки, Дима со спутником.
    event_id, _ = await create_event_with_members(
        c, s, "Конференция", (ALICE, BORIS, VERA, GLEB, DIMA)
    )
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    trip_v = await add_trip(c, event_id, "DME", "2026-11-12T10:00:00", "S7 200")
    trip_g = await add_trip(c, event_id, "SVO", "2026-11-12T13:00:00", "SU 300")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    pair = await apply(c, s, event_id, BORIS, trip_b, wait=0)
    pair_id = str(pair.json()["transfer_id"])
    await apply(c, s, event_id, VERA, trip_v, wait=15)
    await apply(c, s, event_id, GLEB, trip_g, wait=15, baggage=1)
    await apply(c, s, event_id, DIMA, trip_g, wait=15, companion=True, baggage=2)

    # Действие: админ запрашивает участников группы.
    participants = await admin_participants(c, event_id)

    # Проверка счётчиков: Дима со спутником считается за двоих.
    assert participants["counters"] == {
        "expected": 6,
        "searching": 4,
        "assigned": 2,
        "solo": 0,
        "at_meeting_point": 0,
        "departed": 0,
    }
    people = by_name(participants)
    assert set(people) == {"Алиса", "Борис", "Вера", "Глеб", "Дима"}
    assert people["Дима"]["application"]["passengers"] == 2
    assert people["Алиса"]["application"]["transfer_id"] == pair_id
    assert people["Вера"]["contact"]["phone"] == VERA.phone


async def test_admin_transfers_lists_pair_with_members(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Админ видит созданную пару с её участниками."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса и Борис, они собраны в пару.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    pair = await apply(c, s, event_id, BORIS, trip_b, wait=0)
    pair_id = str(pair.json()["transfer_id"])

    # Действие: админ запрашивает трансферы группы.
    transfers = await admin_transfers(c, event_id)

    # Проверка: в списке одна активная пара с именами участников.
    assert [t["id"] for t in transfers] == [pair_id]
    assert transfers[0]["status"] == "active"
    assert transfers[0]["passengers_total"] == 2
    assert member_names(transfers[0]) == ["Алиса", "Борис"]


async def test_my_application_returns_saved_fields(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Повторное открытие заявки возвращает сохранённые рейс, ожидание и трансфер."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса и Борис, рейсы 10:00 и 10:10; собрана пара.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    pair = await apply(c, s, event_id, BORIS, trip_b, wait=0)
    pair_id = str(pair.json()["transfer_id"])

    # Действие: Алиса открывает свою заявку.
    again = await my_application(c, event_id, ALICE)

    # Проверка: статус, трансфер, рейс и ожидание сохранились.
    assert (again["status"], again["transfer_id"]) == ("assigned", pair_id)
    assert again["trip"]["id"] == trip_a
    assert again["max_wait_minutes"] == 15


async def test_me_events_shows_application_status(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Список моих событий показывает статус заявки участника."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса и Борис; Алиса и Борис собраны в пару.
    event_id, _ = await create_event_with_members(c, s, "Конференция", (ALICE, BORIS))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    await apply(c, s, event_id, BORIS, trip_b, wait=0)

    # Действие: Алиса запрашивает список своих событий.
    events = await call(c, "GET", "/me/events", ALICE, expect=200)

    # Проверка: группа отмечена как участническая, статус заявки assigned.
    assert [
        (e["id"], e["is_admin"], e["is_participant"], e["my_application_status"])
        for e in events.json()
    ] == [(event_id, False, True, "assigned")]


async def test_stranger_gets_404_on_event_api(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Посторонний получает 404 на API группы и не видит её в списке событий."""
    c, s = api_client, db_session

    # Подготовка: админ создал группу; посторонний с телефоном не является участником.
    event_id, _ = await create_event(c, "Закрытая")
    await share_phone(s, STRANGER)

    # Действие: посторонний пытается читать данные группы.
    await call(c, "GET", "/events/{event_id}", STRANGER, expect=404, event_id=event_id)
    await call(c, "GET", "/events/{event_id}/my-trip", STRANGER, expect=404, event_id=event_id)
    await call(
        c,
        "GET",
        "/events/{event_id}/admin/participants",
        STRANGER,
        expect=404,
        event_id=event_id,
    )
    await call(
        c,
        "GET",
        "/events/{event_id}/admin/transfers",
        STRANGER,
        expect=404,
        event_id=event_id,
    )

    # Проверка: членства нет, в списке событий пусто.
    assert await membership_row(s, event_id, STRANGER) is None
    events = await call(c, "GET", "/me/events", STRANGER, expect=200)
    assert events.json() == []


async def test_retention_deletes_expired_event_and_keeps_alive(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Retention удаляет просроченную группу со всем содержимым и оставляет живую."""
    c, s = api_client, db_session

    # Подготовка: старая группа с отъездом участника восемь дней назад.
    event_id, code = await create_event(c, "Старая")
    await join(c, s, ALICE, code)
    trip_id = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    await apply(c, s, event_id, ALICE, trip_id)
    await mark(c, s, event_id, ALICE, departed=True)
    stale = datetime.now(UTC) - timedelta(days=8)
    await s.execute(
        update(Application)
        .where(Application.event_id == uuid.UUID(event_id))
        .values(departed_at=stale)
    )
    second_id, _ = await create_event(
        c,
        "Живая",
        starts_on=str(date.today()),
        ends_on=str(date.today() + timedelta(days=2)),
    )
    await s.commit()

    # Действие: воркер применяет правило хранения.
    deleted = await delete_expired_events(s)

    # Проверка: удалена только просроченная группа, её содержимое ушло каскадом.
    assert deleted == 1
    assert await event_row(s, event_id) is None
    event_pk = uuid.UUID(event_id)
    memberships = await s.scalar(
        select(func.count()).select_from(Membership).where(Membership.event_id == event_pk)
    )
    applications = await s.scalar(
        select(func.count()).select_from(Application).where(Application.event_id == event_pk)
    )
    audits = await s.scalar(
        select(func.count()).select_from(AuditLog).where(AuditLog.event_id == event_pk)
    )
    assert (memberships, applications, audits) == (0, 0, 0)
    assert await event_row(s, second_id) is not None

    # Проверка API: приглашение и группа недоступны, живая группа открывается, профиль цел.
    gone_invite = await call(c, "GET", "/invites/{code}", ADMIN, expect=404, code=code.lower())
    assert gone_invite.json()["error"]["code"] == "INVITE_NOT_FOUND"
    await call(c, "GET", "/events/{event_id}", ADMIN, expect=404, event_id=event_id)
    await call(c, "GET", "/me", ADMIN, expect=200)
    alive = await call(c, "GET", "/events/{event_id}", ADMIN, expect=200, event_id=second_id)
    assert alive.json()["id"] == second_id
