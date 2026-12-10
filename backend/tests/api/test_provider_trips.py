"""Поиск и сохранение рейсов поставщика: `GET .../trips/search` и `POST .../trips/provider`.

Каждый ответ проверяется по контракту; поиск подменяет поставщика фейком через
`services.trips_provider.get_provider`, чтобы тесты не ходили в сеть. Сохранение
поставщика не спрашивает: номер и времена берутся из preview.
"""

import uuid
from datetime import UTC, date, datetime
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Event,
    JobKind,
    Location,
    LocationKind,
    TransportMode,
    Trip,
    TripSource,
    TripStatus,
    User,
)
from app.providers import ProviderUnavailableError, TripInfo, TripQuery
from app.schemas.trip import normalize_trip_number
from app.services import trips_provider
from tests.api.conftest import OTHER_TELEGRAM_ID, auth_headers
from tests.factories import get_location, make_event, make_membership
from tests.helpers.contract import assert_contract
from tests.helpers.jobs import jobs_of

ON_DATE = "2026-11-12"
ON_DATE_VALUE = date(2026, 11, 12)
DEPARTURE_AT = datetime(2026, 11, 12, 7, 0, tzinfo=UTC)
ARRIVAL_AT = datetime(2026, 11, 12, 9, 0, tzinfo=UTC)
# те же моменты в поясах точек: SVX — UTC+5, SVO — UTC+3
DEPARTURE_LOCAL = "2026-11-12T12:00:00+05:00"
ARRIVAL_LOCAL = "2026-11-12T12:00:00+03:00"
# Москва и Петербург — один пояс UTC+3
TRAIN_DEPARTURE_LOCAL = "2026-11-12T08:00:00+03:00"
TRAIN_ARRIVAL_LOCAL = "2026-11-12T12:00:00+03:00"


class FakeProvider:
    """Фейковый поставщик: отдаёт заготовленные рейсы или имитирует недоступность."""

    def __init__(self, trips: list[TripInfo] | None = None, error: Exception | None = None) -> None:
        self.trips = trips if trips is not None else []
        self.error = error
        self.search_calls: list[TripQuery] = []

    async def search(self, query: TripQuery) -> list[TripInfo]:
        self.search_calls.append(query)
        if self.error is not None:
            raise self.error
        found = [trip for trip in self.trips if trip.mode is query.mode]
        if query.number is not None:
            wanted = normalize_trip_number(query.number, query.mode)
            found = [trip for trip in found if trip.number == wanted]
        return found

    async def refresh(self, ref: Any) -> TripInfo | None:
        raise AssertionError("сохранение поиском не обновляет рейсы опросом")


def install_provider(monkeypatch: pytest.MonkeyPatch, provider: FakeProvider | None) -> None:
    monkeypatch.setattr(trips_provider, "get_provider", lambda: provider)


def trip_info(
    *,
    provider_ref: str = "ref-1",
    mode: TransportMode = TransportMode.FLIGHT,
    number: str = "SU1234",
    departure_code: str = "SVX",
    arrival_code: str = "SVO",
    departure_at: datetime = DEPARTURE_AT,
    arrival_at: datetime = ARRIVAL_AT,
    estimated_at: datetime | None = None,
    status: TripStatus = TripStatus.SCHEDULED,
) -> TripInfo:
    return TripInfo(
        provider_ref=provider_ref,
        mode=mode,
        number=number,
        departure_code=departure_code,
        arrival_code=arrival_code,
        scheduled_departure=departure_at,
        scheduled_arrival=arrival_at,
        estimated_arrival=estimated_at,
        status=status,
    )


def train_info(
    *,
    provider_ref: str = "train-ref",
    departure_at: datetime = datetime(2026, 11, 12, 5, 0, tzinfo=UTC),
    arrival_at: datetime = datetime(2026, 11, 12, 9, 0, tzinfo=UTC),
) -> TripInfo:
    return trip_info(
        provider_ref=provider_ref,
        mode=TransportMode.TRAIN,
        number="038А",
        departure_code="s2006004",
        arrival_code="s9602494",
        departure_at=departure_at,
        arrival_at=arrival_at,
    )


async def search(
    client: AsyncClient,
    *,
    event_id: uuid.UUID,
    departure_id: uuid.UUID,
    arrival_id: uuid.UUID,
    mode: str = "flight",
    on_date: str = ON_DATE,
    number: str | None = None,
    telegram_id: int = 42,
) -> Response:
    params: dict[str, str] = {
        "mode": mode,
        "departure_location_id": str(departure_id),
        "arrival_location_id": str(arrival_id),
        "date": on_date,
    }
    if number is not None:
        params["number"] = number
    response = await client.get(
        f"/events/{event_id}/trips/search", params=params, headers=auth_headers(telegram_id)
    )
    assert_contract(response, "GET", "/events/{event_id}/trips/search")
    return response


async def save(
    client: AsyncClient,
    *,
    event_id: uuid.UUID,
    departure_id: uuid.UUID,
    arrival_id: uuid.UUID,
    mode: str = "flight",
    provider_ref: str = "ref-1",
    number: str = "SU1234",
    scheduled_departure: str = DEPARTURE_LOCAL,
    scheduled_arrival: str = ARRIVAL_LOCAL,
    telegram_id: int = 42,
) -> Response:
    response = await client.post(
        f"/events/{event_id}/trips/provider",
        json={
            "mode": mode,
            "provider_ref": provider_ref,
            "number": number,
            "departure_location_id": str(departure_id),
            "arrival_location_id": str(arrival_id),
            "scheduled_departure": scheduled_departure,
            "scheduled_arrival": scheduled_arrival,
        },
        headers=auth_headers(telegram_id),
    )
    assert_contract(response, "POST", "/events/{event_id}/trips/provider")
    return response


@pytest.fixture
async def event(db_session: AsyncSession, user: User) -> Event:
    return await make_event(db_session, admin_id=user.id)


@pytest.fixture
async def flight_locations(db_session: AsyncSession) -> tuple[Location, Location]:
    return (
        await get_location(db_session, "SVX"),
        await get_location(db_session, "SVO"),
    )


@pytest.fixture
async def train_locations(db_session: AsyncSession) -> tuple[Location, Location]:
    return (
        await get_location(db_session, "MOW-LEN", LocationKind.STATION),
        await get_location(db_session, "SPB-MOS", LocationKind.STATION),
    )


async def trip_count(db_session: AsyncSession) -> int:
    count = await db_session.scalar(select(func.count()).select_from(Trip))
    return count if count is not None else 0


# ---------------------------------------------------------------- поиск (preview)


async def test_search_returns_sorted_preview_and_saves_nothing(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    provider = FakeProvider(
        [
            trip_info(
                provider_ref="ref-late",
                departure_at=datetime(2026, 11, 12, 10, 0, tzinfo=UTC),
                arrival_at=datetime(2026, 11, 12, 12, 0, tzinfo=UTC),
                estimated_at=datetime(2026, 11, 12, 12, 15, tzinfo=UTC),
            ),
            trip_info(provider_ref="ref-early"),
        ]
    )
    install_provider(monkeypatch, provider)

    response = await search(
        api_client, event_id=event.id, departure_id=departure.id, arrival_id=arrival.id
    )

    assert response.status_code == 200
    body = response.json()
    assert [trip["provider_ref"] for trip in body] == ["ref-early", "ref-late"]
    first, second = body
    assert first["mode"] == "flight"
    assert first["number"] == "SU1234"
    assert first["departure_location"]["code"] == "SVX"
    assert first["arrival_location"]["code"] == "SVO"
    assert first["scheduled_departure"] == "2026-11-12T12:00:00+05:00"
    assert first["scheduled_arrival"] == "2026-11-12T12:00:00+03:00"
    assert first["estimated_arrival"] is None
    assert first["effective_arrival"] == first["scheduled_arrival"]
    assert first["status"] == "scheduled"
    assert first["source"] == "provider"
    assert second["effective_arrival"] == "2026-11-12T15:15:00+03:00"
    # preview не сохраняет рейсы в группу
    assert await trip_count(db_session) == 0
    assert provider.search_calls == [
        TripQuery(
            mode=TransportMode.FLIGHT,
            departure_code="SVX",
            arrival_code="SVO",
            on_date=ON_DATE_VALUE,
        )
    ]


async def test_search_train_uses_station_provider_codes(
    api_client: AsyncClient,
    event: Event,
    train_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = train_locations
    provider = FakeProvider([train_info()])
    install_provider(monkeypatch, provider)

    response = await search(
        api_client,
        event_id=event.id,
        departure_id=departure.id,
        arrival_id=arrival.id,
        mode="train",
    )

    assert response.status_code == 200
    (body_trip,) = response.json()
    assert body_trip["mode"] == "train"
    assert body_trip["number"] == "038А"
    assert body_trip["departure_location"]["code"] == "MOW-LEN"
    assert body_trip["arrival_location"]["code"] == "SPB-MOS"
    assert body_trip["scheduled_departure"] == "2026-11-12T08:00:00+03:00"
    assert body_trip["scheduled_arrival"] == "2026-11-12T12:00:00+03:00"
    assert provider.search_calls == [
        TripQuery(
            mode=TransportMode.TRAIN,
            departure_code="s2006004",
            arrival_code="s9602494",
            on_date=ON_DATE_VALUE,
        )
    ]


async def test_search_with_number_filters_and_normalizes(
    api_client: AsyncClient,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    provider = FakeProvider(
        [trip_info(number="SU1234"), trip_info(provider_ref="ref-2", number="SU5678")]
    )
    install_provider(monkeypatch, provider)

    response = await search(
        api_client,
        event_id=event.id,
        departure_id=departure.id,
        arrival_id=arrival.id,
        number=" su 1234 ",
    )

    assert response.status_code == 200
    assert [trip["number"] for trip in response.json()] == ["SU1234"]
    assert provider.search_calls[0].number == "SU1234"


async def test_search_without_number_returns_all(
    api_client: AsyncClient,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    install_provider(
        monkeypatch,
        FakeProvider(
            [trip_info(number="SU1234"), trip_info(provider_ref="ref-2", number="SU5678")]
        ),
    )

    response = await search(
        api_client, event_id=event.id, departure_id=departure.id, arrival_id=arrival.id
    )

    assert response.status_code == 200
    assert [trip["number"] for trip in response.json()] == ["SU1234", "SU5678"]


@pytest.mark.parametrize(
    ("mode", "number"),
    [
        pytest.param("flight", "SU-1234", id="flight-bad-format"),
        pytest.param("train", "SU1234", id="train-flight-number"),
        pytest.param("train", "12", id="train-too-short"),
    ],
)
async def test_search_invalid_number_is_422(
    api_client: AsyncClient,
    event: Event,
    flight_locations: tuple[Location, Location],
    train_locations: tuple[Location, Location],
    mode: str,
    number: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations if mode == "flight" else train_locations
    provider = FakeProvider([trip_info(), train_info()])
    install_provider(monkeypatch, provider)

    response = await search(
        api_client,
        event_id=event.id,
        departure_id=departure.id,
        arrival_id=arrival.id,
        mode=mode,
        number=number,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "number" in response.json()["error"]["details"]["fields"]
    assert provider.search_calls == []


async def test_search_with_wrong_location_kind_is_422(
    api_client: AsyncClient,
    event: Event,
    flight_locations: tuple[Location, Location],
    train_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    station, other_station = train_locations
    airport, other_airport = flight_locations
    install_provider(monkeypatch, FakeProvider([trip_info()]))

    as_train = await search(
        api_client,
        event_id=event.id,
        departure_id=airport.id,
        arrival_id=other_airport.id,
        mode="train",
    )
    assert as_train.status_code == 422
    assert as_train.json()["error"]["details"]["fields"] == {
        "departure_location_id": "Вокзал не найден",
        "arrival_location_id": "Вокзал не найден",
    }

    as_flight = await search(
        api_client,
        event_id=event.id,
        departure_id=station.id,
        arrival_id=other_station.id,
        mode="flight",
    )
    assert as_flight.status_code == 422
    assert as_flight.json()["error"]["details"]["fields"] == {
        "departure_location_id": "Аэропорт не найден",
        "arrival_location_id": "Аэропорт не найден",
    }


async def test_search_station_without_provider_code_is_422(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    train_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, _ = train_locations
    station = Location(
        kind=LocationKind.STATION,
        code="NOC-1",
        name="Вокзал без кода",
        city="Москва",
        country="RU",
        timezone="Europe/Moscow",
    )
    db_session.add(station)
    await db_session.flush()
    provider = FakeProvider([train_info()])
    install_provider(monkeypatch, provider)

    response = await search(
        api_client,
        event_id=event.id,
        departure_id=departure.id,
        arrival_id=station.id,
        mode="train",
    )

    assert response.status_code == 422
    assert response.json()["error"]["details"]["fields"] == {
        "arrival_location_id": "Вокзал не поддерживается поиском"
    }
    assert provider.search_calls == []


async def test_search_stranger_and_missing_event_are_404(
    api_client: AsyncClient,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    install_provider(monkeypatch, FakeProvider([trip_info()]))

    stranger = await search(
        api_client,
        event_id=event.id,
        departure_id=departure.id,
        arrival_id=arrival.id,
        telegram_id=OTHER_TELEGRAM_ID,
    )
    assert stranger.status_code == 404
    assert stranger.json()["error"]["code"] == "NOT_FOUND"

    missing = await search(
        api_client,
        event_id=uuid.uuid4(),
        departure_id=departure.id,
        arrival_id=arrival.id,
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "NOT_FOUND"


async def test_search_member_can(
    api_client: AsyncClient,
    db_session: AsyncSession,
    other_user: User,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    await make_membership(db_session, event_id=event.id, user_id=other_user.id)
    install_provider(monkeypatch, FakeProvider([trip_info()]))

    response = await search(
        api_client,
        event_id=event.id,
        departure_id=departure.id,
        arrival_id=arrival.id,
        telegram_id=OTHER_TELEGRAM_ID,
    )

    assert response.status_code == 200
    assert [trip["number"] for trip in response.json()] == ["SU1234"]


async def test_search_without_key_is_503(
    api_client: AsyncClient,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    install_provider(monkeypatch, None)

    response = await search(
        api_client, event_id=event.id, departure_id=departure.id, arrival_id=arrival.id
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "TRIP_PROVIDER_UNAVAILABLE"


async def test_search_provider_error_is_503(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    install_provider(monkeypatch, FakeProvider(error=ProviderUnavailableError("TimeoutError")))

    response = await search(
        api_client, event_id=event.id, departure_id=departure.id, arrival_id=arrival.id
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "TRIP_PROVIDER_UNAVAILABLE"
    assert await trip_count(db_session) == 0


async def test_search_requires_auth(
    api_client: AsyncClient, flight_locations: tuple[Location, Location]
) -> None:
    departure, arrival = flight_locations
    response = await api_client.get(
        f"/events/{uuid.uuid4()}/trips/search",
        params={
            "mode": "flight",
            "departure_location_id": str(departure.id),
            "arrival_location_id": str(arrival.id),
            "date": ON_DATE,
        },
    )

    assert response.status_code == 401
    assert_contract(response, "GET", "/events/{event_id}/trips/search")


# ---------------------------------------------------------------- сохранение


async def test_save_creates_provider_trip(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    provider = FakeProvider([trip_info()])
    install_provider(monkeypatch, provider)

    response = await save(
        api_client, event_id=event.id, departure_id=departure.id, arrival_id=arrival.id
    )

    assert response.status_code == 201
    body = response.json()
    assert body["mode"] == "flight"
    assert body["number"] == "SU1234"
    assert body["source"] == "provider"
    assert body["status"] == "scheduled"
    assert body["departure_location"]["code"] == "SVX"
    assert body["arrival_location"]["code"] == "SVO"
    # времена — ровно из preview, в поясах своих точек
    assert body["scheduled_departure"] == DEPARTURE_LOCAL
    assert body["scheduled_arrival"] == ARRIVAL_LOCAL
    assert body["estimated_arrival"] is None
    assert body["effective_arrival"] == body["scheduled_arrival"]
    stored = (
        await db_session.execute(select(Trip).where(Trip.id == uuid.UUID(body["id"])))
    ).scalar_one()
    assert (stored.source, stored.provider_ref) == (TripSource.PROVIDER, "ref-1")
    # в БД — те же моменты в UTC
    assert stored.scheduled_departure == DEPARTURE_AT
    assert stored.scheduled_arrival == ARRIVAL_AT
    # сохранение не ходит к поставщику
    assert provider.search_calls == []


async def test_save_without_key_uses_preview_data(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    install_provider(monkeypatch, None)

    response = await save(
        api_client, event_id=event.id, departure_id=departure.id, arrival_id=arrival.id
    )

    assert response.status_code == 201
    body = response.json()
    assert body["scheduled_departure"] == DEPARTURE_LOCAL
    assert body["scheduled_arrival"] == ARRIVAL_LOCAL
    assert body["source"] == "provider"
    assert await trip_count(db_session) == 1


async def test_save_naive_times_are_location_local(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    install_provider(monkeypatch, None)

    response = await save(
        api_client,
        event_id=event.id,
        departure_id=departure.id,
        arrival_id=arrival.id,
        scheduled_departure="2026-11-12T12:00:00",
        scheduled_arrival="2026-11-12T12:00:00",
    )

    assert response.status_code == 201
    body = response.json()
    # без смещения — местное время своей точки: 12:00 в SVX (+5) и в SVO (+3)
    assert body["scheduled_departure"] == DEPARTURE_LOCAL
    assert body["scheduled_arrival"] == ARRIVAL_LOCAL
    stored = (
        await db_session.execute(select(Trip).where(Trip.id == uuid.UUID(body["id"])))
    ).scalar_one()
    assert stored.scheduled_departure == DEPARTURE_AT
    assert stored.scheduled_arrival == ARRIVAL_AT


async def test_save_train_trip(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    train_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = train_locations
    install_provider(monkeypatch, None)

    response = await save(
        api_client,
        event_id=event.id,
        departure_id=departure.id,
        arrival_id=arrival.id,
        mode="train",
        provider_ref="train-ref",
        number="038a",
        scheduled_departure=TRAIN_DEPARTURE_LOCAL,
        scheduled_arrival=TRAIN_ARRIVAL_LOCAL,
    )

    assert response.status_code == 201
    body = response.json()
    assert (body["mode"], body["number"]) == ("train", "038А")
    assert body["departure_location"]["code"] == "MOW-LEN"
    assert body["arrival_location"]["code"] == "SPB-MOS"
    assert body["scheduled_departure"] == TRAIN_DEPARTURE_LOCAL
    assert body["scheduled_arrival"] == TRAIN_ARRIVAL_LOCAL
    stored = (await db_session.scalars(select(Trip))).all()
    assert [trip.number for trip in stored] == ["038А"]


async def test_repeated_save_is_idempotent(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    install_provider(monkeypatch, None)

    first = await save(
        api_client, event_id=event.id, departure_id=departure.id, arrival_id=arrival.id
    )
    second = await save(
        api_client, event_id=event.id, departure_id=departure.id, arrival_id=arrival.id
    )

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert await trip_count(db_session) == 1


async def test_shifted_effective_arrival_enqueues_reconcile(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    install_provider(monkeypatch, None)
    first = await save(
        api_client, event_id=event.id, departure_id=departure.id, arrival_id=arrival.id
    )
    assert first.status_code == 201

    # тот же рейс (номер и вылет те же), но в preview прилёт сдвинулся позже
    second = await save(
        api_client,
        event_id=event.id,
        departure_id=departure.id,
        arrival_id=arrival.id,
        scheduled_arrival="2026-11-12T15:00:00+03:00",
    )

    assert second.status_code == 201
    body = second.json()
    assert body["id"] == first.json()["id"]
    assert body["scheduled_arrival"] == "2026-11-12T15:00:00+03:00"
    assert body["estimated_arrival"] is None
    assert body["effective_arrival"] == body["scheduled_arrival"]
    (job,) = await jobs_of(db_session, event.id)
    assert job.kind is JobKind.RECONCILE_TRIP
    assert str(job.trip_id) == body["id"]


@pytest.mark.parametrize(
    ("mode", "number", "scheduled_departure", "scheduled_arrival", "message"),
    [
        pytest.param(
            "flight",
            "SU1234",
            DEPARTURE_LOCAL,
            "2026-11-12T10:00:00+03:00",
            "Прилёт должен быть позже вылета",
            id="flight",
        ),
        pytest.param(
            "train",
            "038А",
            TRAIN_DEPARTURE_LOCAL,
            TRAIN_DEPARTURE_LOCAL,
            "Прибытие должно быть позже отправления",
            id="train",
        ),
    ],
)
async def test_save_arrival_not_after_departure_is_422(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    flight_locations: tuple[Location, Location],
    train_locations: tuple[Location, Location],
    mode: str,
    number: str,
    scheduled_departure: str,
    scheduled_arrival: str,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations if mode == "flight" else train_locations
    install_provider(monkeypatch, None)

    response = await save(
        api_client,
        event_id=event.id,
        departure_id=departure.id,
        arrival_id=arrival.id,
        mode=mode,
        number=number,
        scheduled_departure=scheduled_departure,
        scheduled_arrival=scheduled_arrival,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert response.json()["error"]["details"]["fields"] == {"scheduled_arrival": message}
    assert await trip_count(db_session) == 0


@pytest.mark.parametrize("number", ["SU-1234", "123456789"])
async def test_save_invalid_number_is_422(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    flight_locations: tuple[Location, Location],
    number: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    provider = FakeProvider([trip_info()])
    install_provider(monkeypatch, provider)

    response = await save(
        api_client,
        event_id=event.id,
        departure_id=departure.id,
        arrival_id=arrival.id,
        number=number,
    )

    assert response.status_code == 422
    assert "number" in response.json()["error"]["details"]["fields"]
    assert await trip_count(db_session) == 0
    assert provider.search_calls == []


async def test_save_member_can(
    api_client: AsyncClient,
    db_session: AsyncSession,
    other_user: User,
    event: Event,
    flight_locations: tuple[Location, Location],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    departure, arrival = flight_locations
    await make_membership(db_session, event_id=event.id, user_id=other_user.id)
    install_provider(monkeypatch, None)

    response = await save(
        api_client,
        event_id=event.id,
        departure_id=departure.id,
        arrival_id=arrival.id,
        telegram_id=OTHER_TELEGRAM_ID,
    )

    assert response.status_code == 201
    assert response.json()["number"] == "SU1234"


async def test_save_requires_auth(
    api_client: AsyncClient, flight_locations: tuple[Location, Location]
) -> None:
    departure, arrival = flight_locations
    response = await api_client.post(
        f"/events/{uuid.uuid4()}/trips/provider",
        json={
            "mode": "flight",
            "provider_ref": "ref-1",
            "number": "SU1234",
            "departure_location_id": str(departure.id),
            "arrival_location_id": str(arrival.id),
            "scheduled_departure": DEPARTURE_LOCAL,
            "scheduled_arrival": ARRIVAL_LOCAL,
        },
    )

    assert response.status_code == 401
    assert_contract(response, "POST", "/events/{event_id}/trips/provider")
