import asyncio
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import Update
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.bot.webhook import (
    MAX_BODY_SIZE,
    WEBHOOK_PATH,
    WEBHOOK_SECRET_HEADER,
    MemoryUpdateQueue,
    create_webhook_app,
)
from app.config import Settings
from tests.helpers.telegram import BOT_TOKEN

SECRET = "webhook-test-secret"
HEADERS = {WEBHOOK_SECRET_HEADER: SECRET}


@pytest.fixture
async def updates(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[MemoryUpdateQueue]:
    bot = Bot(BOT_TOKEN)
    dispatcher = Dispatcher()
    monkeypatch.setattr(dispatcher, "feed_update", AsyncMock())
    try:
        yield MemoryUpdateQueue(bot, dispatcher, capacity=1, recent_limit=2)
    finally:
        await dispatcher.storage.close()
        await bot.session.close()


@pytest.fixture
async def webhook_client(updates: MemoryUpdateQueue) -> AsyncIterator[AsyncClient]:
    app = create_webhook_app(updates.bot, updates.dispatcher, SECRET, queue=updates)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app), base_url="http://bot") as client,
    ):
        yield client


def processor(updates: MemoryUpdateQueue) -> AsyncMock:
    method = updates.dispatcher.feed_update
    assert isinstance(method, AsyncMock)
    return method


async def test_acknowledges_before_processing_and_deduplicates(
    updates: MemoryUpdateQueue, webhook_client: AsyncClient
) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def blocked(bot: Bot, update: Update) -> None:
        started.set()
        await release.wait()

    processor(updates).side_effect = blocked
    try:
        response = await webhook_client.post(WEBHOOK_PATH, headers=HEADERS, json={"update_id": 1})
        assert response.status_code == 200
        await asyncio.wait_for(started.wait(), timeout=1)
        assert not release.is_set()  # Уже подтвердили Telegram, обработчик ещё ждёт.
        assert (
            await webhook_client.post(WEBHOOK_PATH, headers=HEADERS, json={"update_id": 1})
        ).status_code == 200
    finally:
        release.set()
    await asyncio.wait_for(updates.queue.join(), timeout=1)
    assert (
        await webhook_client.post(WEBHOOK_PATH, headers=HEADERS, json={"update_id": 1})
    ).status_code == 200
    processor(updates).assert_awaited_once()


async def test_full_queue_rejects_without_reserving_id(
    updates: MemoryUpdateQueue, webhook_client: AsyncClient
) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def blocked(bot: Bot, update: Update) -> None:
        started.set()
        await release.wait()

    processor(updates).side_effect = blocked
    try:
        await webhook_client.post(WEBHOOK_PATH, headers=HEADERS, json={"update_id": 1})
        await asyncio.wait_for(started.wait(), timeout=1)
        assert (
            await webhook_client.post(WEBHOOK_PATH, headers=HEADERS, json={"update_id": 2})
        ).status_code == 200
        response = await webhook_client.post(WEBHOOK_PATH, headers=HEADERS, json={"update_id": 3})
        assert response.status_code == 503
        assert response.headers["Retry-After"] == "1"
        assert 3 not in updates.pending
    finally:
        release.set()
    await asyncio.wait_for(updates.queue.join(), timeout=1)
    assert (
        await webhook_client.post(WEBHOOK_PATH, headers=HEADERS, json={"update_id": 3})
    ).status_code == 200
    await asyncio.wait_for(updates.queue.join(), timeout=1)
    assert processor(updates).await_count == 3


@pytest.mark.parametrize("secret", [None, "wrong"])
async def test_authentication_precedes_parsing(
    secret: str | None, updates: MemoryUpdateQueue, webhook_client: AsyncClient
) -> None:
    headers = {} if secret is None else {WEBHOOK_SECRET_HEADER: secret}
    response = await webhook_client.post(WEBHOOK_PATH, headers=headers, content="invalid-json")
    assert response.status_code == 401
    processor(updates).assert_not_awaited()


@pytest.mark.parametrize("body", [b"invalid-json", b"{}", b"[]", b'{"update_id":"invalid"}'])
async def test_invalid_update_rejected(
    body: bytes, updates: MemoryUpdateQueue, webhook_client: AsyncClient
) -> None:
    response = await webhook_client.post(WEBHOOK_PATH, headers=HEADERS, content=body)
    assert response.status_code == 400
    assert body not in response.content
    processor(updates).assert_not_awaited()


async def test_payload_limit(updates: MemoryUpdateQueue, webhook_client: AsyncClient) -> None:
    response = await webhook_client.post(
        WEBHOOK_PATH, headers=HEADERS, content=b"x" * (MAX_BODY_SIZE + 1)
    )
    assert response.status_code == 413
    processor(updates).assert_not_awaited()


async def test_failure_does_not_stop_consumer(updates: MemoryUpdateQueue) -> None:
    processor(updates).side_effect = [RuntimeError("private payload"), None]
    async with updates.running():
        updates.enqueue(Update(update_id=1))
        await asyncio.wait_for(updates.queue.join(), timeout=1)
        updates.enqueue(Update(update_id=2))
    assert processor(updates).await_count == 2
    assert 1 not in updates.pending
    assert list(updates.recent) == [2]


async def test_processing_timeout_does_not_stop_consumer(updates: MemoryUpdateQueue) -> None:
    async def process(bot: Bot, update: Update) -> None:
        if update.update_id == 1:
            await asyncio.Event().wait()

    processor(updates).side_effect = process
    updates.processing_timeout = 0.01
    async with updates.running():
        updates.enqueue(Update(update_id=1))
        await asyncio.wait_for(updates.queue.join(), timeout=1)
        updates.enqueue(Update(update_id=2))
    assert processor(updates).await_count == 2
    assert list(updates.recent) == [2]


async def test_deduplication_is_bounded_and_not_persistent(updates: MemoryUpdateQueue) -> None:
    async with updates.running():
        for update_id in (1, 2, 3):
            updates.enqueue(Update(update_id=update_id))
            await asyncio.wait_for(updates.queue.join(), timeout=1)
    assert list(updates.recent) == [2, 3]
    new_process = MemoryUpdateQueue(updates.bot, updates.dispatcher)
    async with new_process.running():
        new_process.enqueue(Update(update_id=3))
    assert processor(updates).await_count == 4


async def test_shutdown_drains_and_rejects_new_updates(updates: MemoryUpdateQueue) -> None:
    async with updates.running():
        updates.enqueue(Update(update_id=1))
    processor(updates).assert_awaited_once()
    assert updates.pending == set()
    with pytest.raises(asyncio.QueueFull):
        updates.enqueue(Update(update_id=2))


async def test_health_and_stopping_state(
    updates: MemoryUpdateQueue, webhook_client: AsyncClient
) -> None:
    assert (await webhook_client.get("/healthz")).status_code == 200
    updates.accepting = False
    assert (await webhook_client.get("/healthz")).status_code == 503
    assert (
        await webhook_client.post(WEBHOOK_PATH, headers=HEADERS, json={"update_id": 1})
    ).status_code == 503


@pytest.mark.parametrize("secret", ["", "contains space", "non-ascii-ю", "x" * 257])
def test_webhook_settings_require_valid_secret(secret: str) -> None:
    with pytest.raises(ValidationError):
        Settings(bot_update_mode="webhook", telegram_webhook_secret=secret)


def test_webhook_settings_default_to_polling() -> None:
    assert Settings().bot_update_mode == "polling"
    assert (
        Settings(bot_update_mode="webhook", telegram_webhook_secret=SECRET).telegram_webhook_url
        is None
    )
