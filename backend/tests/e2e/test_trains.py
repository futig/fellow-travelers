"""Пошаговые e2e-проверки поездов: ручные рейсы, вокзалы, подбор, правка и поставщик."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Application,
    AuditAction,
    AuditReason,
    NotifyKind,
    Transfer,
    TransportMode,
    Trip,
    TripStatus,
)
from app.providers import TripInfo
from app.services.jobs import JobOutcome, process_next
from tests.e2e.helpers import (
    ADMIN,
    ALICE,
    BORIS,
    DIMA,
    add_train,
    admin_transfers,
    application_row,
    apply,
    call,
    create_event,
    create_event_with_members,
    member_names,
    my_application,
    my_trip,
    notifications_of,
    station_id,
    transfer_row,
    trip_row,
)
from tests.e2e.mvp_helpers import board, install_provider, save_provider
from tests.helpers.audit_replay import audit_rows
from tests.helpers.invariants import assert_invariants
from tests.helpers.jobs import job_count, jobs_of, shared_session_factory

PROVIDER_TRAIN = TripInfo(
    provider_ref="train-ref",
    mode=TransportMode.TRAIN,
    number="038А",
    departure_code="s2006004",
    arrival_code="s9602494",
    scheduled_departure=datetime(2026, 11, 12, 5, 0, tzinfo=UTC),
    scheduled_arrival=datetime(2026, 11, 12, 9, 0, tzinfo=UTC),
    estimated_arrival=None,
    status=TripStatus.SCHEDULED,
)

SCHEDULED_ARRIVAL_UTC = datetime(2026, 11, 12, 7, 10, tzinfo=UTC)
DELAYED_ARRIVAL_UTC = datetime(2026, 11, 12, 7, 40, tzinfo=UTC)


async def search_train_preview(client: AsyncClient, event_id: str) -> list[dict[str, Any]]:
    """Поиск поезда 038а у поставщика через API группы."""
    response = await call(
        client,
        "GET",
        "/events/{event_id}/trips/search",
        ADMIN,
        expect=200,
        params={
            "mode": "train",
            "departure_location_id": await station_id(client, "MOW-LEN"),
            "arrival_location_id": await station_id(client, "SPB-MOS"),
            "date": "2026-11-12",
            "number": "038a",
        },
        event_id=event_id,
    )
    data: list[dict[str, Any]] = response.json()
    return data


async def setup_train_triple(
    client: AsyncClient, session: AsyncSession
) -> tuple[str, dict[str, Any], dict[str, Any], str]:
    """Группа Алиса, Борис, Дима и готовая тройка на двух близких поездах."""
    event_id, _ = await create_event_with_members(client, session, "Поезда", (ALICE, BORIS, DIMA))
    early = await add_train(
        client,
        event_id,
        "001а",
        departure_at="2026-11-12T07:00:00",
        arrival_at="2026-11-12T10:00:00",
    )
    late = await add_train(
        client,
        event_id,
        "002A",
        departure_at="2026-11-12T07:10:00",
        arrival_at="2026-11-12T10:10:00",
    )
    await apply(client, session, event_id, ALICE, early["id"], wait=15)
    pair = await apply(client, session, event_id, BORIS, early["id"], wait=15)
    transfer_id = str(pair.json()["transfer_id"])
    dima = await apply(client, session, event_id, DIMA, late["id"], wait=0)
    assert dima.json()["transfer_id"] == transfer_id
    return event_id, early, late, transfer_id


# ---------------------------------------------------------------- ручные поезда


async def test_admin_creates_manual_train_with_station_and_normalized_number(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Ручной поезд сохраняет вокзалы, нормализованный номер и время в +03:00."""
    c, s = api_client, db_session

    # Подготовка: группа и вокзалы отправления/прибытия.
    event_id, _ = await create_event(c, "Поезда")
    departure_id = await station_id(c, "MOW-LEN")
    arrival_id = await station_id(c, "SPB-MOS")
    payload: dict[str, Any] = {
        "mode": "train",
        "number": "001а",
        "departure_location_id": departure_id,
        "arrival_location_id": arrival_id,
        "scheduled_departure": "2026-11-12T07:00:00",
        "scheduled_arrival": "2026-11-12T10:00:00",
    }

    # Действие: админ добавляет ручной поезд.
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

    # Проверка ответа: номер нормализован в кириллицу, локации — вокзалы.
    assert (data["mode"], data["number"], data["source"]) == ("train", "001А", "manual")
    assert data["status"] == "scheduled"
    assert data["departure_location"]["code"] == "MOW-LEN"
    assert data["departure_location"]["kind"] == "station"
    assert data["arrival_location"]["code"] == "SPB-MOS"
    assert data["arrival_location"]["kind"] == "station"
    assert data["scheduled_departure"] == "2026-11-12T07:00:00+03:00"
    assert data["scheduled_arrival"] == "2026-11-12T10:00:00+03:00"
    assert data["estimated_arrival"] is None
    assert data["effective_arrival"] == "2026-11-12T10:00:00+03:00"

    # Проверка БД: рейс сохранён в UTC с source=manual и без provider_ref.
    row = await trip_row(s, data["id"])
    assert (row.mode, row.number, row.source, row.provider_ref) == (
        "train",
        "001А",
        "manual",
        None,
    )
    assert row.scheduled_departure == datetime(2026, 11, 12, 4, 0, tzinfo=UTC)
    assert row.scheduled_arrival == datetime(2026, 11, 12, 7, 0, tzinfo=UTC)
    assert row.estimated_arrival is None


async def test_second_manual_train_normalizes_number_and_lists_trips(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Второй ручной поезд нормализует латинскую букву и встаёт в список после первого."""
    c, s = api_client, db_session

    # Подготовка: группа и первый ручной поезд 001а.
    event_id, _ = await create_event(c, "Поезда")
    early = await add_train(
        c,
        event_id,
        "001а",
        departure_at="2026-11-12T07:00:00",
        arrival_at="2026-11-12T10:00:00",
    )

    # Действие: админ добавляет второй поезд 002A.
    late = await add_train(
        c,
        event_id,
        "002A",
        departure_at="2026-11-12T07:10:00",
        arrival_at="2026-11-12T10:10:00",
    )

    # Проверка ответа: латинская A нормализована в кириллическую А.
    assert (late["mode"], late["number"]) == ("train", "002А")

    # Проверка списка: оба поезда в порядке прибытия.
    trips = await call(c, "GET", "/events/{event_id}/trips", ADMIN, expect=200, event_id=event_id)
    assert [trip["id"] for trip in trips.json()] == [early["id"], late["id"]]

    # Проверка БД: два ручных поезда с нормализованными номерами.
    rows = list(
        (
            await s.scalars(
                select(Trip)
                .where(Trip.event_id == uuid.UUID(event_id))
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    assert {(row.number, row.mode, row.source) for row in rows} == {
        ("001А", "train", "manual"),
        ("002А", "train", "manual"),
    }


async def test_matching_forms_triple_on_close_manual_trains(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Дима на близком поезде занимает третье место в паре Алисы и Бориса."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса, Борис, Дима; поезда 001А и 002А с разницей 10 минут.
    event_id, _ = await create_event_with_members(c, s, "Поезда", (ALICE, BORIS, DIMA))
    early = await add_train(
        c,
        event_id,
        "001а",
        departure_at="2026-11-12T07:00:00",
        arrival_at="2026-11-12T10:00:00",
    )
    late = await add_train(
        c,
        event_id,
        "002A",
        departure_at="2026-11-12T07:10:00",
        arrival_at="2026-11-12T10:10:00",
    )
    alice = await apply(c, s, event_id, ALICE, early["id"], wait=15)
    assert alice.json()["status"] == "searching"
    pair = await apply(c, s, event_id, BORIS, early["id"], wait=15)
    assert pair.json()["status"] == "assigned"
    pair_id = str(pair.json()["transfer_id"])

    # Действие: Дима подаёт заявку с ожиданием 0 на поздний поезд.
    dima = await apply(c, s, event_id, DIMA, late["id"], wait=0)
    data = dima.json()

    # Проверка ответа: Дима в том же трансфере, что и пара.
    assert (data["status"], data["transfer_id"]) == ("assigned", pair_id)

    # Проверка БД и истории: один трансфер на трёх, посадка auto_match.
    transfer_count = await s.scalar(
        select(func.count()).select_from(Transfer).where(Transfer.event_id == uuid.UUID(event_id))
    )
    assert transfer_count == 1
    for who in (ALICE, BORIS, DIMA):
        row = await application_row(s, event_id, who)
        assert (row.status, row.transfer_id) == ("assigned", uuid.UUID(pair_id))
    history = await audit_rows(s, uuid.UUID(event_id))
    joined = history[-1]
    assert (joined.action, joined.reason, joined.actor_kind) == (
        "transfer_joined",
        "auto_match",
        "system",
    )
    assert joined.transfer_id == uuid.UUID(pair_id)


async def test_my_trip_shows_different_trains_in_triple(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """В my-trip участник тройки видит оба поезда, статус, состав и пассажиров."""
    c, s = api_client, db_session

    # Подготовка: готовая тройка на двух близких поездах.
    event_id, early, late, transfer_id = await setup_train_triple(c, s)

    # Действие: Алиса запрашивает экран «Моя поездка».
    view = await my_trip(c, event_id, ALICE)

    # Проверка заявки: рейс Алисы — поезд 001А, заявка назначена.
    assert view["application"]["status"] == "assigned"
    assert view["application"]["trip"]["mode"] == "train"
    assert view["application"]["trip"]["number"] == early["number"]

    # Проверка трансфера: тройка, у всех поезд, видны оба номера поездов.
    transfer = view["transfer"]
    assert transfer["id"] == transfer_id
    assert transfer["passengers_total"] == 3
    assert member_names(transfer) == ["Алиса", "Борис", "Дима"]
    assert all(member["trip_mode"] == "train" for member in transfer["members"])
    assert {member["trip_number"] for member in transfer["members"]} == {
        early["number"],
        late["number"],
    }


async def test_admin_board_shows_train_trips_and_people(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Табло показывает поезда, людей по поездам и счётчики назначенной тройки."""
    c, s = api_client, db_session

    # Подготовка: готовая тройка на двух близких поездах.
    event_id, early, late, _ = await setup_train_triple(c, s)

    # Действие: админ запрашивает табло группы.
    data = await board(c, event_id)

    # Проверка счётчиков и людей по поездам.
    assert data["counters"] == {
        "expected": 3,
        "searching": 0,
        "assigned": 3,
        "solo": 0,
        "at_meeting_point": 0,
        "departed": 0,
    }
    by_trip = {row["trip"]["id"]: row for row in data["trips"]}
    assert set(by_trip) == {early["id"], late["id"]}
    assert by_trip[early["id"]]["people"] == 2
    assert by_trip[late["id"]]["people"] == 1
    assert {row["trip"]["mode"] for row in data["trips"]} == {"train"}


async def test_admin_edits_train_estimated_arrival_updates_trip_and_enqueues_reconcile(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Правка расчётного времени поезда меняет effective_arrival, аудит, задание и уведомление."""
    c, s = api_client, db_session

    # Подготовка: группа и ручной поезд 002А с плановым прибытием 10:10.
    event_id, _ = await create_event(c, "Поезда")
    event_pk = uuid.UUID(event_id)
    late = await add_train(
        c,
        event_id,
        "002A",
        departure_at="2026-11-12T07:10:00",
        arrival_at="2026-11-12T10:10:00",
    )

    # Действие: админ ставит расчётное прибытие 10:40 (местное время вокзала).
    patched = await call(
        c,
        "PATCH",
        "/trips/{trip_id}",
        ADMIN,
        expect=200,
        json={"estimated_arrival": "2026-11-12T10:40:00"},
        trip_id=late["id"],
    )

    # Проверка ответа: расчётное и эффективное прибытие в +03:00.
    assert patched.json()["estimated_arrival"] == "2026-11-12T10:40:00+03:00"
    assert patched.json()["effective_arrival"] == "2026-11-12T10:40:00+03:00"

    # Проверка БД: estimated_arrival сохранён в UTC, effective_arrival следует за ним.
    row = await trip_row(s, late["id"])
    assert row.estimated_arrival == DELAYED_ARRIVAL_UTC
    assert row.effective_arrival == DELAYED_ARRIVAL_UTC

    # Проверка аудита: trip_updated admin_edit от админа с причиной изменения.
    history = await audit_rows(s, event_pk)
    (updated,) = [item for item in history if item.action == AuditAction.TRIP_UPDATED]
    assert (updated.reason, updated.trip_id, updated.actor_kind) == (
        AuditReason.ADMIN_EDIT,
        uuid.UUID(late["id"]),
        "admin",
    )
    assert updated.details["changed_fields"] == ["estimated_arrival"]
    assert updated.details["effective_arrival_before"] == SCHEDULED_ARRIVAL_UTC.isoformat()
    assert updated.details["effective_arrival_after"] == DELAYED_ARRIVAL_UTC.isoformat()

    # Проверка очередей: одно задание пересчёта и одно уведомление trip_changed.
    jobs = await jobs_of(s, event_pk)
    assert len(jobs) == 1
    assert (jobs[0].kind, jobs[0].status, jobs[0].trip_id) == (
        "reconcile_trip",
        "pending",
        uuid.UUID(late["id"]),
    )
    assert await job_count(s) == 1
    notifications = await notifications_of(s, event_id, kind=NotifyKind.TRIP_CHANGED)
    assert len(notifications) == 1
    assert (notifications[0].trip_id, notifications[0].status) == (
        uuid.UUID(late["id"]),
        "pending",
    )


async def test_worker_reconcile_after_train_delay_keeps_pair_and_marks_audit(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """После задержки поезда воркер исключает несовместимого, пара и аудит остаются."""
    c, s = api_client, db_session

    # Подготовка: тройка на поездах 001А/002А; поздний поезд задержан до 10:40.
    event_id, _, late, transfer_id = await setup_train_triple(c, s)
    event_pk = uuid.UUID(event_id)
    await call(
        c,
        "PATCH",
        "/trips/{trip_id}",
        ADMIN,
        expect=200,
        json={"estimated_arrival": "2026-11-12T10:40:00"},
        trip_id=late["id"],
    )
    assert await job_count(s) == 1

    # Действие: воркер выполняет задание пересчёта.
    factory = shared_session_factory(s)
    assert await process_next(factory) == JobOutcome.DONE
    assert await process_next(factory) is None

    # Проверка: Дима выведен в поиск, Алиса и Борис остались парой.
    dima_after = await my_application(c, event_id, DIMA)
    assert (dima_after["status"], dima_after["transfer_id"]) == ("searching", None)
    for who in (ALICE, BORIS):
        app = await my_application(c, event_id, who)
        assert (app["status"], app["transfer_id"]) == ("assigned", transfer_id)
    transfers = await admin_transfers(c, event_id)
    assert [t["id"] for t in transfers] == [transfer_id]
    assert member_names(transfers[0]) == ["Алиса", "Борис"]
    assert all(member["trip_mode"] == "train" for member in transfers[0]["members"])
    assert (await my_trip(c, event_id, DIMA))["transfer"] is None

    # Проверка БД, инвариантов и истории: очередь пуста, выход из-за incompatible_after_change.
    assert await jobs_of(s, event_pk) == []
    transfer = await transfer_row(s, transfer_id)
    assert transfer is not None
    members = list(
        (
            await s.scalars(
                select(Application.id).where(Application.transfer_id == uuid.UUID(transfer_id))
            )
        ).all()
    )
    assert len(members) == 2
    await assert_invariants(s, event_pk)
    history = await audit_rows(s, event_pk)
    (left,) = [row for row in history if row.action == AuditAction.TRANSFER_LEFT]
    assert (left.reason, left.trip_id, left.actor_kind) == (
        AuditReason.INCOMPATIBLE_AFTER_CHANGE,
        uuid.UUID(late["id"]),
        "system",
    )


# ---------------------------------------------------------------- поезд поставщика


async def test_provider_train_search_returns_preview_without_saving(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Поиск поезда у поставщика отдаёт превью с вокзалами и не пишет рейс в БД."""
    c, s = api_client, db_session

    # Подготовка: группа и фейковый поставщик с поездом 038А.
    install_provider(monkeypatch, [PROVIDER_TRAIN])
    event_id, _ = await create_event(c, "Поезд поставщика")

    # Действие: админ ищет поезд 038а у поставщика.
    preview = await search_train_preview(c, event_id)

    # Проверка ответа: одно превью поезда с вокзалами и временем +03:00.
    assert len(preview) == 1
    item = preview[0]
    assert item["provider_ref"] == "train-ref"
    assert (item["mode"], item["number"], item["source"]) == ("train", "038А", "provider")
    assert item["departure_location"]["code"] == "MOW-LEN"
    assert item["departure_location"]["kind"] == "station"
    assert item["arrival_location"]["code"] == "SPB-MOS"
    assert item["arrival_location"]["kind"] == "station"
    assert item["scheduled_departure"] == "2026-11-12T08:00:00+03:00"
    assert item["scheduled_arrival"] == "2026-11-12T12:00:00+03:00"
    assert item["estimated_arrival"] is None
    assert item["status"] == "scheduled"

    # Проверка: в группе и БД рейсов нет.
    trips = await call(c, "GET", "/events/{event_id}/trips", ADMIN, expect=200, event_id=event_id)
    assert trips.json() == []
    count = await s.scalar(
        select(func.count()).select_from(Trip).where(Trip.event_id == uuid.UUID(event_id))
    )
    assert count == 0


async def test_save_provider_train_persists_provider_trip(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сохранение поезда поставщика создаёт Trip с вокзалами, source=provider и provider_ref."""
    c, s = api_client, db_session

    # Подготовка: группа, поставщик и превью поезда 038А.
    install_provider(monkeypatch, [PROVIDER_TRAIN])
    event_id, _ = await create_event(c, "Поезд поставщика")
    (item,) = await search_train_preview(c, event_id)

    # Действие: админ сохраняет поезд из превью.
    saved = await save_provider(c, event_id, item)

    # Проверка ответа: поезд поставщика с вокзалами и тем же временем.
    assert (saved["mode"], saved["number"], saved["source"]) == ("train", "038А", "provider")
    assert saved["departure_location"]["kind"] == "station"
    assert saved["arrival_location"]["kind"] == "station"
    assert saved["scheduled_departure"] == item["scheduled_departure"]
    assert saved["scheduled_arrival"] == item["scheduled_arrival"]

    # Проверка БД: рейс поставщика сохранён в UTC.
    row = await trip_row(s, saved["id"])
    assert (row.mode, row.number, row.source, row.provider_ref) == (
        "train",
        "038А",
        "provider",
        "train-ref",
    )
    assert row.scheduled_departure == datetime(2026, 11, 12, 5, 0, tzinfo=UTC)
    assert row.scheduled_arrival == datetime(2026, 11, 12, 9, 0, tzinfo=UTC)
    assert row.estimated_arrival is None

    # Проверка списка: в группе один сохранённый поезд.
    trips = await call(c, "GET", "/events/{event_id}/trips", ADMIN, expect=200, event_id=event_id)
    assert [trip["id"] for trip in trips.json()] == [saved["id"]]


async def test_saving_same_provider_train_twice_returns_same_id(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Повторное сохранение поезда поставщика возвращает тот же id и не создаёт дубль."""
    c, s = api_client, db_session

    # Подготовка: группа, поставщик и уже сохранённый поезд.
    install_provider(monkeypatch, [PROVIDER_TRAIN])
    event_id, _ = await create_event(c, "Поезд поставщика")
    (item,) = await search_train_preview(c, event_id)
    saved = await save_provider(c, event_id, item)

    # Действие: админ повторно сохраняет тот же поезд.
    repeated = await save_provider(c, event_id, item)

    # Проверка ответа: тот же id и source=provider.
    assert repeated["id"] == saved["id"]
    assert repeated["source"] == "provider"

    # Проверка БД и списка: поезд один.
    count = await s.scalar(
        select(func.count()).select_from(Trip).where(Trip.event_id == uuid.UUID(event_id))
    )
    assert count == 1
    trips = await call(c, "GET", "/events/{event_id}/trips", ADMIN, expect=200, event_id=event_id)
    assert [trip["id"] for trip in trips.json()] == [saved["id"]]


async def test_matching_pair_on_saved_provider_train(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """На сохранённом поезде поставщика собирается пара ровно с одним трансфером."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса и Борис, сохранённый поезд поставщика, Алиса уже в поиске.
    install_provider(monkeypatch, [PROVIDER_TRAIN])
    event_id, _ = await create_event_with_members(c, s, "Поезд поставщика", (ALICE, BORIS))
    (item,) = await search_train_preview(c, event_id)
    saved = await save_provider(c, event_id, item)
    await apply(c, s, event_id, ALICE, saved["id"], wait=15)

    # Действие: Борис подаёт совместимую заявку на тот же поезд.
    boris = await apply(c, s, event_id, BORIS, saved["id"], wait=15)
    data = boris.json()

    # Проверка ответа: Борис собран в трансфер.
    assert data["status"] == "assigned"
    pair_id = data["transfer_id"]
    assert pair_id is not None

    # Проверка my-trip: у обоих поезд поставщика и общий трансфер.
    for who in (ALICE, BORIS):
        view = await my_trip(c, event_id, who)
        assert view["application"]["status"] == "assigned"
        assert view["application"]["trip"]["mode"] == "train"
        assert view["application"]["trip"]["source"] == "provider"
        assert view["transfer"]["id"] == pair_id
        assert member_names(view["transfer"]) == ["Алиса", "Борис"]
        assert {member["trip_mode"] for member in view["transfer"]["members"]} == {"train"}

    # Проверка admin-transfers и БД: один трансфер с двумя заявками.
    transfers = await admin_transfers(c, event_id)
    assert [t["id"] for t in transfers] == [pair_id]
    for who in (ALICE, BORIS):
        row = await application_row(s, event_id, who)
        assert (row.status, row.transfer_id) == ("assigned", uuid.UUID(pair_id))
    await assert_invariants(s, uuid.UUID(event_id))
