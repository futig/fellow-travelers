"""Пошаговые e2e-проверки MVP: поставщик рейсов, уведомления, воркер и ручные составы.

Поставщик расписаний подменяется фейком через `services.trips_provider.get_provider`,
бот — фейк с `send_message`; воркер вызывается напрямую (`poll_due_trips`, `process_next`,
`process_next_notification`) на `shared_session_factory`.
"""

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import (
    Application,
    AuditAction,
    AuditReason,
    NotifyKind,
    Trip,
)
from app.services.jobs import JobOutcome, process_next
from app.services.notifications import process_next_notification
from app.services.trips_provider import poll_due_trips, reset_poll_budget
from tests.e2e.helpers import (
    ADMIN,
    ALICE,
    BORIS,
    DESTINATION,
    DIMA,
    GLEB,
    VERA,
    act,
    add_trip,
    admin_transfers,
    application_row,
    apply,
    call,
    create_event,
    create_event_with_members,
    event_row,
    member_names,
    my_application,
    my_trip,
    notifications_of,
    transfer_row,
    trip_row,
)
from tests.e2e.mvp_helpers import (
    ARRIVE_F2,
    DELAYED_F2,
    F1,
    F2,
    FLATE,
    NEW_INSTRUCTION,
    POLL_NOW,
    POLL_UPDATED_AT,
    TRACKING_ID,
    RecordingBot,
    board,
    flight,
    install_provider,
    save_provider,
    search_provider,
    seed_provider_trips,
)
from tests.helpers.audit_replay import audit_rows
from tests.helpers.invariants import assert_invariants
from tests.helpers.jobs import job_count, jobs_of, shared_session_factory

# ---------------------------------------------------------------- поиск и сохранение рейсов


async def test_provider_search_returns_preview_without_saving(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Поиск у поставщика отдаёт только превью и ничего не сохраняет в группу."""
    c, s = api_client, db_session

    # Подготовка: группа и фейковый поставщик с двумя рейсами SU1234.
    install_provider(monkeypatch, [F1, F2])
    event_id, _ = await create_event(c, "MVP")

    # Действие: админ ищет рейс SU 1234 у поставщика.
    preview = await search_provider(c, event_id)

    # Проверка ответа: два превью рейсов с нужными полями и источником provider.
    assert [trip["provider_ref"] for trip in preview] == ["f1", "f2"]
    for trip in preview:
        assert trip["number"] == "SU1234"
        assert trip["departure_location"]["code"] == "LED"
        assert trip["arrival_location"]["code"] == "SVO"
        assert trip["source"] == "provider"
        assert trip["status"] == "scheduled"
        assert trip["estimated_arrival"] is None
    assert preview[0]["scheduled_departure"] == "2026-11-12T10:00:00+03:00"
    assert preview[0]["scheduled_arrival"] == "2026-11-12T13:00:00+03:00"

    # Проверка: в группе рейсов нет и в БД пусто.
    trips = await call(c, "GET", "/events/{event_id}/trips", ADMIN, expect=200, event_id=event_id)
    assert trips.json() == []
    saved_count = await s.scalar(
        select(func.count()).select_from(Trip).where(Trip.event_id == uuid.UUID(event_id))
    )
    assert saved_count == 0


async def test_saving_provider_trip_persists_trip_with_provider_source(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сохранение выбранного рейса поставщика создаёт Trip с source=provider."""
    c, s = api_client, db_session

    # Подготовка: группа, поставщик и полученное превью первого рейса.
    install_provider(monkeypatch, [F1, F2])
    event_id, _ = await create_event(c, "MVP")
    preview = await search_provider(c, event_id)

    # Действие: админ сохраняет первый рейс из превью.
    saved = await save_provider(c, event_id, preview[0])

    # Проверка ответа: рейс пришёл от поставщика, время в таймзоне SVO.
    assert saved["number"] == "SU1234"
    assert saved["departure_location"]["code"] == "LED"
    assert saved["arrival_location"]["code"] == "SVO"
    assert saved["source"] == "provider"
    assert saved["status"] == "scheduled"
    assert saved["estimated_arrival"] is None
    assert saved["scheduled_departure"] == "2026-11-12T10:00:00+03:00"
    assert saved["scheduled_arrival"] == "2026-11-12T13:00:00+03:00"

    # Проверка БД: сохранён UTC-рейс с provider_ref=f1 и source=provider.
    row = await trip_row(s, saved["id"])
    assert (row.mode, row.number, row.source, row.provider_ref) == (
        "flight",
        "SU1234",
        "provider",
        "f1",
    )
    assert row.scheduled_departure == datetime(2026, 11, 12, 7, 0, tzinfo=UTC)
    assert row.scheduled_arrival == datetime(2026, 11, 12, 10, 0, tzinfo=UTC)
    assert row.estimated_arrival is None

    # Проверка: рейс виден в расписании группы.
    trips = await call(c, "GET", "/events/{event_id}/trips", ADMIN, expect=200, event_id=event_id)
    assert [trip["id"] for trip in trips.json()] == [saved["id"]]


async def test_second_provider_trip_is_saved_separately_and_listed(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Второй сохранённый рейс получает свой id и встаёт в список после первого."""
    c, s = api_client, db_session

    # Подготовка: группа, поставщик, превью и сохранённый первый рейс.
    install_provider(monkeypatch, [F1, F2])
    event_id, _ = await create_event(c, "MVP")
    preview = await search_provider(c, event_id)
    first = await save_provider(c, event_id, preview[0])

    # Действие: админ сохраняет второй рейс из превью.
    second = await save_provider(c, event_id, preview[1])

    # Проверка ответа: отдельный рейс с теми же номером и маршрутом.
    assert second["id"] != first["id"]
    assert (second["mode"], second["number"], second["source"]) == (
        "flight",
        "SU1234",
        "provider",
    )
    assert second["departure_location"]["code"] == "LED"
    assert second["arrival_location"]["code"] == "SVO"
    assert second["status"] == "scheduled"
    assert second["estimated_arrival"] is None

    # Проверка списка: оба рейса в порядке прибытия (13:00, затем 13:10).
    trips = await call(c, "GET", "/events/{event_id}/trips", ADMIN, expect=200, event_id=event_id)
    assert [trip["id"] for trip in trips.json()] == [first["id"], second["id"]]

    # Проверка БД: два рейса поставщика с разными provider_ref.
    rows = list(
        (
            await s.scalars(
                select(Trip)
                .where(Trip.event_id == uuid.UUID(event_id))
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    assert {(row.provider_ref, row.source) for row in rows} == {
        ("f1", "provider"),
        ("f2", "provider"),
    }


async def test_repeated_provider_search_returns_same_preview_without_duplicates(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Повторный поиск отдаёт тот же список превью и не создаёт дублей в БД."""
    c, s = api_client, db_session

    # Подготовка: группа и уже сохранённые рейсы f1 и f2.
    install_provider(monkeypatch, [F1, F2])
    event_id, _ = await create_event(c, "MVP")
    saved = await seed_provider_trips(c, event_id, "f1", "f2")
    assert len(saved) == 2

    # Действие: админ повторно ищет тот же рейс у поставщика.
    again = await search_provider(c, event_id)

    # Проверка: те же два превью, дублей сохранённых рейсов нет.
    assert [trip["provider_ref"] for trip in again] == ["f1", "f2"]
    count = await s.scalar(
        select(func.count()).select_from(Trip).where(Trip.event_id == uuid.UUID(event_id))
    )
    assert count == 2


@pytest.mark.parametrize("index", [0, 1], ids=["f1", "f2"])
async def test_saving_same_provider_trip_again_returns_existing_id(
    api_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    index: int,
) -> None:
    """Повторное сохранение рейса поставщика возвращает тот же id и не плодит дублей."""
    c, s = api_client, db_session

    # Подготовка: группа и сохранённые рейсы f1 и f2.
    install_provider(monkeypatch, [F1, F2])
    event_id, _ = await create_event(c, "MVP")
    saved = await seed_provider_trips(c, event_id, "f1", "f2")
    saved_ids = [item["id"] for item in saved]
    expected_id = saved_ids[index]
    preview = await search_provider(c, event_id)

    # Действие: админ повторно сохраняет тот же рейс из превью.
    repeated = await save_provider(c, event_id, preview[index])

    # Проверка: id совпал, в группе по-прежнему два рейса.
    assert repeated["id"] == expected_id
    trips = await call(c, "GET", "/events/{event_id}/trips", ADMIN, expect=200, event_id=event_id)
    assert [trip["id"] for trip in trips.json()] == saved_ids
    count = await s.scalar(
        select(func.count()).select_from(Trip).where(Trip.event_id == uuid.UUID(event_id))
    )
    assert count == 2


async def test_late_provider_trip_appears_in_search_preview(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Появление позднего рейса у поставщика добавляет его в превью, не трогая БД."""
    c, s = api_client, db_session

    # Подготовка: группа, сохранённые f1 и f2, затем у поставщика появляется поздний рейс.
    provider = install_provider(monkeypatch, [F1, F2])
    event_id, _ = await create_event(c, "MVP")
    await seed_provider_trips(c, event_id, "f1", "f2")
    provider.flights.append(FLATE)

    # Действие: админ повторно ищет рейс SU 1234.
    preview = await search_provider(c, event_id)

    # Проверка превью: три рейса, поздний — последний по времени вылета.
    assert [trip["provider_ref"] for trip in preview] == ["f1", "f2", FLATE.provider_ref]
    late = preview[-1]
    assert (late["number"], late["arrival_location"]["code"], late["source"]) == (
        "SU1234",
        "SVO",
        "provider",
    )
    assert late["scheduled_arrival"] == "2026-11-12T16:00:00+03:00"

    # Проверка БД: поиск ничего не сохранил, там всё ещё два рейса.
    rows = list(
        (
            await s.scalars(
                select(Trip)
                .where(Trip.event_id == uuid.UUID(event_id))
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    assert {row.provider_ref for row in rows} == {"f1", "f2"}


async def test_saving_late_provider_trip_adds_only_it_without_duplicates(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сохранение позднего рейса добавляет только его, соседние рейсы не дублируются."""
    c, s = api_client, db_session

    # Подготовка: группа, сохранённые f1 и f2, поздний рейс появился в поиске.
    provider = install_provider(monkeypatch, [F1, F2])
    event_id, _ = await create_event(c, "MVP")
    saved = await seed_provider_trips(c, event_id, "f1", "f2")
    old_ids = [item["id"] for item in saved]
    provider.flights.append(FLATE)
    preview = await search_provider(c, event_id)
    (late_preview,) = [trip for trip in preview if trip["provider_ref"] == FLATE.provider_ref]

    # Действие: админ сохраняет поздний рейс.
    saved_late = await save_provider(c, event_id, late_preview)

    # Проверка: новый id, в списке ровно три рейса.
    assert saved_late["id"] not in old_ids
    trips = await call(c, "GET", "/events/{event_id}/trips", ADMIN, expect=200, event_id=event_id)
    assert {trip["id"] for trip in trips.json()} == {*old_ids, saved_late["id"]}
    assert len(trips.json()) == 3

    # Проверка БД: три рейса поставщика без дублей f1/f2.
    rows = list(
        (
            await s.scalars(
                select(Trip)
                .where(Trip.event_id == uuid.UUID(event_id))
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    assert sorted(row.provider_ref or "" for row in rows) == ["f-late", "f1", "f2"]


# ---------------------------------------------------------------- подбор, доска и правки


async def test_companion_and_two_baggage_do_not_fit_full_pair(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Спутник и два багажа Веры не влезают к паре с одним багажом у каждого."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса, Борис, Вера; пара А+Б с багажом по одному на рейсах f1/f2.
    install_provider(monkeypatch, [F1, F2])
    event_id, _ = await create_event_with_members(c, s, "MVP", (ALICE, BORIS, VERA))
    f1, f2 = await seed_provider_trips(c, event_id, "f1", "f2")
    await apply(c, s, event_id, ALICE, f1["id"], wait=15, baggage=1)
    pair = await apply(c, s, event_id, BORIS, f2["id"], wait=0, baggage=1)
    pair_id = str(pair.json()["transfer_id"])
    assert pair.json()["status"] == "assigned"

    # Действие: Вера подаёт заявку со спутником и двумя местами багажа.
    vera = await apply(c, s, event_id, VERA, f1["id"], wait=15, companion=True, baggage=2)
    data = vera.json()

    # Проверка: пассажиров было бы 4 > 3, багажа 4 > 2 — Вера остаётся в поиске.
    assert (data["status"], data["transfer_id"], data["passengers"]) == (
        "searching",
        None,
        2,
    )
    for who in (ALICE, BORIS):
        app = await my_application(c, event_id, who)
        assert (app["status"], app["transfer_id"]) == ("assigned", pair_id)
    transfers = await admin_transfers(c, event_id)
    assert [t["id"] for t in transfers] == [pair_id]
    assert member_names(transfers[0]) == ["Алиса", "Борис"]
    assert await transfer_row(s, pair_id) is not None


async def test_admin_board_counts_people_by_trip(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Табло считает людей (спутник = 2), а не заявки, и группирует их по рейсам."""
    c, s = api_client, db_session

    # Подготовка: пара А+Б на f1/f2 и Вера со спутником в поиске на f1.
    install_provider(monkeypatch, [F1, F2])
    event_id, _ = await create_event_with_members(c, s, "MVP", (ALICE, BORIS, VERA))
    f1, f2 = await seed_provider_trips(c, event_id, "f1", "f2")
    alice = await apply(c, s, event_id, ALICE, f1["id"], wait=15, baggage=1)
    boris = await apply(c, s, event_id, BORIS, f2["id"], wait=0, baggage=1)
    vera = await apply(c, s, event_id, VERA, f1["id"], wait=15, companion=True, baggage=2)

    # Действие: админ запрашивает табло группы.
    data = await board(c, event_id)

    # Проверка счётчиков: searching = Вера со спутником (2), assigned = пара (2).
    assert data["counters"] == {
        "expected": 4,
        "searching": 2,
        "assigned": 2,
        "solo": 0,
        "at_meeting_point": 0,
        "departed": 0,
    }

    # Проверка людей по рейсам: на f1 Алиса и Вера со спутником — 3 человека.
    by_trip = {row["trip"]["id"]: row for row in data["trips"]}
    assert set(by_trip) == {f1["id"], f2["id"]}
    assert by_trip[f1["id"]]["people"] == 3
    assert set(by_trip[f1["id"]]["application_ids"]) == {
        alice.json()["id"],
        vera.json()["id"],
    }
    assert by_trip[f2["id"]]["people"] == 1
    assert by_trip[f2["id"]]["application_ids"] == [boris.json()["id"]]


async def test_compatible_edit_of_assigned_application_keeps_pair_on_provider_trips(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Совместимая правка назначенной заявки сохраняет пару и меняет effective_arrival."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса и Борис, пара на провайдерских рейсах f1 и f2.
    install_provider(monkeypatch, [F1, F2])
    event_id, _ = await create_event_with_members(c, s, "MVP", (ALICE, BORIS))
    f1, f2 = await seed_provider_trips(c, event_id, "f1", "f2")
    await apply(c, s, event_id, ALICE, f1["id"], wait=15, baggage=1)
    pair = await apply(c, s, event_id, BORIS, f2["id"], wait=0, baggage=1)
    pair_id = str(pair.json()["transfer_id"])
    boris_id = str(pair.json()["id"])

    # Действие: Борис переходит на рейс f1 с ожиданием 15 минут.
    edited = await apply(c, s, event_id, BORIS, f1["id"], wait=15, baggage=1, expect=200)
    data = edited.json()

    # Проверка ответа: тот же трансфер, новый рейс.
    assert (data["status"], data["transfer_id"]) == ("assigned", pair_id)
    assert data["trip"]["id"] == f1["id"]

    # Проверка my-trip Алисы: у Бориса application_id совпал, прибытие стало 13:00+03:00.
    alice_view = await my_trip(c, event_id, ALICE)
    (boris_member,) = [m for m in alice_view["transfer"]["members"] if not m["is_me"]]
    assert boris_member["application_id"] == boris_id
    assert boris_member["effective_arrival"] == "2026-11-12T13:00:00+03:00"

    # Проверка БД: заявка Бориса на f1 в том же трансфере.
    boris_row = await application_row(s, event_id, BORIS)
    assert (boris_row.status, boris_row.trip_id, boris_row.transfer_id) == (
        "assigned",
        uuid.UUID(f1["id"]),
        uuid.UUID(pair_id),
    )


async def test_edit_of_searching_application_to_late_trip_keeps_searching(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Правка заявки в поиске на поздний рейс оставляет её в поиске без трансфера."""
    c, s = api_client, db_session

    # Подготовка: группа А, Б, В; пара А+Б и Вера в поиске на рейсе f1.
    install_provider(monkeypatch, [F1, F2, FLATE])
    event_id, _ = await create_event_with_members(c, s, "MVP", (ALICE, BORIS, VERA))
    f1, f2, flate = await seed_provider_trips(c, event_id, "f1", "f2", FLATE.provider_ref)
    await apply(c, s, event_id, ALICE, f1["id"], wait=15, baggage=1)
    await apply(c, s, event_id, BORIS, f2["id"], wait=0, baggage=1)
    vera = await apply(c, s, event_id, VERA, f1["id"], wait=15, companion=True, baggage=2)
    assert vera.json()["status"] == "searching"

    # Действие: Вера переходит на поздний рейс.
    edited = await apply(
        c, s, event_id, VERA, flate["id"], wait=15, companion=True, baggage=2, expect=200
    )
    data = edited.json()

    # Проверка ответа: Вера по-прежнему в поиске без трансфера.
    assert (data["status"], data["transfer_id"]) == ("searching", None)
    assert data["trip"]["id"] == flate["id"]

    # Проверка БД и истории: сменился только trip_id.
    vera_row = await application_row(s, event_id, VERA)
    assert vera_row.trip_id == uuid.UUID(flate["id"])
    history = await audit_rows(s, uuid.UUID(event_id))
    last = history[-1]
    assert (last.action, last.actor_kind, last.reason) == (
        "application_updated",
        "participant",
        None,
    )
    assert last.details["changed_fields"] == ["trip_id"]
    assert last.details["status"] == "searching"


async def test_third_compatible_application_completes_provider_pair(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Совместимая третья заявка дополняет пару на рейсах поставщика до тройки."""
    c, s = api_client, db_session

    # Подготовка: группа А, Б, Г; пара А+Б на рейсах f1 и f2.
    install_provider(monkeypatch, [F1, F2])
    event_id, _ = await create_event_with_members(c, s, "MVP", (ALICE, BORIS, GLEB))
    f1, f2 = await seed_provider_trips(c, event_id, "f1", "f2")
    await apply(c, s, event_id, ALICE, f1["id"], wait=15, baggage=1)
    pair = await apply(c, s, event_id, BORIS, f2["id"], wait=0, baggage=1)
    pair_id = str(pair.json()["transfer_id"])

    # Действие: Глеб подаёт совместимую заявку на f2.
    gleb = await apply(c, s, event_id, GLEB, f2["id"], wait=15)
    data = gleb.json()

    # Проверка ответа: Глеб в том же трансфере.
    assert (data["status"], data["transfer_id"]) == ("assigned", pair_id)

    # Проверка admin-transfers и my-trip: состав тройка Алиса, Борис, Глеб.
    transfers = await admin_transfers(c, event_id)
    assert [t["id"] for t in transfers] == [pair_id]
    assert member_names(transfers[0]) == ["Алиса", "Борис", "Глеб"]
    for who in (ALICE, BORIS, GLEB):
        view = await my_trip(c, event_id, who)
        assert view["transfer"]["id"] == pair_id
        assert member_names(view["transfer"]) == ["Алиса", "Борис", "Глеб"]

    # Проверка истории: Глеб посажен через transfer_joined auto_match.
    history = await audit_rows(s, uuid.UUID(event_id))
    joined = history[-1]
    assert (joined.action, joined.reason, joined.actor_kind) == (
        "transfer_joined",
        "auto_match",
        "system",
    )
    assert joined.transfer_id == uuid.UUID(pair_id)


# ---------------------------------------------------------------- уведомления и воркер


async def test_patch_event_points_enqueues_notification(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Смена инструкции группы ставит уведомление event_points_changed."""
    c, s = api_client, db_session

    # Подготовка: группа с двумя участниками.
    event_id, _ = await create_event_with_members(c, s, "MVP", (ALICE, BORIS))

    # Действие: админ меняет инструкцию встречи.
    patched = await call(
        c,
        "PATCH",
        "/events/{event_id}",
        ADMIN,
        expect=200,
        json={"meeting_instruction": NEW_INSTRUCTION},
        event_id=event_id,
    )

    # Проверка ответа и БД: новая инструкция сохранена.
    assert patched.json()["meeting_instruction"] == NEW_INSTRUCTION
    row = await event_row(s, event_id)
    assert row is not None
    assert row.meeting_instruction == NEW_INSTRUCTION

    # Проверка очереди: одно ожидающее уведомление event_points_changed без рейса.
    rows = await notifications_of(s, event_id)
    assert len(rows) == 1
    assert (rows[0].kind, rows[0].status, rows[0].trip_id) == (
        NotifyKind.EVENT_POINTS_CHANGED,
        "pending",
        None,
    )


async def test_notification_worker_delivers_transfers_and_points_changes(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Воркер рассылает оба уведомления участникам и админу с кнопкой управления."""
    c, s = api_client, db_session

    # Подготовка: группа из четырёх участников и пара А+Б (ставит transfers_changed).
    event_id, _ = await create_event_with_members(c, s, "MVP", (ALICE, BORIS, VERA, GLEB))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    await apply(c, s, event_id, BORIS, trip_b, wait=0)
    # Смена инструкции ставит второе уведомление — event_points_changed.
    await call(
        c,
        "PATCH",
        "/events/{event_id}",
        ADMIN,
        expect=200,
        json={"meeting_instruction": NEW_INSTRUCTION},
        event_id=event_id,
    )
    pending = await notifications_of(s, event_id)
    assert {row.kind for row in pending} == {
        NotifyKind.TRANSFERS_CHANGED,
        NotifyKind.EVENT_POINTS_CHANGED,
    }

    # Действие: воркер-дренаж рассылает всю очередь уведомлений.
    factory = shared_session_factory(s)
    bot = RecordingBot()
    drained = 0
    while await process_next_notification(factory, bot):
        drained += 1

    # Проверка: обработаны оба уведомления, очередь пуста.
    assert drained == 2
    assert await notifications_of(s, event_id) == []
    assert await process_next_notification(factory, bot) is False

    # Проверка доставки: по 5 адресатов на каждое уведомление, всего 10 сообщений.
    assert len(bot.sent) == 10
    assert {chat_id for chat_id, _, _ in bot.sent} == {
        person.telegram_id for person in (ADMIN, ALICE, BORIS, VERA, GLEB)
    }
    # Первое сообщение — участнику в мини-ап группы, последнее — админу с кнопкой управления.
    (first_chat_id, _, first_url) = bot.sent[0]
    assert first_chat_id != ADMIN.telegram_id
    assert first_url.endswith(f"startapp=event_{event_id}")
    (last_chat_id, _, last_url) = bot.sent[-1]
    assert last_chat_id == ADMIN.telegram_id
    assert last_url.endswith(f"startapp=admin_{event_id}")


async def test_poll_due_trips_updates_delayed_provider_trip(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Опрос поставщика обновляет задержанный рейс, пишет аудит, задание и уведомление."""
    c, s = api_client, db_session

    # Подготовка: группа с тремя рейсами поставщика; рейсы стали дью, f2 задержан.
    provider = install_provider(monkeypatch, [F1, F2, FLATE])
    event_id, _ = await create_event(c, "MVP")
    event_pk = uuid.UUID(event_id)
    saved = await seed_provider_trips(c, event_id, "f1", "f2", FLATE.provider_ref)
    f2_id = saved[1]["id"]
    reset_poll_budget()
    await s.execute(
        update(Trip).where(Trip.event_id == event_pk).values(updated_at=POLL_UPDATED_AT)
    )
    await s.commit()
    provider.fresh["f2"] = flight("f2", estimated_at=DELAYED_F2)

    # Действие: воркер опрашивает поставщика на момент POLL_NOW.
    polled = await poll_due_trips(shared_session_factory(s), provider, now=POLL_NOW)

    # Проверка: опрошены все три дью-рейса.
    assert polled == 3

    # Проверка БД: у f2 обновились расчётное прибытие и effective_arrival.
    row = await trip_row(s, f2_id)
    assert (row.estimated_arrival, row.effective_arrival) == (DELAYED_F2, DELAYED_F2)
    assert row.source == "provider"

    # Проверка истории: одна запись TRIP_UPDATED provider_update от системы.
    history = await audit_rows(s, event_pk)
    updated = [item for item in history if item.action == AuditAction.TRIP_UPDATED]
    assert len(updated) == 1
    assert (
        updated[0].reason,
        updated[0].trip_id,
        updated[0].actor_kind,
        updated[0].actor_user_id,
    ) == (AuditReason.PROVIDER_UPDATE, uuid.UUID(f2_id), "system", None)
    assert updated[0].details["changed_fields"] == ["estimated_arrival"]
    assert updated[0].details["effective_arrival_before"] == ARRIVE_F2.isoformat()
    assert updated[0].details["effective_arrival_after"] == DELAYED_F2.isoformat()

    # Проверка очередей: одно задание пересчёта и одно уведомление trip_changed на f2.
    jobs = await jobs_of(s, event_pk)
    assert len(jobs) == 1
    assert (jobs[0].kind, jobs[0].status, jobs[0].trip_id) == (
        "reconcile_trip",
        "pending",
        uuid.UUID(f2_id),
    )
    assert await job_count(s) == 1
    notifications = await notifications_of(s, event_id, kind=NotifyKind.TRIP_CHANGED)
    assert len(notifications) == 1
    assert (notifications[0].trip_id, notifications[0].status) == (
        uuid.UUID(f2_id),
        "pending",
    )


async def test_worker_reconcile_excludes_member_after_trip_delay(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Воркер после задержки рейса исключает несовместимого участника, пара остаётся."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса, Борис, Глеб; тройка А+Б на f1 и Глеб на f2.
    install_provider(monkeypatch, [F1, F2])
    event_id, _ = await create_event_with_members(c, s, "MVP", (ALICE, BORIS, GLEB))
    event_pk = uuid.UUID(event_id)
    f1, f2 = await seed_provider_trips(c, event_id, "f1", "f2")
    await apply(c, s, event_id, ALICE, f1["id"], wait=15, baggage=1)
    pair = await apply(c, s, event_id, BORIS, f1["id"], wait=15, baggage=1)
    pair_id = str(pair.json()["transfer_id"])
    gleb = await apply(c, s, event_id, GLEB, f2["id"], wait=15)
    assert gleb.json()["transfer_id"] == pair_id
    # Правка рейса f2 задерживает прибытие на 40 минут и ставит задание пересчёта.
    await call(
        c,
        "PATCH",
        "/trips/{trip_id}",
        ADMIN,
        expect=200,
        json={"estimated_arrival": "2026-11-12T13:40:00"},
        trip_id=f2["id"],
    )
    assert await job_count(s) == 1

    # Действие: воркер выполняет задание пересчёта.
    factory = shared_session_factory(s)
    assert await process_next(factory) == JobOutcome.DONE
    assert await process_next(factory) is None

    # Проверка: Глеб выведен в поиск, Алиса и Борис остались парой в том же трансфере.
    gleb_after = await my_application(c, event_id, GLEB)
    assert (gleb_after["status"], gleb_after["transfer_id"]) == ("searching", None)
    for who in (ALICE, BORIS):
        app = await my_application(c, event_id, who)
        assert (app["status"], app["transfer_id"]) == ("assigned", pair_id)
    transfers = await admin_transfers(c, event_id)
    assert [t["id"] for t in transfers] == [pair_id]
    assert member_names(transfers[0]) == ["Алиса", "Борис"]
    assert (await my_trip(c, event_id, GLEB))["transfer"] is None

    # Проверка БД, инвариантов и истории: очередь пуста, transfer_left incompatible_after_change.
    assert await jobs_of(s, event_pk) == []
    transfer = await transfer_row(s, pair_id)
    assert transfer is not None
    members = list(
        (
            await s.scalars(
                select(Application.id).where(Application.transfer_id == uuid.UUID(pair_id))
            )
        ).all()
    )
    assert len(members) == 2
    await assert_invariants(s, event_pk)
    history = await audit_rows(s, event_pk)
    left = [row for row in history if row.action == AuditAction.TRANSFER_LEFT]
    assert len(left) == 1
    assert (left[0].reason, left[0].trip_id, left[0].actor_kind) == (
        AuditReason.INCOMPATIBLE_AFTER_CHANGE,
        uuid.UUID(f2["id"]),
        "system",
    )


# ---------------------------------------------------------------- админские действия


async def test_admin_marks_transfer_departed(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Админ отмечает отъезд трансфера: всем заявкам departed_at, трансфер departed."""
    c, s = api_client, db_session

    # Подготовка: группа Алиса и Борис, они собраны в пару.
    event_id, _ = await create_event_with_members(c, s, "MVP", (ALICE, BORIS))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    pair = await apply(c, s, event_id, BORIS, trip_b, wait=0)
    pair_id = str(pair.json()["transfer_id"])

    # Действие: админ отмечает отъезд всего трансфера.
    departed = await call(
        c,
        "POST",
        "/events/{event_id}/admin/transfers/{transfer_id}/departed",
        ADMIN,
        expect=200,
        event_id=event_id,
        transfer_id=pair_id,
    )

    # Проверка ответа: статус трансфера departed.
    assert departed.json()["status"] == "departed"

    # Проверка admin-transfers: у всех членов появилось время отъезда.
    transfers = await admin_transfers(c, event_id)
    assert [(t["id"], t["status"]) for t in transfers] == [(pair_id, "departed")]
    for name in ("Алиса", "Борис"):
        (member,) = [m for m in transfers[0]["members"] if m["contact"]["first_name"] == name]
        assert member["departed_at"] is not None

    # Проверка БД: трансфер departed, обе заявки с departed_at.
    transfer = await transfer_row(s, pair_id)
    assert transfer is not None
    assert transfer.status == "departed"
    for who in (ALICE, BORIS):
        row = await application_row(s, event_id, who)
        assert row.departed_at is not None

    # Проверка истории: marks_changed для обоих и transfer_departed all_departed от админа.
    history = await audit_rows(s, uuid.UUID(event_id))
    marks = [row for row in history if row.action == AuditAction.MARKS_CHANGED]
    assert len(marks) == 2
    assert {row.actor_kind for row in marks} == {"admin"}
    (transfer_departed,) = [row for row in history if row.action == AuditAction.TRANSFER_DEPARTED]
    assert (transfer_departed.reason, transfer_departed.actor_kind) == (
        AuditReason.ALL_DEPARTED,
        "admin",
    )
    await assert_invariants(s, uuid.UUID(event_id))


async def test_admin_marks_departed_transfer_repeat_is_idempotent(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Повторная отметка отъезда трансфера ничего не меняет и не пишет историю."""
    c, s = api_client, db_session

    # Подготовка: группа с парой, трансфер уже отмечен уехавшим.
    event_id, _ = await create_event_with_members(c, s, "MVP", (ALICE, BORIS))
    trip_a = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip_b = await add_trip(c, event_id, "SVO", "2026-11-12T10:10:00", "SU 101")
    await apply(c, s, event_id, ALICE, trip_a, wait=15)
    pair = await apply(c, s, event_id, BORIS, trip_b, wait=0)
    pair_id = str(pair.json()["transfer_id"])
    await call(
        c,
        "POST",
        "/events/{event_id}/admin/transfers/{transfer_id}/departed",
        ADMIN,
        expect=200,
        event_id=event_id,
        transfer_id=pair_id,
    )
    before = {who: (await application_row(s, event_id, who)).departed_at for who in (ALICE, BORIS)}
    before_history = await audit_rows(s, uuid.UUID(event_id))
    before_history_snapshot = [
        (row.id, row.action, row.reason, row.actor_kind, row.details) for row in before_history
    ]

    # Действие: админ повторно отмечает отъезд того же трансфера.
    repeat = await call(
        c,
        "POST",
        "/events/{event_id}/admin/transfers/{transfer_id}/departed",
        ADMIN,
        expect=200,
        event_id=event_id,
        transfer_id=pair_id,
    )

    # Проверка: статус departed, времена отъезда и история не изменились.
    assert repeat.json()["status"] == "departed"
    after = {who: (await application_row(s, event_id, who)).departed_at for who in (ALICE, BORIS)}
    assert after == before
    after_history = await audit_rows(s, uuid.UUID(event_id))
    assert [
        (row.id, row.action, row.reason, row.actor_kind, row.details) for row in after_history
    ] == before_history_snapshot


async def test_admin_board_counts_after_transfer_departed(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """После отъезда пары табло считает departed=2 и оставшихся людей в поиске."""
    c, s = api_client, db_session

    # Подготовка: группа А, Б, В, Г; пара А+Б отмечена уехавшей, Вера со спутником и Глеб ждут.
    event_id, _ = await create_event_with_members(c, s, "MVP", (ALICE, BORIS, VERA, GLEB))
    trip1 = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    trip2 = await add_trip(c, event_id, "SVO", "2026-11-12T13:00:00", "SU 300")
    await apply(c, s, event_id, ALICE, trip1, wait=15)
    pair = await apply(c, s, event_id, BORIS, trip1, wait=15)
    pair_id = str(pair.json()["transfer_id"])
    await call(
        c,
        "POST",
        "/events/{event_id}/admin/transfers/{transfer_id}/departed",
        ADMIN,
        expect=200,
        event_id=event_id,
        transfer_id=pair_id,
    )
    await apply(c, s, event_id, VERA, trip2, wait=15, companion=True, baggage=2)
    await apply(c, s, event_id, GLEB, trip2, wait=15, baggage=1)

    # Действие: админ запрашивает табло группы.
    data = await board(c, event_id)

    # Проверка счётчиков: 5 человек, 3 в поиске, 2 assigned и 2 departed.
    assert data["counters"] == {
        "expected": 5,
        "searching": 3,
        "assigned": 2,
        "solo": 0,
        "at_meeting_point": 0,
        "departed": 2,
    }

    # Проверка людей по рейсам: пара на первом, Вера со спутником и Глеб на втором.
    by_trip = {row["trip"]["id"]: row for row in data["trips"]}
    assert set(by_trip) == {trip1, trip2}
    assert by_trip[trip1]["people"] == 2
    assert by_trip[trip2]["people"] == 3


async def test_admin_creates_manual_transfer_from_solo_applications(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Админ собирает ручной трансфер из двух solo-заявок."""
    c, s = api_client, db_session

    # Подготовка: группа Глеб и Дима; оба соло на совместимом рейсе.
    event_id, _ = await create_event_with_members(c, s, "MVP", (GLEB, DIMA))
    trip_id = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    gleb = await apply(c, s, event_id, GLEB, trip_id, wait=15)
    await act(c, s, event_id, GLEB, "go-solo")
    dima = await apply(c, s, event_id, DIMA, trip_id, wait=15)
    await act(c, s, event_id, DIMA, "go-solo")
    gleb_id = str(gleb.json()["id"])
    dima_id = str(dima.json()["id"])

    # Действие: админ создаёт ручной трансфер из двух solo-заявок.
    created = await call(
        c,
        "POST",
        "/events/{event_id}/admin/transfers",
        ADMIN,
        expect=201,
        json={"application_ids": [gleb_id, dima_id]},
        event_id=event_id,
    )
    manual = created.json()
    manual_id = str(manual["id"])

    # Проверка ответа: активный ручной трансфер из двух участников.
    assert manual["status"] == "active"
    assert member_names(manual) == ["Глеб", "Дима"]
    assert manual["passengers_total"] == 2

    # Проверка БД: трансфер origin=admin, обе заявки assigned в него.
    transfer = await transfer_row(s, manual_id)
    assert transfer is not None
    assert (transfer.origin, transfer.status) == ("admin", "active")
    for who in (GLEB, DIMA):
        row = await application_row(s, event_id, who)
        assert (row.status, row.transfer_id) == ("assigned", uuid.UUID(manual_id))

    # Проверка истории и уведомления: transfer_created admin_edit от админа.
    history = await audit_rows(s, uuid.UUID(event_id))
    created_row = history[-1]
    assert (
        created_row.action,
        created_row.reason,
        created_row.actor_kind,
    ) == ("transfer_created", "admin_edit", "admin")
    assert created_row.transfer_id == uuid.UUID(manual_id)
    pending = await notifications_of(s, event_id)
    assert [row.kind for row in pending] == [NotifyKind.TRANSFERS_CHANGED]
    await assert_invariants(s, uuid.UUID(event_id))


async def test_admin_dissolves_manual_transfer(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """Расформирование ручного трансфера пустым составом возвращает заявки в поиск."""
    c, s = api_client, db_session

    # Подготовка: группа Глеб и Дима; создан ручной трансфер из двух solo-заявок.
    event_id, _ = await create_event_with_members(c, s, "MVP", (GLEB, DIMA))
    trip_id = await add_trip(c, event_id, "SVO", "2026-11-12T10:00:00", "SU 100")
    gleb = await apply(c, s, event_id, GLEB, trip_id, wait=15)
    await act(c, s, event_id, GLEB, "go-solo")
    dima = await apply(c, s, event_id, DIMA, trip_id, wait=15)
    await act(c, s, event_id, DIMA, "go-solo")
    created = await call(
        c,
        "POST",
        "/events/{event_id}/admin/transfers",
        ADMIN,
        expect=201,
        json={"application_ids": [gleb.json()["id"], dima.json()["id"]]},
        event_id=event_id,
    )
    manual_id = str(created.json()["id"])

    # Действие: админ задаёт пустой состав трансфера.
    dissolved = await call(
        c,
        "PUT",
        "/events/{event_id}/admin/transfers/{transfer_id}/members",
        ADMIN,
        expect=200,
        json={"application_ids": []},
        event_id=event_id,
        transfer_id=manual_id,
    )

    # Проверка ответа: участников нет.
    assert dissolved.json()["members"] == []

    # Проверка БД и API: трансфер удалён, заявки снова ищут попутчиков.
    assert await transfer_row(s, manual_id) is None
    assert await admin_transfers(c, event_id) == []
    for who in (GLEB, DIMA):
        app = await my_application(c, event_id, who)
        assert (app["status"], app["transfer_id"]) == ("searching", None)
        row = await application_row(s, event_id, who)
        assert (row.status, row.transfer_id) == ("searching", None)

    # Проверка истории: два transfer_left и transfer_dissolved от админа с причиной admin_edit.
    history = await audit_rows(s, uuid.UUID(event_id))
    tail = [(row.action, row.reason, row.actor_kind) for row in history[-3:]]
    assert tail == [
        ("transfer_left", "admin_edit", "admin"),
        ("transfer_left", "admin_edit", "admin"),
        ("transfer_dissolved", "admin_edit", "admin"),
    ]
    await assert_invariants(s, uuid.UUID(event_id))


async def test_my_trip_builds_yandex_go_taxi_link(
    api_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ссылка такси в my-trip собирается из координат группы и tracking id."""
    c, s = api_client, db_session

    # Подготовка: группа с координатами и участница; задан YANDEX_GO_TRACKING_ID.
    monkeypatch.setenv("YANDEX_GO_TRACKING_ID", TRACKING_ID)
    get_settings.cache_clear()
    event_id, _ = await create_event_with_members(c, s, "MVP", (ALICE,))

    # Действие: Алиса запрашивает экран поездки.
    trip = await my_trip(c, event_id, ALICE)

    # Проверка: адрес группы и ссылка Яндекс Go с конечной точкой и tracking id.
    assert trip["event"]["destination"] == DESTINATION
    taxi_url = trip["taxi"]["yandex_go_url"]
    assert taxi_url is not None
    assert "start-" not in taxi_url
    assert "end-lat=55.82&end-lon=37.64" in taxi_url
    assert f"appmetrica_tracking_id={TRACKING_ID}" in taxi_url
