"""Разбор ответа Яндекс.Расписаний и HTTP-клиент без сети: фикстуры поиска и ошибки."""

import copy
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

import aiohttp
import pytest

from app.models import TransportMode, TripStatus
from app.providers import ProviderTripRef, ProviderUnavailableError, TripInfo, TripQuery
from app.providers.yandex import (
    YandexRaspProvider,
    match_trip,
    parse_search_response,
    search_params,
)

ON_DATE = date(2026, 11, 12)
BASE_URL = "https://rasp.test/v3.0"
API_KEY = "test-api-key"
DEPARTURE = datetime(2026, 11, 12, 5, 0, tzinfo=UTC)


def station(code: str) -> dict[str, Any]:
    """Станция в формате ответа Яндекса."""
    return {"code": code, "type": "station", "title": code}


def thread(uid: str, number: str, transport_type: str) -> dict[str, Any]:
    """Нитка рейса в формате ответа Яндекса."""
    return {"uid": uid, "number": number, "transport_type": transport_type, "title": ""}


def plane_segment() -> dict[str, Any]:
    """Самолёт SVO -> LED: вылет 08:00+03:00 (05:00 UTC), номер с пробелом."""
    return {
        "from": station("SVO"),
        "to": station("LED"),
        "thread": thread("SU-1827A_c26_agent", "SU 1827", "plane"),
        "departure": "2026-11-12T08:00:00+03:00",
        "arrival": "2026-11-12T09:30:00+03:00",
    }


def train_segment() -> dict[str, Any]:
    """Поезд s2000001 -> s9602494: вылет 18:40+07:00 (11:40 UTC), кириллическая буква."""
    return {
        "from": station("s2000001"),
        "to": station("s9602494"),
        "thread": thread("038AA_tis", "038А", "train"),
        "departure": "2026-11-12T18:40:00+07:00",
        "arrival": "2026-11-14T06:15:00+03:00",
    }


def interval_segment() -> dict[str, Any]:
    """Интервальный рейс: все поля на месте, но в выдачу попадать не должен."""
    return {
        "from": station("SVO"),
        "to": station("LED"),
        "thread": thread("INTERVAL_1", "SU 9999", "plane"),
        "departure": "2026-11-12T10:00:00+03:00",
        "arrival": "2026-11-12T11:00:00+03:00",
    }


def search_payload() -> dict[str, Any]:
    """Ответ поиска: самолёт, поезд и интервальный рейс."""
    return {
        "pagination": {"total": 2, "limit": 100, "offset": 0},
        "interval_segments": [interval_segment()],
        "segments": [plane_segment(), train_segment()],
    }


def changed(segment: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """Копия сегмента с заменёнными полями."""
    result = copy.deepcopy(segment)
    result.update(changes)
    return result


def changed_thread(segment: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """Копия сегмента с заменёнными полями нитки."""
    result = copy.deepcopy(segment)
    result["thread"].update(changes)
    return result


def without(segment: dict[str, Any], key: str) -> dict[str, Any]:
    """Копия сегмента без одного поля."""
    result = copy.deepcopy(segment)
    del result[key]
    return result


def without_thread(segment: dict[str, Any], key: str) -> dict[str, Any]:
    """Копия сегмента без одного поля нитки."""
    result = copy.deepcopy(segment)
    del result["thread"][key]
    return result


def expected_plane() -> TripInfo:
    """Самолёт из `plane_segment` после разбора."""
    return TripInfo(
        provider_ref="SU-1827A_c26_agent",
        mode=TransportMode.FLIGHT,
        number="SU1827",
        departure_code="SVO",
        arrival_code="LED",
        scheduled_departure=datetime(2026, 11, 12, 5, 0, tzinfo=UTC),
        scheduled_arrival=datetime(2026, 11, 12, 6, 30, tzinfo=UTC),
        estimated_arrival=None,
        status=TripStatus.SCHEDULED,
    )


def expected_train() -> TripInfo:
    """Поезд из `train_segment` после разбора."""
    return TripInfo(
        provider_ref="038AA_tis",
        mode=TransportMode.TRAIN,
        number="038А",
        departure_code="s2000001",
        arrival_code="s9602494",
        scheduled_departure=datetime(2026, 11, 12, 11, 40, tzinfo=UTC),
        scheduled_arrival=datetime(2026, 11, 14, 3, 15, tzinfo=UTC),
        estimated_arrival=None,
        status=TripStatus.SCHEDULED,
    )


def flight_query() -> TripQuery:
    """Запрос самолёта SVO -> LED на тестовую дату."""
    return TripQuery(
        mode=TransportMode.FLIGHT,
        departure_code="SVO",
        arrival_code="LED",
        on_date=ON_DATE,
    )


class FakeResponse:
    """Ответ aiohttp: статус, payload или ошибка разбора JSON."""

    def __init__(
        self,
        *,
        status: int = 200,
        payload: Any = None,
        json_error: Exception | None = None,
    ) -> None:
        self.status = status
        self._payload = payload
        self._json_error = json_error

    async def json(self) -> Any:
        if self._json_error is not None:
            raise self._json_error
        return self._payload

    async def __aenter__(self) -> "FakeResponse":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


class FakeSession:
    """Сессия aiohttp: хранит аргументы конструктора и запросы, сеть не трогает."""

    def __init__(self, response: FakeResponse | None, request_error: Exception | None) -> None:
        self.response = response
        self.request_error = request_error
        self.kwargs: dict[str, Any] = {}
        self.requests: list[tuple[str, Mapping[str, str]]] = []

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def get(self, url: str, *, params: Mapping[str, str]) -> FakeResponse:
        if self.request_error is not None:
            raise self.request_error
        assert self.response is not None
        self.requests.append((url, params))
        return self.response


def install_aiohttp(
    monkeypatch: pytest.MonkeyPatch,
    *,
    response: FakeResponse | None = None,
    request_error: Exception | None = None,
) -> FakeSession:
    """Подменяет `aiohttp.ClientSession` на `FakeSession` без реальной сети."""
    session = FakeSession(response, request_error)

    def fake_client_session(**kwargs: Any) -> FakeSession:
        session.kwargs = kwargs
        return session

    monkeypatch.setattr(aiohttp, "ClientSession", fake_client_session)
    return session


def test_parse_flight_normalizes_number_and_converts_to_utc() -> None:
    trips = parse_search_response(search_payload(), TransportMode.FLIGHT)

    assert trips == [expected_plane()]


def test_parse_train_normalizes_cyrillic_and_converts_to_utc() -> None:
    trips = parse_search_response(search_payload(), TransportMode.TRAIN)

    assert trips == [expected_train()]


def test_parse_ignores_interval_segments() -> None:
    payload = {"interval_segments": [interval_segment()], "segments": []}

    assert parse_search_response(payload, TransportMode.FLIGHT) == []


def test_parse_skips_other_transport_type() -> None:
    payload = {"segments": [plane_segment(), train_segment()]}

    assert parse_search_response(payload, TransportMode.FLIGHT) == [expected_plane()]
    assert parse_search_response(payload, TransportMode.TRAIN) == [expected_train()]


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param(without(plane_segment(), "thread"), id="no-thread"),
        pytest.param(changed(plane_segment(), thread="oops"), id="thread-not-mapping"),
        pytest.param(changed_thread(plane_segment(), transport_type="train"), id="wrong-type"),
        pytest.param(without_thread(plane_segment(), "uid"), id="no-uid"),
        pytest.param(changed_thread(plane_segment(), uid=""), id="empty-uid"),
        pytest.param(changed_thread(plane_segment(), uid=None), id="null-uid"),
        pytest.param(changed_thread(plane_segment(), number=""), id="empty-number"),
        pytest.param(changed_thread(plane_segment(), number=None), id="null-number"),
        pytest.param(without(plane_segment(), "from"), id="no-from"),
        pytest.param(
            changed(plane_segment(), **{"from": {"title": "SVO"}}), id="from-without-code"
        ),
        pytest.param(changed(plane_segment(), **{"from": {"code": ""}}), id="empty-from-code"),
        pytest.param(without(plane_segment(), "to"), id="no-to"),
        pytest.param(changed(plane_segment(), **{"to": {"code": ""}}), id="empty-to-code"),
        pytest.param(without(plane_segment(), "departure"), id="no-departure"),
        pytest.param(changed(plane_segment(), departure=""), id="empty-departure"),
        pytest.param(changed(plane_segment(), departure="soon"), id="bad-departure"),
        pytest.param(without(plane_segment(), "arrival"), id="no-arrival"),
        pytest.param(changed(plane_segment(), arrival=""), id="empty-arrival"),
        pytest.param(changed(plane_segment(), arrival="later"), id="bad-arrival"),
    ],
)
def test_parse_skips_segment_without_required_field(broken: dict[str, Any]) -> None:
    assert parse_search_response({"segments": [broken]}, TransportMode.FLIGHT) == []


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param([], id="list"),
        pytest.param("oops", id="string"),
        pytest.param({}, id="no-segments"),
        pytest.param({"segments": None}, id="null-segments"),
        pytest.param({"segments": {}}, id="segments-not-list"),
        pytest.param({"segments": ["oops"]}, id="segment-not-mapping"),
    ],
)
def test_parse_tolerates_missing_or_broken_segments(payload: Any) -> None:
    assert parse_search_response(payload, TransportMode.FLIGHT) == []


def test_parse_naive_time_is_treated_as_utc() -> None:
    segment = changed(
        plane_segment(),
        departure="2026-11-12T08:00:00",
        arrival="2026-11-12T09:30:00",
    )

    trips = parse_search_response({"segments": [segment]}, TransportMode.FLIGHT)

    assert trips[0].scheduled_departure == datetime(2026, 11, 12, 8, 0, tzinfo=UTC)
    assert trips[0].scheduled_arrival == datetime(2026, 11, 12, 9, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("mode", "number", "expected"),
    [
        pytest.param(TransportMode.FLIGHT, None, [expected_plane()], id="flight-all"),
        pytest.param(TransportMode.FLIGHT, "su 1827", [expected_plane()], id="flight-number"),
        pytest.param(TransportMode.FLIGHT, "SU1827", [expected_plane()], id="flight-exact"),
        pytest.param(TransportMode.FLIGHT, "SU9999", [], id="flight-absent"),
        pytest.param(TransportMode.TRAIN, None, [expected_train()], id="train-all"),
        pytest.param(TransportMode.TRAIN, "038a", [expected_train()], id="train-number"),
        pytest.param(TransportMode.TRAIN, "038А", [expected_train()], id="train-exact"),
        pytest.param(TransportMode.TRAIN, "SU1827", [], id="train-absent"),
    ],
)
def test_parse_filters_by_number(
    mode: TransportMode, number: str | None, expected: list[TripInfo]
) -> None:
    assert parse_search_response(search_payload(), mode, number) == expected


def make_trip(
    *,
    provider_ref: str = "uid-1",
    number: str = "SU1827",
    mode: TransportMode = TransportMode.FLIGHT,
    scheduled_departure: datetime = DEPARTURE,
) -> TripInfo:
    """Рейс поставщика для проверки сопоставления."""
    return TripInfo(
        provider_ref=provider_ref,
        mode=mode,
        number=number,
        departure_code="SVO",
        arrival_code="LED",
        scheduled_departure=scheduled_departure,
        scheduled_arrival=scheduled_departure + timedelta(hours=1, minutes=30),
        estimated_arrival=None,
        status=TripStatus.SCHEDULED,
    )


def make_ref(
    *,
    provider_ref: str = "uid-1",
    number: str = "SU1827",
    mode: TransportMode = TransportMode.FLIGHT,
    scheduled_departure: datetime | None = None,
) -> ProviderTripRef:
    """Ссылка на сохранённый рейс для проверки сопоставления."""
    return ProviderTripRef(
        provider_ref=provider_ref,
        mode=mode,
        number=number,
        departure_code="SVO",
        arrival_code="LED",
        on_date=ON_DATE,
        scheduled_departure=scheduled_departure,
    )


def test_match_by_uid_ignores_changed_time() -> None:
    trip = make_trip(scheduled_departure=DEPARTURE + timedelta(hours=3))
    ref = make_ref(scheduled_departure=DEPARTURE)

    assert match_trip([trip], ref) is trip


def test_match_by_number_and_exact_time_when_uid_changed() -> None:
    first = make_trip(provider_ref="old", scheduled_departure=DEPARTURE)
    second = make_trip(provider_ref="new", scheduled_departure=DEPARTURE + timedelta(hours=2))
    ref = make_ref(provider_ref="gone", scheduled_departure=second.scheduled_departure)

    assert match_trip([first, second], ref) is second


def test_match_by_unique_number_without_uid_and_time() -> None:
    only = make_trip(provider_ref="new")
    ref = make_ref(provider_ref="gone", number="su 1827")

    assert match_trip([only], ref) is only


def test_match_by_unique_number_when_time_changed() -> None:
    shifted = make_trip(provider_ref="new", scheduled_departure=DEPARTURE + timedelta(minutes=10))
    ref = make_ref(provider_ref="gone", scheduled_departure=DEPARTURE)

    assert match_trip([shifted], ref) is shifted


def test_match_ambiguous_number_without_time_returns_none() -> None:
    trips = [
        make_trip(provider_ref="a", scheduled_departure=DEPARTURE),
        make_trip(provider_ref="b", scheduled_departure=DEPARTURE + timedelta(hours=2)),
    ]

    assert match_trip(trips, make_ref(provider_ref="gone")) is None


def test_match_returns_none_without_candidates() -> None:
    assert match_trip([], make_ref()) is None
    other = make_trip(provider_ref="other", number="SU9999")
    assert match_trip([other], make_ref()) is None


def test_search_params_flight_uses_iata_and_plane() -> None:
    query = TripQuery(
        mode=TransportMode.FLIGHT,
        departure_code="SVO",
        arrival_code="LED",
        on_date=ON_DATE,
        number="SU 1827",
    )

    assert search_params(query) == {
        "format": "json",
        "lang": "ru_RU",
        "from": "SVO",
        "to": "LED",
        "date": "2026-11-12",
        "transport_types": "plane",
        "limit": "100",
        "show_systems": "yandex",
        "system": "iata",
    }


def test_search_params_train_uses_yandex_and_train() -> None:
    query = TripQuery(
        mode=TransportMode.TRAIN,
        departure_code="s2000001",
        arrival_code="s9602494",
        on_date=ON_DATE,
    )

    assert search_params(query) == {
        "format": "json",
        "lang": "ru_RU",
        "from": "s2000001",
        "to": "s9602494",
        "date": "2026-11-12",
        "transport_types": "train",
        "limit": "100",
        "show_systems": "yandex",
        "system": "yandex",
    }


async def test_refresh_searches_route_and_matches_by_uid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = YandexRaspProvider(BASE_URL, API_KEY)
    calls: list[dict[str, str]] = []

    async def fake_get(params: Mapping[str, str]) -> Any:
        calls.append(dict(params))
        return search_payload()

    monkeypatch.setattr(provider, "_get", fake_get)
    ref = ProviderTripRef(
        provider_ref="SU-1827A_c26_agent",
        mode=TransportMode.FLIGHT,
        number="SU1827",
        departure_code="SVO",
        arrival_code="LED",
        on_date=ON_DATE,
        scheduled_departure=DEPARTURE - timedelta(hours=1),
    )

    assert await provider.refresh(ref) == expected_plane()
    assert calls == [
        search_params(
            TripQuery(
                mode=TransportMode.FLIGHT,
                departure_code="SVO",
                arrival_code="LED",
                on_date=ON_DATE,
                number="SU1827",
            )
        )
    ]


async def test_refresh_returns_none_when_number_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = YandexRaspProvider(BASE_URL, API_KEY)

    async def fake_get(params: Mapping[str, str]) -> Any:
        return search_payload()

    monkeypatch.setattr(provider, "_get", fake_get)
    ref = ProviderTripRef(
        provider_ref="SU-9999A_c26_agent",
        mode=TransportMode.FLIGHT,
        number="SU9999",
        departure_code="SVO",
        arrival_code="LED",
        on_date=ON_DATE,
    )

    assert await provider.refresh(ref) is None


async def test_search_sends_key_in_authorization_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = install_aiohttp(monkeypatch, response=FakeResponse(payload=search_payload()))
    provider = YandexRaspProvider(BASE_URL, API_KEY)
    query = flight_query()

    assert await provider.search(query) == [expected_plane()]
    assert session.kwargs["headers"] == {"Authorization": API_KEY}
    assert session.requests == [(f"{BASE_URL}/search/", search_params(query))]


@pytest.mark.parametrize(
    ("response", "request_error"),
    [
        pytest.param(FakeResponse(status=500), None, id="http-500"),
        pytest.param(None, aiohttp.ClientError("boom"), id="client-error"),
        pytest.param(None, TimeoutError("slow"), id="timeout"),
        pytest.param(FakeResponse(json_error=ValueError("bad json")), None, id="invalid-json"),
    ],
)
async def test_search_maps_transport_failures_to_provider_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    response: FakeResponse | None,
    request_error: Exception | None,
) -> None:
    install_aiohttp(monkeypatch, response=response, request_error=request_error)
    provider = YandexRaspProvider(BASE_URL, API_KEY)

    with pytest.raises(ProviderUnavailableError):
        await provider.search(flight_query())


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"error": {"text": "provider-secret"}}, id="error-key"),
        pytest.param(["unexpected"], id="not-mapping"),
    ],
)
async def test_search_rejects_invalid_payload_without_leaking_text(
    monkeypatch: pytest.MonkeyPatch, payload: Any
) -> None:
    install_aiohttp(monkeypatch, response=FakeResponse(payload=payload))
    provider = YandexRaspProvider(BASE_URL, API_KEY)

    with pytest.raises(ProviderUnavailableError) as exc_info:
        await provider.search(flight_query())

    assert "provider-secret" not in str(exc_info.value)
