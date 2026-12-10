"""Контракт поставщика расписаний; реализация — в `app.providers.yandex`.

Транспорт абстрагирован: сценарии и воркер не знают про формат Яндекс.Расписаний
и работают только с `TripInfo` (все моменты — aware UTC).
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from app.models import TransportMode, TripStatus


@dataclass(frozen=True, slots=True)
class TripInfo:
    """Рейс от поставщика; все моменты — aware, в UTC: единый формат независимо от API."""

    provider_ref: str
    mode: TransportMode
    number: str
    departure_code: str
    arrival_code: str
    scheduled_departure: datetime
    scheduled_arrival: datetime
    estimated_arrival: datetime | None
    status: TripStatus


@dataclass(frozen=True, slots=True)
class TripQuery:
    """Поиск рейсов по маршруту и дате; номер — необязательный фильтр."""

    mode: TransportMode
    departure_code: str
    arrival_code: str
    on_date: date
    number: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderTripRef:
    """Ссылка на сохранённый рейс поставщика для повторного запроса.

    `scheduled_departure` — плановое время вылета сохранённого рейса (UTC). Оно
    необязательно и уточняет поиск, если поставщик сменил uid нитки: без него при
    нескольких рейсах с тем же номером выбор неоднозначен.
    """

    provider_ref: str
    mode: TransportMode
    number: str
    departure_code: str
    arrival_code: str
    on_date: date
    scheduled_departure: datetime | None = None


class ProviderUnavailableError(Exception):
    """Поставщик недоступен: сеть, таймаут, HTTP-ошибка или ошибка в его ответе."""


class TripProvider(Protocol):
    """Источник расписания: поиск по маршруту и дате, свежие данные по ссылке."""

    async def search(self, query: TripQuery) -> list[TripInfo]:
        """Рейсы маршрута на дату; номер задан — только совпадающие."""
        ...

    async def refresh(self, ref: ProviderTripRef) -> TripInfo | None:
        """Свежие данные рейса по ссылке; поставщик больше не отдаёт рейс — `None`."""
        ...
