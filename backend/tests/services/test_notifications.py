"""Рассылка уведомлений `process_next_notification` и хуки постановки в сценариях.

`process_next_notification` работает в своей сессии на общем соединении теста
(`shared_session_factory`), поэтому данные `db_session` ему видны, а в конце всё откатывается.
Бот — фейк, запоминающий отправки: настоящий aiogram не нужен, но отклонение Telegram —
настоящее (`TelegramForbiddenError`), чтобы путь «адресат заблокировал бота» был честным.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import texts
from app.models import (
    Application,
    Event,
    JobKind,
    JobStatus,
    Notification,
    NotifyKind,
    Trip,
    User,
)
from app.schemas.application import MarksInput
from app.schemas.trip import TripUpdate
from app.services import notifications as notifications_service
from app.services.applications import cancel_my_application, go_solo, set_my_marks
from app.services.audit import SYSTEM
from app.services.jobs import MAX_ATTEMPTS
from app.services.matching import match_application, reconcile_event
from app.services.notifications import enqueue_notification, process_next_notification
from app.services.trips import update_trip
from app.timezones import to_local
from tests.factories import (
    get_location,
    make_application,
    make_event,
    make_membership,
    make_notification,
    make_trip,
    make_user,
)
from tests.helpers.jobs import jobs_of, shared_session_factory
from tests.helpers.metrics import sample, total

BASE = datetime(2026, 11, 12, 5, 5, tzinfo=UTC)
ADMIN_TELEGRAM_ID = 900
SECRET = "+79991234567 Ivan Ivanov"


class BoomError(Exception):
    """Сбой обработки: в `last_error` должно попасть только имя класса, не текст."""


FORBIDDEN = TelegramForbiddenError(
    method=SendMessage(chat_id=1, text="x"),
    message="Forbidden: bot was blocked by the user",
)


class FakeBot:
    """Фейк бота: запоминает отправки; отклоняет их только заданным chat_id.

    `fail_for` — TelegramForbiddenError («заблокировал бота»), не мешает остальным;
    `fail_hard_for` — любой другой сбой, который должен привести к повтору уведомления.
    """

    def __init__(
        self, fail_for: set[int] | None = None, fail_hard_for: set[int] | None = None
    ) -> None:
        self.sent: list[tuple[int, str, str | None]] = []
        self.fail_for = fail_for or set()
        self.fail_hard_for = fail_hard_for or set()

    async def send_message(self, chat_id: int, text: str, *, reply_markup: Any = None) -> object:
        if chat_id in self.fail_hard_for:
            raise BoomError(SECRET)
        if chat_id in self.fail_for:
            raise FORBIDDEN
        url = None
        if reply_markup is not None:
            url = reply_markup.inline_keyboard[0][0].url
        self.sent.append((chat_id, text, url))
        return object()


def sent_by_chat(bot: FakeBot) -> dict[int, tuple[str, str | None]]:
    """Отправки по chat_id: текст и адрес кнопки (ссылка t.me)."""
    return {chat_id: (text, url) for chat_id, text, url in bot.sent}


async def _fresh(session: AsyncSession, notification_id: uuid.UUID) -> Notification:
    stmt = (
        select(Notification)
        .where(Notification.id == notification_id)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one()


async def notifications_of(session: AsyncSession, event_id: uuid.UUID) -> list[Notification]:
    """Уведомления группы, свежие из БД, от старых к новым."""
    stmt = (
        select(Notification)
        .where(Notification.event_id == event_id)
        .order_by(Notification.created_at, Notification.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(stmt)).all())


async def _member(session: AsyncSession, event: Event, telegram_id: int) -> User:
    user = await make_user(session, telegram_id=telegram_id, first_name=f"User{telegram_id}")
    await make_membership(session, event_id=event.id, user_id=user.id)
    return user


async def _member_with_trip(
    session: AsyncSession, event: Event, telegram_id: int, *, with_companion: bool = False
) -> Application:
    """Член группы с заявкой на свой рейс (багаж 0): заготовка для сборки трансферов."""
    user = await _member(session, event, telegram_id)
    trip = await make_trip(session, event_id=event.id, scheduled_arrival=BASE)
    return await make_application(
        session,
        event_id=event.id,
        user_id=user.id,
        trip_id=trip.id,
        baggage_count=0,
        with_companion=with_companion,
    )


async def _pair(session: AsyncSession) -> tuple[Event, Application, Application]:
    """Двое в одном трансфере; уведомления от подбора убраны — тестируются хуки сценариев."""
    admin = await make_user(session, telegram_id=ADMIN_TELEGRAM_ID)
    event = await make_event(session, admin_id=admin.id)
    first = await _member_with_trip(session, event, telegram_id=101)
    second = await _member_with_trip(session, event, telegram_id=102)
    assert await match_application(session, second) is not None
    await session.execute(delete(Notification))
    return event, first, second


# ---------------------------------------------------------------- успешная рассылка


async def test_empty_queue_returns_false(db_session: AsyncSession) -> None:
    assert await process_next_notification(shared_session_factory(db_session), FakeBot()) is False


async def test_sends_to_members_and_to_non_member_admin(db_session: AsyncSession) -> None:
    admin = await make_user(db_session, telegram_id=ADMIN_TELEGRAM_ID)
    event = await make_event(db_session, admin_id=admin.id, title="Конференция")
    await _member(db_session, event, telegram_id=101)
    await _member(db_session, event, telegram_id=102)
    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)
    await db_session.commit()

    bot = FakeBot()
    assert await process_next_notification(shared_session_factory(db_session), bot) is True

    sent = sent_by_chat(bot)
    assert set(sent) == {101, 102, ADMIN_TELEGRAM_ID}
    message = f"{event.title}\n{texts.NOTIFY_TRANSFERS_CHANGED}"
    assert all(text == message for text, _ in sent.values())
    member_urls = [url for chat_id in (101, 102) for url in [sent[chat_id][1]]]
    assert all(
        url is not None and url.endswith(f"startapp=event_{event.id}") for url in member_urls
    )
    admin_url = sent[ADMIN_TELEGRAM_ID][1]
    assert admin_url is not None
    assert admin_url.endswith(f"startapp=admin_{event.id}")
    # успех удаляет строку уведомления
    assert await notifications_of(db_session, event.id) == []


async def test_admin_who_is_member_receives_one_message_with_member_link(
    db_session: AsyncSession,
) -> None:
    admin = await make_user(db_session, telegram_id=ADMIN_TELEGRAM_ID)
    event = await make_event(db_session, admin_id=admin.id)
    await make_membership(db_session, event_id=event.id, user_id=admin.id)
    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)
    await db_session.commit()

    bot = FakeBot()
    assert await process_next_notification(shared_session_factory(db_session), bot) is True

    assert len(bot.sent) == 1  # дедупликация адресатов по id: админ-участник получает одно
    (chat_id, _, url) = bot.sent[0]
    assert chat_id == ADMIN_TELEGRAM_ID
    assert url is not None
    assert url.endswith(f"startapp=event_{event.id}")


async def test_blocked_recipient_does_not_break_the_rest(db_session: AsyncSession) -> None:
    admin = await make_user(db_session, telegram_id=ADMIN_TELEGRAM_ID)
    event = await make_event(db_session, admin_id=admin.id)
    await _member(db_session, event, telegram_id=101)
    await _member(db_session, event, telegram_id=102)
    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)
    await db_session.commit()

    bot = FakeBot(fail_for={102})
    assert await process_next_notification(shared_session_factory(db_session), bot) is True

    assert set(sent_by_chat(bot)) == {101, ADMIN_TELEGRAM_ID}
    assert await notifications_of(db_session, event.id) == []


async def test_trip_changed_of_deleted_trip_is_processed_without_sending(
    db_session: AsyncSession,
) -> None:
    event = await make_event(db_session)
    await enqueue_notification(
        db_session, event_id=event.id, kind=NotifyKind.TRIP_CHANGED, trip_id=uuid.uuid4()
    )
    await db_session.commit()

    bot = FakeBot()
    assert await process_next_notification(shared_session_factory(db_session), bot) is True

    assert bot.sent == []
    assert await notifications_of(db_session, event.id) == []


async def test_trip_changed_message_names_number_and_local_arrival(
    db_session: AsyncSession,
) -> None:
    admin = await make_user(db_session, telegram_id=ADMIN_TELEGRAM_ID)
    event = await make_event(db_session, admin_id=admin.id)
    arrival = datetime(2026, 11, 12, 6, 40, tzinfo=UTC)
    trip = await make_trip(db_session, event_id=event.id, estimated_arrival=arrival)
    await enqueue_notification(
        db_session, event_id=event.id, kind=NotifyKind.TRIP_CHANGED, trip_id=trip.id
    )
    await db_session.commit()

    bot = FakeBot()
    assert await process_next_notification(shared_session_factory(db_session), bot) is True

    airport = await get_location(db_session, "SVO")
    local = to_local(arrival, airport.timezone).strftime("%d.%m %H:%M")
    (chat_id, text, _) = bot.sent[0]
    assert chat_id == ADMIN_TELEGRAM_ID
    assert text == (
        f"{event.title}\n{texts.NOTIFY_TRIP_CHANGED.format(number=trip.number, arrival=local)}"
    )


# ---------------------------------------------------------------- ошибка обработки


async def test_processing_failure_schedules_retry_and_counts_attempt(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    admin = await make_user(db_session, telegram_id=ADMIN_TELEGRAM_ID)
    event = await make_event(db_session, admin_id=admin.id)
    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)
    await db_session.commit()
    retries = sample("ft_notifications_total", kind="transfers_changed", outcome="retry")
    sent = total("ft_notifications_sent_total")

    bot = FakeBot(fail_hard_for={ADMIN_TELEGRAM_ID})
    assert await process_next_notification(shared_session_factory(db_session), bot) is True

    (notification,) = await notifications_of(db_session, event.id)
    assert (notification.status, notification.attempts, notification.last_error) == (
        JobStatus.PENDING,
        1,
        "BoomError",
    )
    delay: object = await db_session.scalar(
        select(Notification.run_after - func.now()).where(Notification.id == notification.id)
    )
    assert isinstance(delay, timedelta)
    assert timedelta(seconds=5) <= delay < timedelta(seconds=10)  # retry_delay(0) = 5 секунд
    assert (
        sample("ft_notifications_total", kind="transfers_changed", outcome="retry") == retries + 1
    )
    assert total("ft_notifications_sent_total") == sent  # неудачная попытка ничего не доставила
    (record,) = [r for r in caplog.records if r.name == notifications_service.__name__]
    assert record.levelno == logging.WARNING
    assert (record.__dict__["kind"], record.__dict__["attempts"]) == ("transfers_changed", 1)
    assert record.__dict__["outcome"] == "retry"
    assert SECRET not in record.getMessage()


async def test_last_failure_marks_notification_failed_and_it_is_not_taken_again(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    admin = await make_user(db_session, telegram_id=ADMIN_TELEGRAM_ID)
    event = await make_event(db_session, admin_id=admin.id)
    notification = await make_notification(db_session, event_id=event.id, attempts=MAX_ATTEMPTS - 1)
    await db_session.commit()
    factory = shared_session_factory(db_session)
    bot = FakeBot(fail_hard_for={ADMIN_TELEGRAM_ID})
    failures = sample("ft_notifications_total", kind="transfers_changed", outcome="failed")

    assert await process_next_notification(factory, bot) is True

    stored = await _fresh(db_session, notification.id)
    assert (stored.status, stored.attempts, stored.last_error) == (
        JobStatus.FAILED,
        MAX_ATTEMPTS,
        "BoomError",
    )
    assert (
        sample("ft_notifications_total", kind="transfers_changed", outcome="failed") == failures + 1
    )
    (record,) = [r for r in caplog.records if r.name == notifications_service.__name__]
    assert record.levelno == logging.ERROR
    # failed не берётся: очередь пуста
    assert await process_next_notification(factory, bot) is False


# ---------------------------------------------------------------- хуки постановки


async def test_go_solo_enqueues_one_pending_transfers_changed(db_session: AsyncSession) -> None:
    event, first, _ = await _pair(db_session)
    first_user = await db_session.get(User, first.user_id)
    assert first_user is not None

    await go_solo(db_session, event, first_user)

    (notification,) = await notifications_of(db_session, event.id)
    assert (notification.kind, notification.status, notification.trip_id) == (
        NotifyKind.TRANSFERS_CHANGED,
        JobStatus.PENDING,
        None,
    )


async def test_cancel_enqueues_one_pending_transfers_changed(db_session: AsyncSession) -> None:
    event, first, _ = await _pair(db_session)
    first_user = await db_session.get(User, first.user_id)
    assert first_user is not None

    await cancel_my_application(db_session, event, first_user)

    (notification,) = await notifications_of(db_session, event.id)
    assert (notification.kind, notification.status) == (
        NotifyKind.TRANSFERS_CHANGED,
        JobStatus.PENDING,
    )


async def test_last_departure_marks_transfer_departed_and_enqueues(
    db_session: AsyncSession,
) -> None:
    event, first, second = await _pair(db_session)
    first_user = await db_session.get(User, first.user_id)
    second_user = await db_session.get(User, second.user_id)
    assert first_user is not None
    assert second_user is not None
    marks = MarksInput(departed=True)

    await set_my_marks(db_session, event, first_user, marks)
    await set_my_marks(db_session, event, second_user, marks)

    # уведомление ровно одно: пока ехал только первый, состав ещё не изменился
    (notification,) = await notifications_of(db_session, event.id)
    assert notification.kind == NotifyKind.TRANSFERS_CHANGED


async def test_reconcile_with_two_changes_enqueues_one_notification(
    db_session: AsyncSession,
) -> None:
    """Несколько постановок одной транзакции пересчёта дают одну рассылку (Review Focus п.2).

    Две пары (вторая собирается после первой, набитой пассажирами, чтобы к ней не
    присоединились); в каждой сдвигаем рейс одного участника за пределы ожидания: два реальных
    выхода `leave_transfer` плюс пересборка — все постановки одной транзакции дедуплицируются
    в одну строку.
    """
    admin = await make_user(db_session, telegram_id=ADMIN_TELEGRAM_ID)
    event = await make_event(db_session, admin_id=admin.id)
    first = await _member_with_trip(db_session, event, 101, with_companion=True)
    second = await _member_with_trip(db_session, event, 102)
    assert await match_application(db_session, second) is not None  # пара first + second: 3 места
    third = await _member_with_trip(db_session, event, 103)
    fourth = await _member_with_trip(db_session, event, 104)
    assert await match_application(db_session, fourth) is not None  # пара third + fourth
    changed = []
    for application in (first, third):
        trip = await db_session.get(Trip, application.trip_id)
        assert trip is not None
        trip.estimated_arrival = BASE + timedelta(hours=3)  # ожидание 15 минут
        changed.append(trip.id)
    await db_session.flush()
    await db_session.execute(delete(Notification))

    await reconcile_event(db_session, event.id, changed_trip_ids=frozenset(changed))

    (notification,) = await notifications_of(db_session, event.id)
    assert notification.kind == NotifyKind.TRANSFERS_CHANGED


async def test_update_trip_with_shifted_arrival_enqueues_trip_changed(
    db_session: AsyncSession,
) -> None:
    admin = await make_user(db_session)
    event = await make_event(db_session, admin_id=admin.id)
    trip = await make_trip(db_session, event_id=event.id)

    await update_trip(
        db_session, trip, TripUpdate(estimated_arrival=datetime(2026, 11, 12, 9, 15)), SYSTEM
    )

    (notification,) = await notifications_of(db_session, event.id)
    assert (notification.kind, notification.status, notification.trip_id) == (
        NotifyKind.TRIP_CHANGED,
        JobStatus.PENDING,
        trip.id,
    )
    # в той же транзакции ставится и задание пересчёта трансферов
    (job,) = await jobs_of(db_session, event.id)
    assert (job.kind, job.status) == (JobKind.RECONCILE_TRIP, JobStatus.PENDING)


async def test_update_trip_without_arrival_change_enqueues_nothing(
    db_session: AsyncSession,
) -> None:
    admin = await make_user(db_session)
    event = await make_event(db_session, admin_id=admin.id)
    trip = await make_trip(db_session, event_id=event.id)

    await update_trip(db_session, trip, TripUpdate(number=f"  {trip.number.lower()} "), SYSTEM)

    assert await notifications_of(db_session, event.id) == []
