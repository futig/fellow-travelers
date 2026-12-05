"""Контракт поставщика данных о рейсах; реализация AeroAPI — в `app.flights.aeroapi`.

Транспорт абстрагирован: сценарии и воркер не знают про формат AeroAPI и работают
только с `FlightInfo` (все моменты — aware UTC).
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from app.models import TripStatus


@dataclass(frozen=True, slots=True)
class FlightInfo:
    """Рейс от поставщика; все моменты — aware, в UTC: единый формат независимо от API."""

    provider_ref: str
    departure_code: str
    arrival_code: str
    scheduled_departure: datetime
    scheduled_arrival: datetime
    estimated_arrival: datetime | None
    status: TripStatus


class ProviderUnavailableError(Exception):
    """Поставщик недоступен: токен не задан, сеть, таймаут или HTTP-ошибка."""


class FlightProvider(Protocol):
    """Источник данных о рейсах: поиск по номеру и дате, свежие данные по ссылке."""

    async def search(self, number: str, on_date: date) -> list[FlightInfo]:
        """Рейсы, чей вылет (UTC) попадает в окно вокруг запрошенной даты."""
        ...

    async def fetch(self, provider_ref: str) -> FlightInfo | None:
        """Свежие данные рейса по ссылке поставщика; данных нет — `None`."""
        ...
