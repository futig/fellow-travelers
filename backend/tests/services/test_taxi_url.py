"""Ссылка Яндекс Go: строится только при координатах обеих точек и настроенном ключе (M-05)."""

from collections.abc import Iterator
from typing import Any

import pytest

from app.config import get_settings
from app.services.taxi import yandex_go_url

TRACKING_ID = "1234567890"
URL_PREFIX = "https://3.redirect.appmetrica.yandex.com/route?"

PICKUP = {"address": "Терминал D", "lat": 55.97, "lon": 37.41}
DESTINATION = {"address": "Отель", "lat": 55.75, "lon": 37.62}


@pytest.fixture(autouse=True)
def _fresh_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Чистый кэш настроек: окружение одного кейса не протекает в соседние тесты."""
    monkeypatch.delenv("YANDEX_GO_TRACKING_ID", raising=False)
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


def with_tracking_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YANDEX_GO_TRACKING_ID", TRACKING_ID)
    get_settings.cache_clear()


def test_url_with_coordinates_and_tracking_id(monkeypatch: pytest.MonkeyPatch) -> None:
    with_tracking_id(monkeypatch)

    url = yandex_go_url(PICKUP, DESTINATION)

    assert url == (
        f"{URL_PREFIX}start-lat=55.97&start-lon=37.41"
        f"&end-lat=55.75&end-lon=37.62&appmetrica_tracking_id={TRACKING_ID}"
    )


def test_no_url_without_pickup_coordinates(monkeypatch: pytest.MonkeyPatch) -> None:
    with_tracking_id(monkeypatch)

    pickup: dict[str, Any] = {"address": "Парковка P1"}

    assert yandex_go_url(pickup, DESTINATION) is None


def test_no_url_when_destination_has_no_lat(monkeypatch: pytest.MonkeyPatch) -> None:
    with_tracking_id(monkeypatch)

    destination: dict[str, Any] = {"address": "Отель", "lon": 37.62}

    assert yandex_go_url(PICKUP, destination) is None


def test_integer_coordinates_are_cast_to_float(monkeypatch: pytest.MonkeyPatch) -> None:
    with_tracking_id(monkeypatch)

    pickup = {"address": "A", "lat": 56, "lon": 38}
    destination = {"address": "B", "lat": 55, "lon": 37}

    url = yandex_go_url(pickup, destination)

    assert url == (
        f"{URL_PREFIX}start-lat=56.0&start-lon=38.0"
        f"&end-lat=55.0&end-lon=37.0&appmetrica_tracking_id={TRACKING_ID}"
    )


def test_no_url_without_tracking_id() -> None:
    # YANDEX_GO_TRACKING_ID уже удалён из окружения фикстурой _fresh_settings
    assert yandex_go_url(PICKUP, DESTINATION) is None


def test_bool_is_not_a_number(monkeypatch: pytest.MonkeyPatch) -> None:
    with_tracking_id(monkeypatch)

    bad: dict[str, Any] = {"address": "A", "lat": True, "lon": 37.41}

    assert yandex_go_url(bad, DESTINATION) is None


def test_tracking_id_surrounding_whitespace_is_stripped(monkeypatch: pytest.MonkeyPatch) -> None:
    # валидатор настроек снимает пробелы: ссылка собирается с «чистым» ключом
    monkeypatch.setenv("YANDEX_GO_TRACKING_ID", f"  {TRACKING_ID}  ")
    get_settings.cache_clear()

    url = yandex_go_url(PICKUP, DESTINATION)

    assert url is not None
    assert url.endswith(f"appmetrica_tracking_id={TRACKING_ID}")
