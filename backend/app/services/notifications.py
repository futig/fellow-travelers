"""Очередь уведомлений `notifications`: постановка в транзакциях правок и рассылка через бота.

Ставится (`enqueue_notification`) в тех же транзакциях, которые меняют состав трансферов,
рейсы или точки группы: откатилась правка — нет и уведомления, прошёл commit — воркер
разошлёт его (`process_next_notification`). Ждёт в статусе `pending` с паузой `run_after`
после неудачи, как задание в `services.jobs`; отличия — свой ключ дедупликации с `trip_id`
и адресаты, поэтому отдельная таблица. `services.matching` импортирует этот модуль, а
`services.jobs`, который импортирует `matching`, отсюда не импортируется — иначе круг:
повторы берутся из него лениво, внутри функций, как и aiogram (API-процесс не должен
тянуть бота при импорте этого модуля).
"""

import logging
import time
import uuid
from typing import Any, Protocol

from sqlalchemy import DateTime, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import joinedload

from app.bot import texts
from app.models import Event, JobStatus, Membership, Notification, NotifyKind, Trip, User
from app.observability import metrics
from app.timezones import to_local

logger = logging.getLogger(__name__)

_LAST_ERROR_LENGTH = 128

# id уведомления -> момент (time.monotonic()), до которого воркер его не берёт: память
# процесса, пережить рестарт не должна — после рестарта уведомление просто берётся снова
_paused_until: dict[uuid.UUID, float] = {}


def _paused(notification_id: uuid.UUID) -> bool:
    """На паузе ли уведомление после двойного сбоя — упали и рассылка, и запись ошибки."""
    deadline = _paused_until.get(notification_id)
    if deadline is None:
        return False
    if time.monotonic() < deadline:
        return True
    del _paused_until[notification_id]
    return False


class Notifier(Protocol):
    """Часть aiogram-бота, которой достаточно рассылке; в тестах — фейк с тем же методом."""

    async def send_message(
        self, chat_id: int, text: str, *, reply_markup: Any = None
    ) -> object: ...


async def enqueue_notification(
    session: AsyncSession,
    *,
    event_id: uuid.UUID,
    kind: NotifyKind,
    trip_id: uuid.UUID | None = None,
) -> None:
    """Ставит уведомление в транзакции правки; без flush и commit.

    Вызывать в транзакции сценария: откатилась правка — уведомление исчезло вместе с ней,
    прошёл commit — воркер его разошлёт. Ожидающее уведомление на тройку «группа, вид,
    рейс» одно — частичный уникальный индекс с NULLS NOT DISTINCT: серия изменений в одной
    транзакции даёт одну рассылку, а `trip_changed` разных рейсов не склеивается. Вставка —
    DO NOTHING: существующее `pending` уже покрывает новое изменение, а уведомление в статусе
    `failed` новому не мешает.
    """
    await session.execute(
        insert(Notification)
        .values(event_id=event_id, kind=kind, trip_id=trip_id)
        .on_conflict_do_nothing(
            index_elements=[Notification.event_id, Notification.kind, Notification.trip_id],
            # литерал, а не параметр: по параметру Postgres не подберёт частичный индекс
            index_where=text(f"status = '{JobStatus.PENDING.value}'"),
        )
    )


async def has_pending_notification(session_factory: async_sessionmaker[AsyncSession]) -> bool:
    """Есть ли уведомление, готовое к отправке; один дешёвый запрос.

    Цикл воркера зовёт его каждый опрос, чтобы не собирать aiogram-Bot, пока очередь пуста:
    тесты и стенды без токена бота не должны за неё платить.
    """
    async with session_factory() as session:
        found = await session.scalar(
            select(Notification.id)
            .where(
                Notification.status == JobStatus.PENDING,
                Notification.run_after <= func.now(),
            )
            .limit(1)
        )
    return found is not None


async def _compose_message(session: AsyncSession, notification: Notification) -> str | None:
    """Текст сообщения: название группы и текст по виду; None — рейс удалён, слать нечего.

    Рейс уведомления `trip_changed` мог быть удалён, пока строка ждала очереди: времени у
    него больше нет, и уведомление выполняется без отправки. Обе точки нужны для местного
    времени отправления и прибытия.
    """
    event = (
        await session.execute(select(Event).where(Event.id == notification.event_id))
    ).scalar_one()
    body: str
    if notification.kind == NotifyKind.TRIP_CHANGED:
        trip = (
            await session.execute(
                select(Trip)
                .where(Trip.id == notification.trip_id)
                .options(
                    joinedload(Trip.departure_location),
                    joinedload(Trip.arrival_location),
                )
            )
        ).scalar_one_or_none()
        if trip is None:
            return None
        departure = to_local(trip.scheduled_departure, trip.departure_location.timezone).strftime(
            "%d.%m %H:%M"
        )
        arrival = to_local(trip.effective_arrival, trip.arrival_location.timezone).strftime(
            "%d.%m %H:%M"
        )
        body = texts.NOTIFY_TRIP_CHANGED.format(
            number=trip.number,
            departure=departure,
            arrival=arrival,
        )
    elif notification.kind == NotifyKind.TRANSFERS_CHANGED:
        body = texts.NOTIFY_TRANSFERS_CHANGED
    else:
        body = texts.NOTIFY_EVENT_POINTS_CHANGED
    return f"{event.title}\n{body}"


async def _send_notification(
    session: AsyncSession, notification: Notification, bot: Notifier, message: str
) -> int:
    """Рассылает сообщение всем адресатам; возвращает число доставленных сообщений.

    Адресаты — все члены группы и админ: админ-участник получает одно сообщение с кнопкой
    участника, админ вне состава — копию с кнопкой управления. Telegram, отклонивший отправку
    конкретному адресату («заблокировал бота»), не мешает остальным. В логах нет персональных
    данных: ни chat_id, ни имён — только имена классов исключений.
    """
    event = (
        await session.execute(select(Event).where(Event.id == notification.event_id))
    ).scalar_one()
    members: dict[uuid.UUID, User] = {
        user.id: user
        for user in (
            await session.scalars(
                select(User)
                .join(Membership, Membership.user_id == User.id)
                .where(Membership.event_id == event.id)
                .order_by(User.telegram_id)
            )
        ).all()
    }
    admin = (await session.execute(select(User).where(User.id == event.admin_id))).scalar_one()
    recipients: dict[uuid.UUID, User] = dict(members)
    if admin.id not in recipients:
        recipients[admin.id] = admin

    # ленивый импорт: aiogram не должен тянуться в API-процесс при импорте этого модуля
    from aiogram.exceptions import TelegramAPIError
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    from app.bot import keyboards

    sent = 0
    for user in recipients.values():
        is_member = user.id in members
        markup = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=texts.NOTIFY_OPEN_TRIP_BUTTON
                        if is_member
                        else texts.NOTIFY_OPEN_ADMIN_BUTTON,
                        url=keyboards.mini_app_link(
                            f"event_{event.id}" if is_member else f"admin_{event.id}"
                        ),
                    )
                ]
            ]
        )
        try:
            await bot.send_message(chat_id=user.telegram_id, text=message, reply_markup=markup)
        except TelegramAPIError:
            logger.warning("Уведомление не доставлено: Telegram отклонил отправку", exc_info=True)
            continue
        sent += 1
    return sent


async def process_next_notification(
    session_factory: async_sessionmaker[AsyncSession], bot: Notifier
) -> bool | None:
    """Забирает одно готовое уведомление и рассылает его; True — есть ещё работа.

    Готовое — `pending` с `run_after <= now()`; блокируется `FOR UPDATE SKIP LOCKED`, поэтому
    несколько воркеров делят очередь, не ожидая друг друга. Успех удаляет строку в той же
    транзакции (повторная доставка ничего не меняет), пустая очередь — False. Уведомление
    `trip_changed` с удалённым рейсом выполняется без отправки. Любая ошибка обработки,
    кроме отклонённых Telegram'ом отправок конкретным адресатам, откатывает рассылку и
    учитывается как в `services.jobs`: `attempts` растёт, `run_after` сдвигается на
    `retry_delay`, после `MAX_ATTEMPTS` попыток статус `failed`; запись ошибки идёт отдельной
    короткой транзакцией, при её сбое возвращается None — цикл прерывает дренаж.
    """
    from app.services.jobs import JobOutcome

    async with session_factory() as session:
        notification = (
            await session.execute(
                select(Notification)
                .where(
                    Notification.status == JobStatus.PENDING,
                    Notification.run_after <= func.now(),
                )
                .order_by(Notification.run_after, Notification.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).scalar_one_or_none()
        if notification is None:
            return False
        if _paused(notification.id):
            return None
        notification_id = notification.id
        kind = notification.kind.value
        attempts = notification.attempts
        sent = 0
        try:
            message = await _compose_message(session, notification)
            if message is not None:
                sent = await _send_notification(session, notification, bot, message)
        except Exception as exc:
            exc_to_register = exc
        else:
            await session.execute(delete(Notification).where(Notification.id == notification_id))
            await session.commit()
            metrics.notifications_total.labels(kind, JobOutcome.DONE.value).inc()
            if sent:
                metrics.notifications_sent_total.labels(kind).inc(sent)
            logger.info(
                "Уведомление обработано: доставлено сообщений %d",
                sent,
                extra={"kind": kind},
            )
            return True
    # сессия с рассылкой закрыта: строка уведомления отпущена, регистрация не заблокируется на ней
    return await _register_failure(
        session_factory,
        notification_id=notification_id,
        kind=kind,
        attempts=attempts,
        exc=exc_to_register,
    )


async def _register_failure(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    notification_id: uuid.UUID,
    kind: str,
    attempts: int,
    exc: Exception,
) -> bool | None:
    """Учитывает неудачную попытку: счётчик, пауза до повтора или `failed`; лог и commit.

    По образцу `_register_failure` в `services.jobs`: отдельная короткая транзакция на новой
    сессии, чтобы возможная порча сессии с рассылкой учёту не мешала. Если не удалась и
    запись ошибки, счётчик и пауза в БД не записаны — остаётся пауза в памяти воркера
    (`_paused`), а `None` просит цикл прервать дренаж уведомлений. В `last_error` только имя
    класса исключения: его текст может содержать персональные данные.
    """
    from app.services.jobs import MAX_ATTEMPTS, JobOutcome, retry_delay

    attempts += 1
    values: dict[str, object] = {
        "attempts": attempts,
        "last_error": type(exc).__name__[:_LAST_ERROR_LENGTH],
    }
    outcome = JobOutcome.FAILED if attempts >= MAX_ATTEMPTS else JobOutcome.RETRY
    if outcome == JobOutcome.FAILED:
        values["status"] = JobStatus.FAILED
    else:
        # clock_timestamp(), а не now(): пауза считается от момента записи ошибки, а не от
        # начала транзакции регистрации, которая стартует позже самой ошибки
        values["run_after"] = func.clock_timestamp(type_=DateTime(timezone=True)) + retry_delay(
            attempts - 1
        )
    try:
        async with session_factory() as session:
            await session.execute(
                update(Notification).where(Notification.id == notification_id).values(**values)
            )
            await session.commit()
    except Exception as register_exc:
        # двойной сбой: упали и рассылка, и запись ошибки. В БД ничего не изменилось, поэтому
        # пауза до повтора держится в памяти процесса (пережить рестарт воркера она не должна)
        _paused_until[notification_id] = time.monotonic() + retry_delay(0).total_seconds()
        logger.error(
            "Не удалось записать ошибку уведомления (%s): пауза до повтора без записи в БД",
            type(register_exc).__name__,
            extra={"kind": kind, "attempts": attempts},
            exc_info=exc,
        )
        return None
    metrics.notifications_total.labels(kind, outcome.value).inc()
    extra = {"kind": kind, "outcome": outcome.value, "attempts": attempts}
    if outcome == JobOutcome.FAILED:
        logger.error("Уведомление не разослано, повторов больше нет", extra=extra, exc_info=exc)
    else:
        logger.warning("Уведомление не разослано, будет повтор", extra=extra, exc_info=exc)
    return True
