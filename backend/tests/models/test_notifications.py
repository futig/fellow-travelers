"""Таблица notifications: значения по умолчанию, CHECK, trip_id без FK, дедупликация, миграция 0005.

Дедупликация — частичный уникальный индекс с NULLS NOT DISTINCT: серия изменений одной
транзакции даёт одну pending-строку (Review Focus п.2), а `trip_changed` разных рейсов и
без рейса не склеиваются.
"""

import asyncio
import uuid

import pytest
from alembic import command
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.models import JobStatus, Notification, NotifyKind
from app.services.notifications import enqueue_notification
from tests.db import alembic_config, migrate_from_scratch
from tests.factories import make_event, make_notification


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


async def test_defaults(db_session: AsyncSession) -> None:
    event = await make_event(db_session)

    notification = await _fresh(
        db_session, (await make_notification(db_session, event_id=event.id)).id
    )

    assert notification.kind == NotifyKind.TRANSFERS_CHANGED
    assert notification.status == JobStatus.PENDING
    assert notification.attempts == 0
    assert notification.trip_id is None
    assert notification.last_error is None
    now = await db_session.scalar(text("SELECT now()"))
    assert notification.run_after == notification.created_at == now


async def test_trip_id_has_no_foreign_key(db_session: AsyncSession) -> None:
    # уведомление переживает удаление рейса, как задание в background_jobs
    notification = await make_notification(db_session, trip_id=uuid.uuid4())

    assert (await _fresh(db_session, notification.id)).trip_id == notification.trip_id


@pytest.mark.parametrize(
    ("column", "value", "constraint"),
    [
        ("status", "running", "ck_notifications_job_status"),
        ("kind", "trip_delayed", "ck_notifications_notify_kind"),
    ],
)
async def test_unknown_status_and_kind_are_rejected(
    db_session: AsyncSession, column: str, value: str, constraint: str
) -> None:
    notification = await make_notification(db_session)

    with pytest.raises(IntegrityError, match=constraint):
        await db_session.execute(
            text(f"UPDATE notifications SET {column} = :value WHERE id = :id"),
            {"value": value, "id": notification.id},
        )


async def test_pending_run_after_index_is_partial(db_session: AsyncSession) -> None:
    definition = await db_session.scalar(
        text(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_notifications_pending_run_after'"
        )
    )

    assert definition is not None
    assert "WHERE" in definition
    assert "'pending'" in definition


async def test_pending_unique_index_is_nulls_not_distinct(db_session: AsyncSession) -> None:
    flag = await db_session.scalar(
        text(
            "SELECT indnullsnotdistinct FROM pg_index"
            " WHERE indexrelid = 'uq_notifications_pending'::regclass"
        )
    )

    assert flag is True


# ---------------------------------------------------------------- дедупликация


async def test_two_enqueues_of_one_transaction_merge_into_one_row(
    db_session: AsyncSession,
) -> None:
    event = await make_event(db_session)

    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)
    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)

    assert len(await notifications_of(db_session, event.id)) == 1


async def test_trip_changed_of_different_trips_and_without_one_stays_separate(
    db_session: AsyncSession,
) -> None:
    event = await make_event(db_session)

    await enqueue_notification(
        db_session, event_id=event.id, kind=NotifyKind.TRIP_CHANGED, trip_id=uuid.uuid4()
    )
    await enqueue_notification(
        db_session, event_id=event.id, kind=NotifyKind.TRIP_CHANGED, trip_id=uuid.uuid4()
    )
    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRIP_CHANGED)

    rows = await notifications_of(db_session, event.id)
    assert len(rows) == 3  # NULLS NOT DISTINCT: уведомления без trip_id тоже не склеиваются


async def test_same_key_but_different_kinds_stay_separate(db_session: AsyncSession) -> None:
    event = await make_event(db_session)

    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRIP_CHANGED)
    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.EVENT_POINTS_CHANGED)

    assert len(await notifications_of(db_session, event.id)) == 2


async def test_pending_dedups_across_transactions(db_session: AsyncSession) -> None:
    event = await make_event(db_session)
    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)
    await db_session.commit()

    # правка следующей транзакции сливается с ещё не разосланным уведомлением
    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)
    assert len(await notifications_of(db_session, event.id)) == 1

    await db_session.execute(update(Notification).values(status=JobStatus.FAILED, attempts=8))
    await db_session.commit()
    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)

    statuses = sorted(row.status for row in await notifications_of(db_session, event.id))
    assert statuses == [JobStatus.FAILED, JobStatus.PENDING]


async def test_failed_notification_does_not_block_a_new_pending_one(
    db_session: AsyncSession,
) -> None:
    event = await make_event(db_session)
    await make_notification(db_session, event_id=event.id, status=JobStatus.FAILED, attempts=8)

    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)
    await enqueue_notification(db_session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)

    statuses = sorted(row.status for row in await notifications_of(db_session, event.id))
    assert statuses == [JobStatus.FAILED, JobStatus.PENDING]


async def test_database_forbids_two_pending_notifications_of_one_key(
    db_session: AsyncSession,
) -> None:
    notification = await make_notification(db_session)

    with pytest.raises(IntegrityError, match="uq_notifications_pending"):
        async with db_session.begin_nested():
            await make_notification(db_session, event_id=notification.event_id)


# ---------------------------------------------------------------- миграция 0005


async def test_notifications_downgrade_drops_table_then_upgrade(
    db_engine: AsyncEngine, migrated_database: str
) -> None:
    try:
        # When: откат 0005 -> 0004
        await asyncio.to_thread(command.downgrade, alembic_config(), "0004")
        await db_engine.dispose()

        # Then: таблицы нет
        async with db_engine.connect() as connection:
            exists = await connection.scalar(text("SELECT to_regclass('notifications')"))
        assert exists is None

        # When: снова upgrade head — Then: таблица на месте
        await asyncio.to_thread(command.upgrade, alembic_config(), "head")
        await db_engine.dispose()
        async with db_engine.connect() as connection:
            exists = await connection.scalar(text("SELECT to_regclass('notifications')"))
        assert exists is not None
    finally:
        # схему возвращаем в исходное состояние: остальные тесты идут на head
        await asyncio.to_thread(migrate_from_scratch, migrated_database)
        await db_engine.dispose()
