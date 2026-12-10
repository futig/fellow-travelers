"""Яндекс.Расписания v3.0: чистый разбор ответа поиска и HTTP-клиент.

Чистые функции (`search_params`, `parse_search_response`, `match_trip`) тестируются
без сети. Поставщик отдаёт только расписание: `estimated_arrival` всегда `None`,
статус — `scheduled`; задержки и отмены Яндекс не сообщает.
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

# aiohttp — транзитивная зависимость aiogram;
# в pyproject не добавляли (uv недоступен для перегенерации lock)
import aiohttp

from app.models import TransportMode, TripStatus
from app.providers import ProviderTripRef, ProviderUnavailableError, TripInfo, TripQuery
from app.schemas.trip import normalize_trip_number

# вид транспорта в терминах Яндекса: у самолёта — plane, хотя режим у нас flight
_TRANSPORT_TYPES = {
    TransportMode.FLIGHT: "plane",
    TransportMode.TRAIN: "train",
}

# система кодирования точек: аэропорты заданы IATA-кодами, вокзалы — s-кодами Яндекса
_CODE_SYSTEMS = {
    TransportMode.FLIGHT: "iata",
    TransportMode.TRAIN: "yandex",
}

# сколько рейсов просим у поставщика: больше страницы Яндекс всё равно не отдаёт
_LIMIT = "100"


def search_params(query: TripQuery) -> dict[str, str]:
    """Параметры `GET /search/`: номер рейса поставщик не ищет, фильтруем сами."""
    return {
        "format": "json",
        "lang": "ru_RU",
        "from": query.departure_code,
        "to": query.arrival_code,
        "date": query.on_date.isoformat(),
        "transport_types": _TRANSPORT_TYPES[query.mode],
        "limit": _LIMIT,
        "show_systems": "yandex",
        "system": _CODE_SYSTEMS[query.mode],
    }


def _text(node: Mapping[str, Any], key: str) -> str | None:
    """Непустая строка из поля; поля нет, оно не строка или пусто — `None`."""
    value = node.get(key)
    return value if isinstance(value, str) and value else None


def _station_code(node: object) -> str | None:
    """Код точки из узла `from`/`to`; узла или кода нет — `None`."""
    return _text(node, "code") if isinstance(node, Mapping) else None


def _moment(segment: Mapping[str, Any], key: str) -> datetime | None:
    """Момент из поля ISO 8601, приведённый к UTC; пусто или не разбирается — `None`."""
    value = segment.get(key)
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    # по документации смещение есть всегда; без него время неоднозначно — считаем UTC
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _parse_segment(segment: object, mode: TransportMode) -> TripInfo | None:
    """Сегмент ответа -> `TripInfo`; не хватает обязательного поля — `None`."""
    if not isinstance(segment, Mapping):
        return None
    thread = segment.get("thread")
    if not isinstance(thread, Mapping) or thread.get("transport_type") != _TRANSPORT_TYPES[mode]:
        return None
    provider_ref = _text(thread, "uid")
    raw_number = _text(thread, "number")
    departure_code = _station_code(segment.get("from"))
    arrival_code = _station_code(segment.get("to"))
    scheduled_departure = _moment(segment, "departure")
    scheduled_arrival = _moment(segment, "arrival")
    if (
        provider_ref is None
        or raw_number is None
        or departure_code is None
        or arrival_code is None
        or scheduled_departure is None
        or scheduled_arrival is None
    ):
        return None
    return TripInfo(
        provider_ref=provider_ref,
        mode=mode,
        number=normalize_trip_number(raw_number, mode),
        departure_code=departure_code,
        arrival_code=arrival_code,
        scheduled_departure=scheduled_departure,
        scheduled_arrival=scheduled_arrival,
        # Яндекс отдаёт только расписание — расчётного прибытия и задержек у него нет
        estimated_arrival=None,
        status=TripStatus.SCHEDULED,
    )


def parse_search_response(
    payload: Any, mode: TransportMode, number: str | None = None
) -> list[TripInfo]:
    """Рейсы из `segments` ответа поиска.

    `interval_segments` игнорируются: у них нет конкретного расписания. Неполные
    сегменты пропускаются. Номер задан — остаются только совпадающие после нормализации.
    """
    if not isinstance(payload, Mapping):
        return []
    segments = payload.get("segments")
    if not isinstance(segments, list):
        return []
    trips = [trip for item in segments if (trip := _parse_segment(item, mode)) is not None]
    if number is not None:
        wanted = normalize_trip_number(number, mode)
        trips = [trip for trip in trips if trip.number == wanted]
    return trips


def match_trip(trips: list[TripInfo], ref: ProviderTripRef) -> TripInfo | None:
    """Находит сохранённый рейс в свежей выдаче.

    Сначала по `uid` нитки (он мог остаться прежним при сдвиге времени), затем по номеру
    и точному плановому времени, затем по единственному рейсу с таким номером. Если
    кандидатов с номером несколько и время не помогло — `None`: не угадываем.
    """
    for trip in trips:
        if trip.provider_ref == ref.provider_ref:
            return trip
    wanted = normalize_trip_number(ref.number, ref.mode)
    same_number = [trip for trip in trips if trip.number == wanted]
    if ref.scheduled_departure is not None:
        for trip in same_number:
            if trip.scheduled_departure == ref.scheduled_departure:
                return trip
    return same_number[0] if len(same_number) == 1 else None


class YandexRaspProvider:
    """Поставщик Яндекс.Расписаний v3.0.

    Сессия aiohttp открывается на каждый запрос: поиск и опрос редки, а держать сессию
    открытой между запросами некому — незакрытая сессия даёт ResourceWarning, который
    в тестах (`-W error`) считается ошибкой.
    """

    def __init__(self, base_url: str, api_key: str, timeout: float = 10.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def search(self, query: TripQuery) -> list[TripInfo]:
        """Рейсы маршрута на дату; номер задан — только совпадающие."""
        payload = await self._get(search_params(query))
        return parse_search_response(payload, query.mode, query.number)

    async def refresh(self, ref: ProviderTripRef) -> TripInfo | None:
        """Свежие данные сохранённого рейса; поставщик его больше не отдаёт — `None`."""
        trips = await self.search(
            TripQuery(
                mode=ref.mode,
                departure_code=ref.departure_code,
                arrival_code=ref.arrival_code,
                on_date=ref.on_date,
                number=ref.number,
            )
        )
        return match_trip(trips, ref)

    async def _get(self, params: Mapping[str, str]) -> Any:
        """GET /search/ с ключом в `Authorization`; любые сбои — `ProviderUnavailableError`.

        Текст ответа поставщика в исключение и логи не попадает: он не контролируется нами
        и может содержать что угодно; для диагностики хватает класса ошибки и статуса.
        """
        try:
            async with (
                aiohttp.ClientSession(
                    headers={"Authorization": self._api_key}, timeout=self._timeout
                ) as session,
                session.get(f"{self._base_url}/search/", params=params) as response,
            ):
                if response.status >= 400:
                    raise ProviderUnavailableError(f"Яндекс.Расписания HTTP {response.status}")
                payload = await response.json()
        except (TimeoutError, aiohttp.ClientError, ValueError) as exc:
            raise ProviderUnavailableError(type(exc).__name__) from exc
        if not isinstance(payload, Mapping) or "error" in payload:
            raise ProviderUnavailableError("Яндекс.Расписания: некорректный ответ")
        return payload
