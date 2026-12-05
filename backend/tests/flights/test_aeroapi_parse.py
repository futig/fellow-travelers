"""Разбор ответа AeroAPI без БД и без сети: статусы, обязательные поля, окно даты вылета."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from app.flights import FlightInfo
from app.flights.aeroapi import filter_by_date, map_status, parse_flight
from app.models import TripStatus

ON_DATE = date(2026, 11, 12)


def payload(**overrides: Any) -> dict[str, Any]:
    """Каноничный полёт AeroAPI: LED -> SVO, вылет 2026-11-12 08:00 UTC."""
    base: dict[str, Any] = {
        "id": "flight-1",
        "status": "Scheduled",
        "origin": {"code_iata": "LED"},
        "destination": {"code_iata": "SVO"},
        "scheduled_off": "2026-11-12T08:00:00Z",
        "scheduled_in": "2026-11-12T09:30:00Z",
    }
    base.update(overrides)
    return base


def without(key: str) -> dict[str, Any]:
    """Каноничный полёт без одного поля: поставщик часто опускает фактические времена."""
    result = payload()
    del result[key]
    return result


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, TripStatus.SCHEDULED),
        ({"estimated_in": "2026-11-12T09:35:00Z"}, TripStatus.SCHEDULED),
        ({"arrival_delay": 900}, TripStatus.DELAYED),
        ({"status": "Delayed"}, TripStatus.DELAYED),
        ({"actual_off": "2026-11-12T08:04:00Z"}, TripStatus.DEPARTED),
        ({"status": "En Route"}, TripStatus.DEPARTED),
        ({"status": "airborne"}, TripStatus.DEPARTED),
        ({"status": "In Air"}, TripStatus.DEPARTED),
        ({"status": "departed"}, TripStatus.DEPARTED),
        ({"status": "in_air"}, TripStatus.DEPARTED),
        ({"actual_in": "2026-11-12T09:31:00Z"}, TripStatus.LANDED),
        ({"cancelled": True}, TripStatus.CANCELLED),
        # cancelled truthy в любой форме; факт сильнее задержки, отмена сильнее факта
        ({"cancelled": "true"}, TripStatus.CANCELLED),
        ({"actual_in": "2026-11-12T09:31:00Z", "arrival_delay": 900}, TripStatus.LANDED),
        ({"cancelled": True, "actual_in": "2026-11-12T09:31:00Z"}, TripStatus.CANCELLED),
        # статус в воздухе без actual_off — тоже DEPARTED
        ({"status": "En Route", "arrival_delay": 900}, TripStatus.DEPARTED),
    ],
)
def test_map_status(overrides: dict[str, Any], expected: TripStatus) -> None:
    assert map_status(payload(**overrides)) == expected


def test_parse_flight_on_schedule_with_estimated() -> None:
    flight = parse_flight(payload(estimated_in="2026-11-12T09:35:00Z"))

    assert flight == FlightInfo(
        provider_ref="flight-1",
        departure_code="LED",
        arrival_code="SVO",
        scheduled_departure=datetime(2026, 11, 12, 8, 0, tzinfo=UTC),
        scheduled_arrival=datetime(2026, 11, 12, 9, 30, tzinfo=UTC),
        estimated_arrival=datetime(2026, 11, 12, 9, 35, tzinfo=UTC),
        status=TripStatus.SCHEDULED,
    )


def test_parse_flight_falls_back_to_scheduled_out() -> None:
    body = without("scheduled_off")
    body["scheduled_out"] = "2026-11-12T07:55:00Z"

    flight = parse_flight(body)

    assert flight is not None
    assert flight.scheduled_departure == datetime(2026, 11, 12, 7, 55, tzinfo=UTC)


def test_parse_flight_landed_estimated_is_actual_in() -> None:
    flight = parse_flight(
        payload(
            actual_off="2026-11-12T08:03:00Z",
            actual_in="2026-11-12T09:40:00Z",
            estimated_in="2026-11-12T09:35:00Z",
        )
    )

    assert flight is not None
    assert flight.status == TripStatus.LANDED
    assert flight.estimated_arrival == datetime(2026, 11, 12, 9, 40, tzinfo=UTC)


@pytest.mark.parametrize(
    "broken",
    [
        without("origin"),
        payload(origin={}),
        payload(origin={"code": "LED"}),  # не code_iata
        payload(origin={"code_iata": ""}),
        without("destination"),
        without("scheduled_off"),  # и scheduled_out нет
        without("scheduled_in"),
        payload(scheduled_in=""),
        without("id"),
    ],
    ids=[
        "no-origin",
        "empty-origin",
        "no-code_iata",
        "empty-code",
        "no-destination",
        "no-departure-time",
        "no-arrival-time",
        "empty-arrival-time",
        "no-id",
    ],
)
def test_parse_flight_missing_required_field_returns_none(broken: dict[str, Any]) -> None:
    assert parse_flight(broken) is None


def test_parse_flight_naive_times_become_utc() -> None:
    flight = parse_flight(
        payload(scheduled_off="2026-11-12T11:00:00", scheduled_in="2026-11-12T12:30:00")
    )

    assert flight is not None
    assert flight.scheduled_departure == datetime(2026, 11, 12, 11, 0, tzinfo=UTC)
    assert flight.scheduled_arrival == datetime(2026, 11, 12, 12, 30, tzinfo=UTC)


def _flight(departure: datetime) -> FlightInfo:
    return FlightInfo(
        provider_ref=f"ref-{departure.isoformat()}",
        departure_code="LED",
        arrival_code="SVO",
        scheduled_departure=departure,
        scheduled_arrival=departure + timedelta(hours=2),
        estimated_arrival=None,
        status=TripStatus.SCHEDULED,
    )


def test_filter_by_date_keeps_plus_minus_one_day() -> None:
    flights = [
        _flight(datetime(2026, 11, 10, 12, 0, tzinfo=UTC)),  # за двое суток — мимо
        _flight(datetime(2026, 11, 11, 0, 30, tzinfo=UTC)),  # за сутки, сразу после полуночи
        _flight(datetime(2026, 11, 12, 8, 0, tzinfo=UTC)),  # запрошенная дата
        _flight(datetime(2026, 11, 13, 23, 0, tzinfo=UTC)),  # за сутки вперёд, до полуночи
    ]

    kept = filter_by_date(flights, ON_DATE)

    assert [f.scheduled_departure for f in kept] == [
        datetime(2026, 11, 11, 0, 30, tzinfo=UTC),
        datetime(2026, 11, 12, 8, 0, tzinfo=UTC),
        datetime(2026, 11, 13, 23, 0, tzinfo=UTC),
    ]


def test_filter_by_date_empty_list() -> None:
    assert filter_by_date([], ON_DATE) == []
