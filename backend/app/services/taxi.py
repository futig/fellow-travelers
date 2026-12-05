"""Ссылка на маршрут в Яндекс Go (CAP-10, M-05).

Чистая функция без БД: точки приходят как dict из JSONB модели Event
(ключи address/lat/lon, отсутствующие ключи — нормальный случай).
"""

from collections.abc import Mapping
from typing import Any

from app.config import get_settings

_ROUTE_URL = "https://3.redirect.appmetrica.yandex.com/route"


def _is_coordinate(value: Any) -> bool:
    """Числовая координата; bool — это int для Python, но не для нас."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _coordinates(point: Mapping[str, Any]) -> tuple[float, float] | None:
    """(lat, lon), если обе координаты числовые; иначе None."""
    lat: Any = point.get("lat")
    lon: Any = point.get("lon")
    if not _is_coordinate(lat) or not _is_coordinate(lon):
        return None
    return float(lat), float(lon)


def yandex_go_url(pickup: Mapping[str, Any], destination: Mapping[str, Any]) -> str | None:
    """Ссылка перехода в Яндекс Go от точки посадки до конца поездки.

    Нужны числовые координаты обеих точек и настроенный `yandex_go_tracking_id`
    (`appmetrica_tracking_id`): без любого из условий ссылка не строится —
    в контракте допускается null.
    """
    tracking_id = get_settings().yandex_go_tracking_id
    if not tracking_id:
        return None
    start = _coordinates(pickup)
    end = _coordinates(destination)
    if start is None or end is None:
        return None
    return (
        f"{_ROUTE_URL}?start-lat={start[0]}&start-lon={start[1]}"
        f"&end-lat={end[0]}&end-lon={end[1]}"
        f"&appmetrica_tracking_id={tracking_id}"
    )
