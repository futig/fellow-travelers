"""Воркер фоновых заданий, уведомлений и правила хранения: цикл опроса (`python -m app.worker`)."""

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable

from aiogram import Bot
from aiogram.utils.token import TokenValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot.sender import build_bot
from app.db import get_session_factory
from app.observability import metrics
from app.providers import TripProvider
from app.services.jobs import observe_queue, process_next
from app.services.notifications import has_pending_notification, process_next_notification
from app.services.retention import delete_expired_events
from app.services.trips_provider import get_provider, poll_due_trips

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 2.0
# скан «кто созрел для опроса» раз в полминуты: сами рейсы опрашиваются по своим интервалам
# (`poll_after`), скан только находит дью-рейсы, поэтому чаще него не нужно
PROVIDER_SCAN_INTERVAL_SECONDS = 30.0
# удаление по правилу хранения (M-06) — раз в час: группы удаляются с недельным запасом
# времени, часовая гранулярность достаточна, чаще гонять DELETE незачем
RETENTION_SCAN_INTERVAL_SECONDS = 3600.0


async def _drain_notifications(
    session_factory: async_sessionmaker[AsyncSession], stop: asyncio.Event, bot: Bot | None
) -> Bot | None:
    """Разбирает очередь уведомлений; возвращает Bot, возможно, только что построенный.

    Bot строится лениво и один раз: пока уведомлений нет, aiogram-Bot не нужен, и тесты/стенды
    без токена не должны его собирать — очередь сначала проверяется дешёвым SELECT
    (`has_pending_notification`). Ошибка этапа (БД отвалилась именно здесь) пишется в лог
    на WARNING и дренаж пропускается: сбой БД этого опроса уже записан на ERROR в
    `observe_queue`/`process_next`, а ERROR на каждый опрос сделал бы алерт по логам шумным.
    """
    try:
        if stop.is_set() or not await has_pending_notification(session_factory):
            return bot
    except Exception:
        logger.warning("Не удалось проверить очередь уведомлений", exc_info=True)
        return bot
    if bot is None:
        bot = build_bot()
    while not stop.is_set():
        try:
            more = await process_next_notification(session_factory, bot)
        except Exception:
            logger.warning("Ошибка дренажа уведомлений, повтор после паузы", exc_info=True)
            return bot
        if not more:
            break
    return bot


async def _delete_expired(session_factory: async_sessionmaker[AsyncSession]) -> int:
    """Удаляет группы с истёкшим сроком хранения в своей транзакции; возвращает их число.

    Commit здесь, а не в `delete_expired_events`: сервис без транзакционных эффектов
    переиспользуем (тесты зовут его в чужой транзакции), транзакцией распоряжается цикл.
    Пустой транзакции тоже `commit` (а не `rollback`): возвращать нечего, код не ветвится,
    и сессия закрывается с завершённой транзакцией при любом результате скана.
    """
    async with session_factory() as session:
        deleted = await delete_expired_events(session)
        await session.commit()
    return deleted


async def run(
    stop: asyncio.Event,
    *,
    poll_interval: float = POLL_INTERVAL_SECONDS,
    notify_bot: Bot | None = None,
    provider_factory: Callable[[], TripProvider | None] = get_provider,
) -> None:
    """Выполняет готовые задания и рассылает готовые уведомления, пока `stop` не выставлен.

    Каждый опрос начинается со снимка очереди: gauge'и глубины и возраста старейшего задания,
    затем `ft_worker_last_poll_timestamp_seconds` (по нему healthcheck судит, что цикл жив и
    видит БД). За один опрос берёт задания одно за другим, пока очередь не опустеет, затем
    так же дренит уведомления (своя таблица `notifications`; готовый Bot можно передать в
    `notify_bot`, иначе он строится при первой непустой очереди). После очередей, не чаще
    `PROVIDER_SCAN_INTERVAL_SECONDS`, опрашивает у поставщика дью-рейсы: фабрика поставщика
    вызывается один раз при старте — `None` (ключ `YANDEX_RASP_API_KEY` не задан) и опрос
    рейсов выключен совсем.
    После очередей и рейсов, не чаще `RETENTION_SCAN_INTERVAL_SECONDS`, удаляет группы с
    истёкшим сроком хранения (M-06). Задание или уведомление, взятые до `stop`, доводятся до
    конца: останавливается только сам цикл. Любая ошибка цикла (БД недоступна, таблицы ещё
    нет — миграции в проде делает `api`, а воркер может стартовать раньше; недоступность
    конкретных рейсов внутри `poll_due_trips` уже обработана там) пишется в лог, после паузы
    цикл продолжается — сбой скана рейсов не мешает дренажу очередей, он идёт после них.
    Сбой скана хранения изолирован на WARNING и не мешает ни остальным этапам этого тика
    (очереди к нему уже обработаны), ни следующему тику: ERROR при недоступности БД и так
    пишет сам цикл, дублировать его на каждом часовом скане незачем.

    Невалидный `BOT_TOKEN` — ошибка конфигурации, а не сбой БД: воркер один раз пишет
    WARNING, отключает рассылку уведомлений до перезапуска и продолжает задания, опрос
    рейсов и удаление по правилу хранения. Иначе на каждом двухсекундном тике был бы
    ERROR с traceback, а уведомления всё равно не доставились бы.
    """
    session_factory = get_session_factory()
    bot = notify_bot
    notifications_disabled = False
    provider = provider_factory()
    next_provider_scan = time.monotonic()
    next_retention_scan = time.monotonic()
    while not stop.is_set():
        try:
            await observe_queue(session_factory)
            metrics.worker_last_poll_timestamp_seconds.set(time.time())
            while not stop.is_set() and await process_next(session_factory) is not None:
                pass
            if not notifications_disabled:
                try:
                    bot = await _drain_notifications(session_factory, stop, bot)
                except TokenValidationError:
                    notifications_disabled = True
                    logger.warning(
                        "BOT_TOKEN не соответствует формату Telegram: рассылка уведомлений "
                        "отключена до перезапуска воркера"
                    )
            if provider is not None and time.monotonic() >= next_provider_scan:
                # пауза выставляется до скана: упавший (БД недоступна) повторится на следующем
                # тике цикла, как и остальной цикл, а не на каждом тике полминутной паузы
                next_provider_scan = time.monotonic() + PROVIDER_SCAN_INTERVAL_SECONDS
                polled = await poll_due_trips(session_factory, provider)
                if polled:
                    logger.info("Опрошено рейсов у поставщика: %d", polled)
            if time.monotonic() >= next_retention_scan:
                next_retention_scan = time.monotonic() + RETENTION_SCAN_INTERVAL_SECONDS
                try:
                    deleted = await _delete_expired(session_factory)
                except Exception:
                    logger.warning("Скан удаления по правилу хранения не выполнен", exc_info=True)
                else:
                    if deleted:
                        metrics.events_deleted_total.inc(deleted)
                        logger.info("Удалено групп по правилу хранения: %d", deleted)
        except Exception:
            logger.exception("Ошибка цикла воркера, повтор после паузы")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=poll_interval)
