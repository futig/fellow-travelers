"""FlightAware AeroAPI v4: чистый разбор ответа поставщика и HTTP-клиент.

Чистые функции (`map_status`, `parse_flight`, `filter_by_date`) тестируются без сети;
класс ошибок HTTP один на все случаи — пользователю всё равно, что именно отвалилось.
"""

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

# aiohttp — транзитивная зависимость aiogram;
# в pyproject не добавляли (uv недоступен для перегенерации lock)
import aiohttp

from app.flights import FlightInfo, ProviderUnavailableError
from app.models import TripStatus

_DAY = timedelta(days=1)

# статусы «в воздухе» у AeroAPI (регистр в ответе произвольный): рейс уже вылетел
_EN_ROUTE = frozenset({"en route", "airborne", "in air", "departed", "in_air"})


def _status_text(payload: Mapping[str, Any]) -> str:
    """Поле `status` в нижнем регистре; нет строки — пустая."""
    status = payload.get("status")
    return status.lower() if isinstance(status, str) else ""


def map_status(payload: Mapping[str, Any]) -> TripStatus:
    """Статус AeroAPI -> `TripStatus`: факт сильнее плана, отмена сильнее факта."""
    if payload.get("cancelled"):
        return TripStatus.CANCELLED
    if payload.get("actual_in"):
        return TripStatus.LANDED
    status = _status_text(payload)
    if payload.get("actual_off") or status in _EN_ROUTE:
        return TripStatus.DEPARTED
    if (payload.get("arrival_delay") or 0) > 0 or status == "delayed":
        return TripStatus.DELAYED
    return TripStatus.SCHEDULED


def _moment(payload: Mapping[str, Any], key: str) -> datetime | None:
    """Момент из поля ISO 8601; поле отсутствует или пусто — `None` (поле необязательное)."""
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        return None
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _airport_code(node: object) -> str | None:
    """IATA-код из узла `origin`/`destination`; узла нет или код пуст — `None`."""
    if not isinstance(node, Mapping):
        return None
    code = node.get("code_iata")
    return code if isinstance(code, str) and code else None


def parse_flight(payload: Mapping[str, Any]) -> FlightInfo | None:
    """Полёт AeroAPI -> `FlightInfo`; не хватает обязательного поля — `None` (рейс пропускается)."""
    departure_code = _airport_code(payload.get("origin"))
    arrival_code = _airport_code(payload.get("destination"))
    # AeroAPI отдаёт расписание вылета как scheduled_off, для некоторых рейсов — scheduled_out
    scheduled_departure = _moment(payload, "scheduled_off") or _moment(payload, "scheduled_out")
    scheduled_arrival = _moment(payload, "scheduled_in")
    ref = payload.get("id")
    if (
        departure_code is None
        or arrival_code is None
        or scheduled_departure is None
        or scheduled_arrival is None
        or ref is None
    ):
        return None
    return FlightInfo(
        provider_ref=str(ref),
        departure_code=departure_code,
        arrival_code=arrival_code,
        scheduled_departure=scheduled_departure,
        scheduled_arrival=scheduled_arrival,
        # фактическое прибытие достовернее расчётного поставщика
        estimated_arrival=_moment(payload, "actual_in") or _moment(payload, "estimated_in"),
        status=map_status(payload),
    )


def filter_by_date(flights: list[FlightInfo], on_date: date) -> list[FlightInfo]:
    """Оставляет рейсы с датой вылета (UTC) в окне ±1 сутки от запрошенной.

    AeroAPI ищет по мгновениям и отдаёт и ночные рейсы соседних суток: по календарной дате
    вылета решаем, тот ли это день, который просил пользователь (см. Review Focus п. 1).
    """
    return [
        flight
        for flight in flights
        if on_date - _DAY <= flight.scheduled_departure.date() <= on_date + _DAY
    ]


class AeroApiProvider:
    """Поставщик FlightAware AeroAPI v4.

    Сессия aiohttp открывается на каждый запрос: поиск и опрос редки, а держать сессию
    открытой между запросами некому — незакрытая сессия даёт ResourceWarning, который
    в тестах (`-W error`) считается ошибкой.
    """

    def __init__(self, base_url: str, token: str, timeout: float = 10.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def search(self, number: str, on_date: date) -> list[FlightInfo]:
        """Рейсы с вылетом в мгновенном окне `[on_date − 1 день; on_date + 2 дня)` UTC."""
        start = datetime.combine(on_date - _DAY, datetime.min.time(), tzinfo=UTC)
        end = datetime.combine(on_date + 2 * _DAY, datetime.min.time(), tzinfo=UTC)
        query = urlencode({"start": start.isoformat(), "end": end.isoformat()})
        payload = await self._get(f"/flights/{quote(number)}?{query}")
        flights_raw = payload.get("flights") if isinstance(payload, Mapping) else None
        flights: list[FlightInfo] = []
        if isinstance(flights_raw, list):
            for item in flights_raw:
                if isinstance(item, Mapping) and (flight := parse_flight(item)) is not None:
                    flights.append(flight)
        return filter_by_date(flights, on_date)

    async def fetch(self, provider_ref: str) -> FlightInfo | None:
        """Свежие данные рейса по его `provider_ref`; AeroAPI отдаёт список — берём первый."""
        payload = await self._get(f"/flights/{quote(provider_ref)}")
        flights_raw = payload.get("flights") if isinstance(payload, Mapping) else None
        if isinstance(flights_raw, list) and flights_raw:
            first = flights_raw[0]
            return parse_flight(first) if isinstance(first, Mapping) else None
        return None

    async def _get(self, path: str) -> Any:
        """GET с `Authorization: Bearer`; сеть/таймаут/HTTP >= 400 — `ProviderUnavailableError`.

        Текст ответа поставщика в исключение и логи не попадает: он не контролируется нами
        и может содержать что угодно; для диагностики хватает класса ошибки и статуса.
        """
        try:
            async with (
                aiohttp.ClientSession(
                    headers={"Authorization": f"Bearer {self._token}"}, timeout=self._timeout
                ) as session,
                session.get(f"{self._base_url}{path}") as response,
            ):
                if response.status >= 400:
                    raise ProviderUnavailableError(f"AeroAPI HTTP {response.status}")
                return await response.json()
        except (TimeoutError, aiohttp.ClientError) as exc:
            raise ProviderUnavailableError(type(exc).__name__) from exc
