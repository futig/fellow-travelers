"""Webhook одного экземпляра бота: ограниченная очередь и дедупликация только в RAM."""

import asyncio
import logging
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from secrets import compare_digest

from aiogram import Bot, Dispatcher
from aiogram.types import Update
from fastapi import FastAPI, Request, Response
from pydantic import ValidationError

WEBHOOK_PATH = "/api/telegram/webhook"
WEBHOOK_SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
MAX_BODY_SIZE = 1024 * 1024
logger = logging.getLogger(__name__)


class MemoryUpdateQueue:
    def __init__(
        self,
        bot: Bot,
        dispatcher: Dispatcher,
        *,
        capacity: int = 1000,
        recent_limit: int = 10000,
        processing_timeout: float = 60,
    ) -> None:
        self.bot = bot
        self.dispatcher = dispatcher
        self.queue: asyncio.Queue[Update] = asyncio.Queue(maxsize=capacity)
        self.pending: set[int] = set()
        self.recent: OrderedDict[int, None] = OrderedDict()
        self.recent_limit = recent_limit
        self.processing_timeout = processing_timeout
        self.accepting = False

    def enqueue(self, update: Update) -> None:
        # Нет await между проверкой и put_nowait: два HTTP-запроса не добавят один ID дважды.
        if not self.accepting:
            raise asyncio.QueueFull
        if update.update_id in self.pending or update.update_id in self.recent:
            return
        self.queue.put_nowait(update)
        self.pending.add(update.update_id)

    async def consume(self) -> None:
        while True:
            update = await self.queue.get()
            try:
                async with asyncio.timeout(self.processing_timeout):
                    await self.dispatcher.feed_update(self.bot, update)
            except Exception:
                # HTTP уже подтверждён: ошибка обработки означает допустимую потерю события.
                # Не логируем Update, секреты и текст исключения.
                logger.exception("Не удалось обработать событие webhook")
            else:
                self.recent[update.update_id] = None
                while len(self.recent) > self.recent_limit:
                    self.recent.popitem(last=False)
            finally:
                self.pending.discard(update.update_id)
                self.queue.task_done()

    @asynccontextmanager
    async def running(self, *, shutdown_timeout: float = 45) -> AsyncIterator[None]:
        task = asyncio.create_task(self.consume(), name="telegram-webhook-consumer")
        self.accepting = True
        try:
            yield
        finally:
            self.accepting = False
            try:
                await asyncio.wait_for(self.queue.join(), timeout=shutdown_timeout)
            except TimeoutError:
                logger.warning("Остановка бота: необработанные события webhook будут потеряны")
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


def create_webhook_app(
    bot: Bot,
    dispatcher: Dispatcher,
    secret: str,
    *,
    queue: MemoryUpdateQueue | None = None,
) -> FastAPI:
    if not secret:
        raise ValueError("Webhook secret is required")
    updates = queue if queue is not None else MemoryUpdateQueue(bot, dispatcher)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await dispatcher.emit_startup(bot=bot)
        try:
            async with updates.running():
                yield
        finally:
            await dispatcher.emit_shutdown(bot=bot)

    app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)

    @app.get("/healthz")
    async def healthz() -> Response:
        return Response(status_code=200 if updates.accepting else 503)

    @app.post(WEBHOOK_PATH)
    async def webhook(request: Request) -> Response:
        provided = request.headers.get(WEBHOOK_SECRET_HEADER, "")
        if not compare_digest(provided.encode(), secret.encode()):
            return Response(status_code=401)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_BODY_SIZE:
                return Response(status_code=413)
        try:
            update = Update.model_validate_json(body, context={"bot": bot})
        except ValidationError:
            return Response(status_code=400)
        try:
            updates.enqueue(update)
        except asyncio.QueueFull:
            # Не подтверждаем то, что не приняли: Telegram сможет доставить событие повторно.
            return Response(status_code=503, headers={"Retry-After": "1"})
        return Response(status_code=200)

    return app
