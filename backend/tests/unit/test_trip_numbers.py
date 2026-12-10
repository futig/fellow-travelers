import pytest

from app.models.enums import TransportMode
from app.schemas.trip import (
    FLIGHT_NUMBER_RE,
    TRAIN_NUMBER_RE,
    normalize_number,
    normalize_train_number,
    normalize_trip_number,
    trip_number_error,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("001a", "001А"),
        ("001A", "001А"),
        ("001а", "001А"),
        (" 001а ", "001А"),
        ("724", "724"),
        ("7001", "7001"),
    ],
)
def test_normalize_train_number(raw: str, expected: str) -> None:
    assert normalize_train_number(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("su 1234", "SU1234"), ("Su1234", "SU1234"), (" s7 12 ", "S712")],
)
def test_normalize_flight_number(raw: str, expected: str) -> None:
    assert normalize_number(raw) == expected
    assert normalize_trip_number(raw, TransportMode.FLIGHT) == expected


@pytest.mark.parametrize("number", ["001А", "001a", "724", "7001", "001 а"])
def test_train_number_pattern_accepts(number: str) -> None:
    assert TRAIN_NUMBER_RE.fullmatch(number)


@pytest.mark.parametrize("number", ["SU1234", "12", "12345", "001_А", ""])
def test_train_number_pattern_rejects(number: str) -> None:
    assert not TRAIN_NUMBER_RE.fullmatch(number)


@pytest.mark.parametrize("number", ["SU1234", "SU 1234", "s7 12", "U6123"])
def test_flight_number_pattern_accepts(number: str) -> None:
    assert FLIGHT_NUMBER_RE.fullmatch(number)


@pytest.mark.parametrize("number", ["SU  1234", "SU-1234", "SU", "123456789", ""])
def test_flight_number_pattern_rejects(number: str) -> None:
    assert not FLIGHT_NUMBER_RE.fullmatch(number)


def test_trip_number_normalization_depends_on_mode() -> None:
    assert normalize_trip_number("001a", TransportMode.TRAIN) == "001А"
    assert normalize_trip_number("su 1234", TransportMode.FLIGHT) == "SU1234"
    assert trip_number_error(TransportMode.FLIGHT) == "Номер рейса — например, SU 1148"
    assert trip_number_error(TransportMode.TRAIN) == "Номер поезда — например, 001А"
