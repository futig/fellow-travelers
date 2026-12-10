import re
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

from app.models import Trip as TripModel
from app.models import TripSource, TripStatus
from app.models.enums import TransportMode
from app.schemas.location import Location
from app.timezones import to_local

# форматы из openapi.yaml; для ручного рейса проверяются в сервисе по выбранному mode
FLIGHT_NUMBER_RE = re.compile(r"^[A-Za-z0-9]{2,3}\s?\d{1,5}$")
TRAIN_NUMBER_RE = re.compile(r"^\d{3,4}\s?[A-Za-zА-Яа-яЁё]?$")

# авиационный номер: pattern проверяется на входе (GET /flights/search)
FlightNumber = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=FLIGHT_NUMBER_RE.pattern)
]
# номер ручного рейса: формат зависит от mode, поэтому здесь только общие ограничения
TripNumber = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=10)]

# латинские буквы, совпадающие по начертанию с кириллическими: в номере поезда — кириллица
_FLIGHT_TO_CYRILLIC = str.maketrans("ABEKMHOPCTXY", "АВЕКМНОРСТХУ")


def normalize_number(number: str) -> str:
    """Авиационный номер: `"su 1234"` -> `"SU1234"`."""
    return "".join(number.split()).upper()


def normalize_train_number(number: str) -> str:
    """Номер поезда: без пробелов, верхний регистр, латинские двойники — кириллицей.

    `"001a"` -> `"001А"`, `" 7001 "` -> `"7001"`.
    """
    return normalize_number(number).translate(_FLIGHT_TO_CYRILLIC)


def normalize_trip_number(number: str, mode: TransportMode) -> str:
    """Нормализация по виду транспорта: у поезда дополнительно кириллизация буквы."""
    if mode is TransportMode.TRAIN:
        return normalize_train_number(number)
    return normalize_number(number)


def trip_number_re(mode: TransportMode) -> re.Pattern[str]:
    """Паттерн номера для вида транспорта (проверяется до нормализации)."""
    return TRAIN_NUMBER_RE if mode is TransportMode.TRAIN else FLIGHT_NUMBER_RE


def trip_number_error(mode: TransportMode) -> str:
    """Подсказка о формате номера для ошибки валидации."""
    if mode is TransportMode.TRAIN:
        return "Номер поезда — например, 001А"
    return "Номер рейса — например, SU 1148"


class TripInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: TransportMode
    number: TripNumber
    departure_location_id: uuid.UUID
    arrival_location_id: uuid.UUID
    scheduled_departure: datetime
    scheduled_arrival: datetime


class TripUpdate(BaseModel):
    """Частичное обновление. `null` допустим только для estimated_arrival.

    Что передано, различаем через `model_fields_set`.
    """

    model_config = ConfigDict(extra="forbid")

    number: TripNumber | None = None
    departure_location_id: uuid.UUID | None = None
    arrival_location_id: uuid.UUID | None = None
    scheduled_departure: datetime | None = None
    scheduled_arrival: datetime | None = None
    estimated_arrival: datetime | None = None

    @field_validator(
        "number",
        "departure_location_id",
        "arrival_location_id",
        "scheduled_departure",
        "scheduled_arrival",
        mode="before",
    )
    @classmethod
    def _not_null(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("Поле не может быть null")
        return value


class Trip(BaseModel):
    id: uuid.UUID
    event_id: uuid.UUID
    mode: TransportMode
    number: str
    departure_location: Location
    arrival_location: Location
    scheduled_departure: datetime
    scheduled_arrival: datetime
    estimated_arrival: datetime | None
    effective_arrival: datetime
    status: TripStatus
    source: TripSource
    updated_at: datetime

    @classmethod
    def build(cls, trip: TripModel) -> "Trip":
        """Время — со смещением своей точки. Локации рейса должны быть загружены."""
        departure = trip.departure_location
        arrival = trip.arrival_location
        estimated = trip.estimated_arrival
        return cls(
            id=trip.id,
            event_id=trip.event_id,
            mode=trip.mode,
            number=trip.number,
            departure_location=Location.build(departure),
            arrival_location=Location.build(arrival),
            scheduled_departure=to_local(trip.scheduled_departure, departure.timezone),
            scheduled_arrival=to_local(trip.scheduled_arrival, arrival.timezone),
            estimated_arrival=None if estimated is None else to_local(estimated, arrival.timezone),
            effective_arrival=to_local(trip.effective_arrival, arrival.timezone),
            status=trip.status,
            source=trip.source,
            updated_at=trip.updated_at.astimezone(UTC),
        )
