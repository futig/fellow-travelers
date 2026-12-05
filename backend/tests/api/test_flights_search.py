"""GET /flights/search: сохранение найденного в группу, повторные поиски и права (CAP-05).

Каждый ответ проверяется по контракту; поставщик подменяется на фейковый через
`services.flights.get_provider`, чтобы тесты не ходили в сеть.
"""

import uuid
from datetime import UTC, date, datetime
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.flights import FlightInfo, ProviderUnavailableError
from app.models import Event, JobKind, JobStatus, Trip, TripSource, TripStatus, User
from app.services import flights as flights_service
from tests.api.conftest import OTHER_TELEGRAM_ID, auth_headers
from tests.factories import make_event, make_membership, make_trip
from tests.helpers.contract import assert_contract
from tests.helpers.jobs import jobs_of

ON_DATE = "2026-11-12"
ON_DATE_VALUE = date(2026, 11, 12)
DEPARTURE_AT = datetime(2026, 11, 12, 8, 0, tzinfo=UTC)
ARRIVAL_AT = datetime(2026, 11, 12, 9, 30, tzinfo=UTC)


class FakeProvider:
    """Фейковый поставщик: отдаёт заготовленные рейсы или имитирует недоступность."""

    def __init__(
        self, flights: list[FlightInfo] | None = None, error: Exception | None = None
    ) -> None:
        self.flights = flights if flights is not None else []
        self.error = error
        self.search_calls: list[tuple[str, date]] = []

    async def search(self, number: str, on_date: date) -> list[FlightInfo]:
        self.search_calls.append((number, on_date))
        if self.error is not None:
            raise self.error
        return self.flights

    async def fetch(self, provider_ref: str) -> FlightInfo | None:
        return None


def install_provider(monkeypatch: pytest.MonkeyPatch, provider: FakeProvider) -> None:
    monkeypatch.setattr(flights_service, "get_provider", lambda: provider)


def flight_info(
    *,
    provider_ref: str = "ref-1",
    departure: str = "LED",
    arrival: str = "SVO",
    departure_at: datetime = DEPARTURE_AT,
    arrival_at: datetime = ARRIVAL_AT,
    estimated_at: datetime | None = None,
    status: TripStatus = TripStatus.SCHEDULED,
) -> FlightInfo:
    return FlightInfo(
        provider_ref=provider_ref,
        departure_code=departure,
        arrival_code=arrival,
        scheduled_departure=departure_at,
        scheduled_arrival=arrival_at,
        estimated_arrival=estimated_at,
        status=status,
    )


async def search(
    client: AsyncClient,
    event_id: Any,
    *,
    number: str = "SU1234",
    on_date: str = ON_DATE,
    telegram_id: int = 42,
) -> Response:
    response = await client.get(
        "/flights/search",
        params={"event_id": str(event_id), "number": number, "date": on_date},
        headers=auth_headers(telegram_id),
    )
    assert_contract(response, "GET", "/flights/search")
    return response


async def event_trips(
    client: AsyncClient, event_id: uuid.UUID, telegram_id: int = 42
) -> list[dict[str, Any]]:
    response = await client.get(f"/events/{event_id}/trips", headers=auth_headers(telegram_id))
    assert response.status_code == 200
    assert_contract(response, "GET", "/events/{event_id}/trips")
    result: list[dict[str, Any]] = response.json()
    return result


async def fresh_trip(session: AsyncSession, trip_id: uuid.UUID) -> Trip:
    stmt = select(Trip).where(Trip.id == trip_id).execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one()


@pytest.fixture
async def event(db_session: AsyncSession, user: User) -> Event:
    return await make_event(db_session, admin_id=user.id)


# ---------------------------------------------------------------- сохранение и ответ


async def test_search_saves_two_flights_sorted(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = FakeProvider(
        [
            flight_info(
                provider_ref="ref-dme",
                arrival="DME",
                departure_at=datetime(2026, 11, 12, 14, 0, tzinfo=UTC),
                arrival_at=datetime(2026, 11, 12, 16, 0, tzinfo=UTC),
            ),
            flight_info(provider_ref="ref-svo"),
        ]
    )
    install_provider(monkeypatch, provider)

    response = await search(api_client, event.id)

    assert response.status_code == 200
    body = response.json()
    assert [trip["number"] for trip in body] == ["SU1234", "SU1234"]
    assert [trip["arrival_location"]["code"] for trip in body] == ["SVO", "DME"]
    assert body[0]["departure_location"]["code"] == "LED"
    assert body[0]["source"] == "provider"
    assert body[0]["status"] == "scheduled"
    # номер нормализован до вызова поставщика
    assert provider.search_calls == [("SU1234", ON_DATE_VALUE)]

    trips_list = await event_trips(api_client, event.id)
    assert len(trips_list) == 2
    stored = (await db_session.scalars(select(Trip).where(Trip.event_id == event.id))).all()
    assert {trip.provider_ref for trip in stored} == {"ref-svo", "ref-dme"}
    assert {trip.source for trip in stored} == {TripSource.PROVIDER}


async def test_search_with_spaced_number_normalizes(
    api_client: AsyncClient, event: Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FakeProvider([flight_info()])
    install_provider(monkeypatch, provider)

    response = await search(api_client, event.id, number=" su 1234 ")

    assert response.status_code == 200
    assert response.json()[0]["number"] == "SU1234"
    assert provider.search_calls == [("SU1234", ON_DATE_VALUE)]


async def test_search_empty_result_is_200_empty_list(
    api_client: AsyncClient, event: Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_provider(monkeypatch, FakeProvider())

    response = await search(api_client, event.id)

    assert response.status_code == 200
    assert response.json() == []
    assert (await event_trips(api_client, event.id)) == []


async def test_search_skips_flight_with_unknown_airport(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_provider(
        monkeypatch,
        FakeProvider([flight_info(provider_ref="ref-xxx", arrival="XXX"), flight_info()]),
    )

    response = await search(api_client, event.id)

    assert response.status_code == 200
    assert [trip["arrival_location"]["code"] for trip in response.json()] == ["SVO"]
    stored = (await db_session.scalars(select(Trip).where(Trip.event_id == event.id))).all()
    assert [trip.provider_ref for trip in stored] == ["ref-1"]


# ---------------------------------------------------------------- повторы и ручной рейс


async def test_repeat_search_updates_without_duplicate(
    api_client: AsyncClient, event: Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_provider(monkeypatch, FakeProvider([flight_info()]))
    assert (await search(api_client, event.id)).status_code == 200

    install_provider(
        monkeypatch,
        FakeProvider(
            [
                flight_info(
                    arrival_at=datetime(2026, 11, 12, 10, 0, tzinfo=UTC),
                    estimated_at=datetime(2026, 11, 12, 10, 5, tzinfo=UTC),
                )
            ]
        ),
    )
    second = await search(api_client, event.id, number=" su 1234 ")

    assert second.status_code == 200
    (updated,) = second.json()
    assert updated["estimated_arrival"] == "2026-11-12T13:05:00+03:00"
    assert updated["effective_arrival"] == "2026-11-12T13:05:00+03:00"
    trips_list = await event_trips(api_client, event.id)
    assert [trip["number"] for trip in trips_list] == ["SU1234"]


async def test_search_updates_manual_trip(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trip = await make_trip(
        db_session,
        event_id=event.id,
        number="SU1234",
        scheduled_departure=DEPARTURE_AT,
        scheduled_arrival=ARRIVAL_AT,
    )
    install_provider(
        monkeypatch,
        FakeProvider(
            [
                flight_info(
                    arrival_at=datetime(2026, 11, 12, 9, 45, tzinfo=UTC),
                    estimated_at=datetime(2026, 11, 12, 9, 50, tzinfo=UTC),
                )
            ]
        ),
    )

    response = await search(api_client, event.id)

    assert response.status_code == 200
    (body_trip,) = response.json()
    assert body_trip["id"] == str(trip.id)
    assert body_trip["source"] == "provider"
    assert body_trip["estimated_arrival"] == "2026-11-12T12:50:00+03:00"
    stored = await fresh_trip(db_session, trip.id)
    assert (stored.source, stored.provider_ref) == (TripSource.PROVIDER, "ref-1")
    assert stored.estimated_arrival == datetime(2026, 11, 12, 9, 50, tzinfo=UTC)


async def test_changed_estimated_arrival_enqueues_one_reconcile(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_provider(monkeypatch, FakeProvider([flight_info()]))
    (created,) = (await search(api_client, event.id)).json()

    install_provider(
        monkeypatch,
        FakeProvider(
            [
                flight_info(
                    arrival_at=datetime(2026, 11, 12, 10, 0, tzinfo=UTC),
                    estimated_at=datetime(2026, 11, 12, 10, 5, tzinfo=UTC),
                )
            ]
        ),
    )
    assert (await search(api_client, event.id)).status_code == 200

    (job,) = await jobs_of(db_session, event.id)
    assert (job.kind, job.status) == (JobKind.RECONCILE_TRIP, JobStatus.PENDING)
    assert job.trip_id == uuid.UUID(created["id"])


# ---------------------------------------------------------------- недоступность


async def test_search_without_token_is_503(
    api_client: AsyncClient, event: Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FLIGHT_PROVIDER_TOKEN", raising=False)

    response = await search(api_client, event.id)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "FLIGHT_PROVIDER_UNAVAILABLE"


async def test_provider_error_is_503(
    api_client: AsyncClient,
    db_session: AsyncSession,
    event: Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_provider(monkeypatch, FakeProvider(error=ProviderUnavailableError("TimeoutError")))

    response = await search(api_client, event.id)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "FLIGHT_PROVIDER_UNAVAILABLE"
    # недоступность поставщика не оставляет в группе ни рейсов, ни заданий
    assert await jobs_of(db_session, event.id) == []
    assert (await event_trips(api_client, event.id)) == []


# ---------------------------------------------------------------- доступ и валидация


async def test_stranger_and_missing_event_are_404(
    api_client: AsyncClient,
    other_user: User,
    event: Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_provider(monkeypatch, FakeProvider([flight_info()]))

    stranger = await api_client.get(
        "/flights/search",
        params={"event_id": str(event.id), "number": "SU1234", "date": ON_DATE},
        headers=auth_headers(OTHER_TELEGRAM_ID),
    )
    # посторонний и несуществующая группа неотличимы: существование не раскрываем
    assert stranger.status_code == 404
    assert stranger.json()["error"]["code"] == "NOT_FOUND"
    assert_contract(stranger, "GET", "/flights/search")

    missing = await api_client.get(
        "/flights/search",
        params={"event_id": str(uuid.uuid4()), "number": "SU1234", "date": ON_DATE},
        headers=auth_headers(),
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "NOT_FOUND"
    assert_contract(missing, "GET", "/flights/search")


@pytest.mark.parametrize("number", ["123456789", "SU-1234", "SU", "SU  1234"])
async def test_invalid_number_is_422(api_client: AsyncClient, event: Event, number: str) -> None:
    response = await search(api_client, event.id, number=number)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert "number" in error["details"]["fields"]


async def test_member_can_search(
    api_client: AsyncClient,
    db_session: AsyncSession,
    other_user: User,
    event: Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await make_membership(db_session, event_id=event.id, user_id=other_user.id)
    install_provider(monkeypatch, FakeProvider([flight_info()]))

    response = await search(api_client, event.id, telegram_id=OTHER_TELEGRAM_ID)

    assert response.status_code == 200
    assert [trip["number"] for trip in response.json()] == ["SU1234"]


async def test_requires_auth(api_client: AsyncClient) -> None:
    response = await api_client.get(
        "/flights/search",
        params={"event_id": str(uuid.uuid4()), "number": "SU1234", "date": ON_DATE},
    )

    assert response.status_code == 401
    assert_contract(response, "GET", "/flights/search")


async def test_invalid_date_is_422(api_client: AsyncClient, event: Event) -> None:
    response = await search(api_client, event.id, on_date="not-a-date")

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert "date" in error["details"]["fields"]
