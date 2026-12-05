"""Правило хранения данных (M-06): группа целиком удаляется через неделю после отъезда.

Если отъездов в группе не было ни у кого, неделя отсчитывается от конца события (`ends_on`).
Удаляется сама группа со всем содержимым — участия, заявки, трансферы, рейсы, история,
задания и уведомления уходят каскадом (`ondelete=CASCADE` уже настроен в моделях); профили
и телефоны пользователей не трогаются. После удаления старые коды приглашений дают
`INVITE_NOT_FOUND`, а эндпоинты группы — 404: существование группы не раскрывается.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Application, Event

RETENTION_AFTER = timedelta(days=7)


def _expired(now: datetime) -> ColumnElement[bool]:
    """Критерий «срок хранения истёк»: от старого отъезда или, без отъездов, от `ends_on`.

    Наличие отъезда приоритетно: если в группе есть хоть один `departed_at`, правило
    `ends_on` не применяется, даже когда событие давно кончилось — хранение отсчитывается
    от фактического последнего отъезда. Отменённые заявки (`cancelled`) без `departed_at`
    отъездом не считаются, для них группа живёт по `ends_on`.
    """
    has_departures = (
        select(Application.id)
        .where(Application.event_id == Event.id, Application.departed_at.is_not(None))
        .exists()
    )
    last_departure = (
        select(func.max(Application.departed_at)).where(Application.event_id == Event.id)
    ).scalar_subquery()
    return or_(
        and_(has_departures, last_departure < now - RETENTION_AFTER),
        and_(~has_departures, Event.ends_on < now.date() - RETENTION_AFTER),
    )


async def delete_expired_events(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Удаляет группы с истёкшим сроком хранения и возвращает их число.

    Один `DELETE ... RETURNING id`: критерий и удаление в одном запросе, между проверкой и
    удалением никто не вклинится. Commit не делается — только `execute`: транзакцию коммитит
    вызывающий (цикл воркера), поэтому сервис можно вызвать и в чужой транзакции (тесты).

    `now` по умолчанию `datetime.now(UTC)`; оба порога (момент для отъездов и дата для
    `ends_on`) считаются от него и передаются параметрами запроса, а не вычисляются `now()`
    БД — поведение детерминировано и проверяемо в тестах.
    """
    moment = datetime.now(UTC) if now is None else now
    stmt = delete(Event).where(_expired(moment)).returning(Event.id)
    deleted = (await session.execute(stmt)).scalars().all()
    return len(deleted)
