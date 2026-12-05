"""Ссылка Яндекс Go в GET /my-trip: координаты обеих точек + настроенный ключ (M-05).

Группа создаётся через API; её админ и участник — `user` (telegram 42),
участие добавляется фабрикой членства.
"""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import User
from tests.api.conftest import auth_headers
from tests.factories import make_membership
from tests.helpers.contract import assert_contract

TRIP_PATH = "/events/{event_id}/my-trip"
TRACKING_ID = "1234567890"


def event_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "title": "Конференция",
        "starts_on": "2026-11-12",
        "ends_on": "2026-11-14",
        "meeting_point": {"address": "Терминал D", "lat": 55.97, "lon": 37.41},
        "destination": {"address": "Отель", "lat": 55.75, "lon": 37.62},
        "meeting_instruction": "У стойки информации",
    }
    payload.update(overrides)
    return payload


async def create_group(client: AsyncClient, **overrides: Any) -> uuid.UUID:
    response = await client.post("/events", json=event_payload(**overrides), headers=auth_headers())
    assert response.status_code == 201
    assert_contract(response, "POST", "/events")
    return uuid.UUID(response.json()["id"])


async def get_trip(client: AsyncClient, event_id: uuid.UUID) -> Response:
    response = await client.get(f"/events/{event_id}/my-trip", headers=auth_headers())
    assert_contract(response, "GET", TRIP_PATH)
    return response


async def participant_group(
    monkeypatch: pytest.MonkeyPatch,
    api_client: AsyncClient,
    db_session: AsyncSession,
    user: User,
    tracking_id: str | None = TRACKING_ID,
    **overrides: Any,
) -> uuid.UUID:
    """Группа через API, `user` — её участник; при желании настраиваем ключ в окружении."""
    if tracking_id is None:
        monkeypatch.delenv("YANDEX_GO_TRACKING_ID", raising=False)
    else:
        monkeypatch.setenv("YANDEX_GO_TRACKING_ID", tracking_id)
    get_settings.cache_clear()
    event_id = await create_group(api_client, **overrides)
    await make_membership(db_session, event_id=event_id, user_id=user.id)
    return event_id


async def test_link_built_from_coordinates(
    monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event_id = await participant_group(monkeypatch, api_client, db_session, user)

    data = (await get_trip(api_client, event_id)).json()

    url = data["taxi"]["yandex_go_url"]
    assert url is not None
    assert url.startswith("https://3.redirect.appmetrica.yandex.com/route?")
    assert "start-lat=" in url
    assert "end-lon=" in url
    assert f"appmetrica_tracking_id={TRACKING_ID}" in url
    # pickup_point не задан — ссылка от места сбора до конца поездки
    assert "start-lat=55.97&start-lon=37.41" in url
    assert "end-lat=55.75&end-lon=37.62" in url


async def test_link_is_none_without_tracking_id(
    monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event_id = await participant_group(monkeypatch, api_client, db_session, user, tracking_id=None)

    data = (await get_trip(api_client, event_id)).json()

    assert data["taxi"]["yandex_go_url"] is None


async def test_link_is_none_without_coordinates(
    monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event_id = await participant_group(
        monkeypatch,
        api_client,
        db_session,
        user,
        meeting_point={"address": "Аэропорт"},
        destination={"address": "Отель"},
    )

    data = (await get_trip(api_client, event_id)).json()

    assert data["taxi"]["yandex_go_url"] is None


async def test_no_pickup_point_falls_back_to_meeting_point(
    monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event_id = await participant_group(monkeypatch, api_client, db_session, user)

    data = (await get_trip(api_client, event_id)).json()

    assert data["taxi"]["from"] == data["event"]["meeting_point"]
    url = data["taxi"]["yandex_go_url"]
    assert url is not None
    assert "start-lat=55.97&start-lon=37.41" in url


async def test_link_uses_explicit_pickup_point(
    monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient, db_session: AsyncSession, user: User
) -> None:
    event_id = await participant_group(
        monkeypatch,
        api_client,
        db_session,
        user,
        pickup_point={"address": "Парковка P1", "lat": 55.9, "lon": 37.4},
    )

    data = (await get_trip(api_client, event_id)).json()

    assert data["taxi"]["from"]["address"] == "Парковка P1"
    url = data["taxi"]["yandex_go_url"]
    assert url is not None
    assert "start-lat=55.9&start-lon=37.4" in url
