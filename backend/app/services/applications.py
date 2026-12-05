import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.errors import AppError, ErrorCode
from app.matching import MatchCandidate, is_compatible
from app.models import (
    ActorKind,
    Application,
    ApplicationStatus,
    AuditAction,
    AuditReason,
    Event,
    NotifyKind,
    Transfer,
    TransferStatus,
    Trip,
    User,
)
from app.observability.metrics import MatchTrigger
from app.schemas.application import ApplicationInput, MarksInput
from app.services.access import is_member
from app.services.audit import Actor, record
from app.services.matching import (
    all_departed,
    fill_event,
    leave_transfer,
    lock_event,
    mark_transfer_departed,
    match_application,
)
from app.services.notifications import enqueue_notification

_FOREIGN_KEY_VIOLATION = "23503"

TRIP_NOT_FOUND = "Рейс не найден"

WITH_TRIP = (
    selectinload(Application.trip).selectinload(Trip.departure_location),
    selectinload(Application.trip).selectinload(Trip.arrival_location),
)

# поля заявки, чьи изменения при повторном PUT попадают в `application_updated.changed_fields`
_TRACKED_FIELDS = ("with_companion", "baggage_count", "max_wait_minutes", "trip_id", "status")


def _not_found() -> AppError:
    return AppError(ErrorCode.NOT_FOUND, "Заявка не найдена", 404)


def _already_departed() -> AppError:
    return AppError(ErrorCode.ALREADY_DEPARTED, "Вы уже уехали — изменить поездку нельзя", 409)


def _trip_error() -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        "Проверьте введённые данные",
        422,
        {"fields": {"trip_id": TRIP_NOT_FOUND}},
    )


def _participant(user: User) -> Actor:
    return Actor(ActorKind.PARTICIPANT, user.id)


def _change_status(
    session: AsyncSession,
    application: Application,
    new_status: ApplicationStatus,
    *,
    actor: Actor,
    reason: AuditReason,
) -> None:
    """Меняет статус заявки вне трансфера и пишет `status_changed`; commit за сценарием."""
    old_status = application.status
    application.status = new_status
    record(
        session,
        event_id=application.event_id,
        action=AuditAction.STATUS_CHANGED,
        actor=actor,
        reason=reason,
        application=application,
        details={"from_status": old_status.value, "to_status": new_status.value},
    )


async def _require_member(session: AsyncSession, event: Event, user: User) -> None:
    if not await is_member(session, event.id, user.id):
        raise AppError(
            ErrorCode.FORBIDDEN, "Чтобы подать заявку, вступите в группу по приглашению", 403
        )


async def find_application(
    session: AsyncSession, event_id: uuid.UUID, user_id: uuid.UUID
) -> Application | None:
    """Заявка пользователя в группе, свежая из БД, с рейсом и его локациями."""
    stmt = (
        select(Application)
        .where(Application.event_id == event_id, Application.user_id == user_id)
        .options(*WITH_TRIP)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_my_application(session: AsyncSession, event: Event, user: User) -> Application:
    application = await find_application(session, event.id, user.id)
    if application is None:
        raise _not_found()
    return application


async def _locked_application(session: AsyncSession, event: Event, user: User) -> Application:
    """Для действий над заявкой: участие, затем блокировка группы, затем свежая заявка."""
    await _require_member(session, event, user)
    await lock_event(session, event.id)
    return await get_my_application(session, event, user)


async def _finish(session: AsyncSession, event: Event, user: User) -> Application:
    """Коммит сценария и свежая заявка: ответ отражает состояние после подбора."""
    await session.commit()
    return await get_my_application(session, event, user)


async def _check_trip(session: AsyncSession, event: Event, trip_id: uuid.UUID) -> None:
    found = await session.scalar(
        select(Trip.id).where(Trip.id == trip_id, Trip.event_id == event.id)
    )
    if found is None:
        raise _trip_error()


def _stored_candidate(application: Application, trip: Trip) -> MatchCandidate:
    """Кандидат заявки из её сохранённых полей и рейса — как приватный `_candidate` подбора."""
    return MatchCandidate(
        id=application.id,
        arrival_location_id=trip.arrival_location_id,
        arrival_at=trip.effective_arrival,
        passengers=2 if application.with_companion else 1,
        baggage=application.baggage_count,
        max_wait=timedelta(minutes=application.max_wait_minutes),
    )


def _input_candidate(
    application: Application, data: ApplicationInput, trip: Trip
) -> MatchCandidate:
    """Кандидат из новых данных формы и нового рейса — ещё не записанных в заявку."""
    return MatchCandidate(
        id=application.id,
        arrival_location_id=trip.arrival_location_id,
        arrival_at=trip.effective_arrival,
        passengers=2 if data.with_companion else 1,
        baggage=data.baggage_count,
        max_wait=timedelta(minutes=data.max_wait_minutes),
    )


def _apply_input(application: Application, data: ApplicationInput) -> None:
    """Применяет поля формы к заявке; статусом и трансфером ведёт вызывающий."""
    application.trip_id = data.trip_id
    application.with_companion = data.with_companion
    application.baggage_count = data.baggage_count
    application.max_wait_minutes = data.max_wait_minutes


async def _flush_application(session: AsyncSession) -> None:
    """Флашит заявку: рейс, удалённый между проверкой и записью, даёт 422, а не IntegrityError."""
    try:
        async with session.begin_nested():
            await session.flush()
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) == _FOREIGN_KEY_VIOLATION:
            raise _trip_error() from exc
        raise


async def _own_trip(session: AsyncSession, trip_id: uuid.UUID) -> Trip:
    """Рейс свежим из БД: пока сценарий работал, рейс могли изменить или удалить."""
    return (
        await session.execute(
            select(Trip).where(Trip.id == trip_id).execution_options(populate_existing=True)
        )
    ).scalar_one()


async def _waiting_companions(
    session: AsyncSession, application: Application
) -> list[MatchCandidate]:
    """Кандидаты неуехавших соучастников трансфера заявки, кроме неё самой; свежие из БД.

    Уехавшие не участвуют: машину они уже не делят, как и при пересчёте после правки рейса.
    """
    if application.transfer_id is None:
        return []
    rows = (
        await session.execute(
            select(Application, Trip)
            .join(Trip, Trip.id == Application.trip_id)
            .where(
                Application.transfer_id == application.transfer_id,
                Application.id != application.id,
                Application.departed_at.is_(None),
            )
            .execution_options(populate_existing=True)
        )
    ).all()
    return [_stored_candidate(app, trip) for app, trip in rows]


async def _edit_assigned(
    session: AsyncSession,
    event: Event,
    application: Application,
    user: User,
    data: ApplicationInput,
) -> None:
    """Правка назначенной заявки: совместимая остаётся в трансфере, несовместимая выходит.

    Попутчики — неуехавшие члены текущего трансфера, кроме самой заявки; совместимость с новыми
    данными решает `matching.is_compatible`. Совместимая правка меняет только данные: место в
    трансфере сохраняется, попутчикам после commit уйдёт уведомление о новом рейсе/времени.
    Несовместимая заявка и явное «еду самостоятельно» (`seek_companions=false`) выходят из
    трансфера (уведомление ставит `leave_transfer` сам), после чего заполнение ищет компанию
    и оставшимся соучастникам, и вышедшей заявке. Историю `application_updated` пишет этот путь:
    у правки назначенной нет общего хвоста подбора. Только flush, commit за сценарием.
    """
    before = {name: getattr(application, name) for name in _TRACKED_FIELDS}
    actor = _participant(user)
    if data.seek_companions is False:
        _apply_input(application, data)
        await _flush_application(session)
        await leave_transfer(
            session,
            application,
            new_status=ApplicationStatus.SOLO,
            actor=actor,
            reason=AuditReason.GO_SOLO,
        )
        await fill_event(session, event.id, trigger=MatchTrigger.LEAVE)
    else:
        new_candidate = _input_candidate(application, data, await _own_trip(session, data.trip_id))
        companions = await _waiting_companions(session, application)
        if not companions or is_compatible([*companions, new_candidate]):
            _apply_input(application, data)
            await _flush_application(session)
        else:
            await leave_transfer(
                session,
                application,
                new_status=ApplicationStatus.SEARCHING,
                actor=actor,
                reason=AuditReason.INCOMPATIBLE_AFTER_CHANGE,
            )
            _apply_input(application, data)
            await _flush_application(session)
            await fill_event(session, event.id, trigger=MatchTrigger.LEAVE)
    changed_fields = [
        name for name in _TRACKED_FIELDS if getattr(application, name) != before[name]
    ]
    if not changed_fields:
        return  # повторный PUT без изменений ничего не пишет
    record(
        session,
        event_id=event.id,
        action=AuditAction.APPLICATION_UPDATED,
        actor=actor,
        application=application,
        details={"changed_fields": changed_fields, "status": application.status.value},
    )
    if application.status == ApplicationStatus.ASSIGNED:
        # состав прежний, но рейс и время попутчика изменились: уведомление после commit,
        # дедупликация индексом склеит серию правок в одну рассылку
        await enqueue_notification(session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)


async def upsert_my_application(
    session: AsyncSession, event: Event, user: User, data: ApplicationInput
) -> tuple[Application, bool]:
    """Создаёт или обновляет заявку и запускает подбор. Возвращает заявку и признак создания."""
    await _require_member(session, event, user)
    if user.phone is None:
        raise AppError(
            ErrorCode.PHONE_REQUIRED, "Чтобы отправить заявку, поделитесь телефоном в боте", 403
        )
    await _check_trip(session, event, data.trip_id)
    await lock_event(session, event.id)
    # перечитываем под блокировкой: параллельный первый PUT уже мог создать заявку
    application = await find_application(session, event.id, user.id)
    created = application is None
    changed_fields: list[str] = []
    if application is None:
        application = Application(
            event_id=event.id,
            user_id=user.id,
            trip_id=data.trip_id,
            with_companion=data.with_companion,
            baggage_count=data.baggage_count,
            max_wait_minutes=data.max_wait_minutes,
            status=(
                ApplicationStatus.SOLO
                if data.seek_companions is False
                else ApplicationStatus.SEARCHING
            ),
        )
        session.add(application)
    else:
        if application.departed_at is not None:
            raise _already_departed()
        if application.status == ApplicationStatus.ASSIGNED:
            # совместимость с попутчиками, выход или «еду самостоятельно» решаются здесь же:
            # общему хвосту (запись истории и match_application) правке назначенной нечего дать
            await _edit_assigned(session, event, application, user, data)
            return await _finish(session, event, user), created
        before = {name: getattr(application, name) for name in _TRACKED_FIELDS}
        _apply_input(application, data)
        if data.seek_companions is True:
            application.status = ApplicationStatus.SEARCHING
        elif data.seek_companions is False:
            application.status = ApplicationStatus.SOLO
        elif application.status == ApplicationStatus.CANCELLED:
            application.status = ApplicationStatus.SEARCHING
        changed_fields = [
            name for name in _TRACKED_FIELDS if getattr(application, name) != before[name]
        ]
    await _flush_application(session)
    # статус в записи — до подбора: посадку в трансфер опишет transfer_created
    if created:
        record(
            session,
            event_id=event.id,
            action=AuditAction.APPLICATION_SUBMITTED,
            actor=_participant(user),
            application=application,
            details={"status": application.status.value},
        )
    elif changed_fields:
        # повторный PUT без изменений ничего не пишет
        record(
            session,
            event_id=event.id,
            action=AuditAction.APPLICATION_UPDATED,
            actor=_participant(user),
            application=application,
            details={"changed_fields": changed_fields, "status": application.status.value},
        )
    if application.status == ApplicationStatus.SEARCHING:
        await match_application(session, application, trigger=MatchTrigger.APPLICATION)
    return await _finish(session, event, user), created


async def go_solo(session: AsyncSession, event: Event, user: User) -> Application:
    application = await _locked_application(session, event, user)
    if application.departed_at is not None:
        raise _already_departed()
    if application.status == ApplicationStatus.ASSIGNED:
        await leave_transfer(
            session,
            application,
            new_status=ApplicationStatus.SOLO,
            actor=_participant(user),
            reason=AuditReason.GO_SOLO,
        )
        await fill_event(session, event.id, trigger=MatchTrigger.LEAVE)
    elif application.status != ApplicationStatus.SOLO:
        _change_status(
            session,
            application,
            ApplicationStatus.SOLO,
            actor=_participant(user),
            reason=AuditReason.GO_SOLO,
        )
    return await _finish(session, event, user)


async def resume_search(session: AsyncSession, event: Event, user: User) -> Application:
    application = await _locked_application(session, event, user)
    if application.departed_at is not None:
        raise _already_departed()
    if application.status in (ApplicationStatus.SOLO, ApplicationStatus.CANCELLED):
        _change_status(
            session,
            application,
            ApplicationStatus.SEARCHING,
            actor=_participant(user),
            reason=AuditReason.RESUME_SEARCH,
        )
        await session.flush()
        await match_application(session, application, trigger=MatchTrigger.APPLICATION)
    return await _finish(session, event, user)


async def cancel_my_application(session: AsyncSession, event: Event, user: User) -> Application:
    application = await _locked_application(session, event, user)
    if application.departed_at is not None:
        raise _already_departed()
    application.at_meeting_point = False
    if application.status == ApplicationStatus.ASSIGNED:
        await leave_transfer(
            session,
            application,
            new_status=ApplicationStatus.CANCELLED,
            actor=_participant(user),
            reason=AuditReason.CANCEL,
        )
        await fill_event(session, event.id, trigger=MatchTrigger.LEAVE)
    elif application.status != ApplicationStatus.CANCELLED:
        _change_status(
            session,
            application,
            ApplicationStatus.CANCELLED,
            actor=_participant(user),
            reason=AuditReason.CANCEL,
        )
    return await _finish(session, event, user)


async def _undo_departure(
    session: AsyncSession, event: Event, application: Application, user: User
) -> Application:
    """Снимает ошибочную отметку «Уехал»: назад в трансфер — пока он держит совместимый состав.

    Активный трансфер с совместимыми неуехавшими соучастниками оставляет заявку на месте:
    состав при «отъезде» одного не менялся, поэтому уведомления нет. За время отъезда трансфер
    мог уехать целиком или исчезнуть — тогда заявка выходит из него (история `transfer_left`;
    уведомление в этом пути не ставится: состав остальных уехавших не изменился), и заполнение
    снова ищет ей компанию. «Еду самостоятельно» остаётся самостоятельным: solo выбран сам.
    Только flush, commit за `_finish`.
    """
    application.departed_at = None
    record(
        session,
        event_id=event.id,
        action=AuditAction.MARKS_CHANGED,
        actor=_participant(user),
        application=application,
        details={"at_meeting_point": application.at_meeting_point, "departed": False},
    )
    transfer_id = application.transfer_id
    if transfer_id is None:
        # solo и searching просто возвращаются «на место» в своём статусе
        return await _finish(session, event, user)
    transfer = (
        await session.execute(
            select(Transfer)
            .where(Transfer.id == transfer_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if transfer is None or transfer.status == TransferStatus.DEPARTED:
        # уехавший трансфер не восстанавливается: заявка снова ищет
        application.status = ApplicationStatus.SEARCHING
        application.transfer_id = None
        await session.flush()
        record(
            session,
            event_id=event.id,
            action=AuditAction.TRANSFER_LEFT,
            actor=_participant(user),
            reason=AuditReason.INCOMPATIBLE_AFTER_CHANGE,
            application=application,
            transfer_id=transfer_id,
            details={
                "from_status": ApplicationStatus.ASSIGNED.value,
                "to_status": ApplicationStatus.SEARCHING.value,
            },
        )
        await fill_event(session, event.id, trigger=MatchTrigger.LEAVE)
        return await _finish(session, event, user)
    companions = await _waiting_companions(session, application)
    own_candidate = _stored_candidate(application, await _own_trip(session, application.trip_id))
    if companions and not is_compatible([*companions, own_candidate]):
        await leave_transfer(
            session,
            application,
            new_status=ApplicationStatus.SEARCHING,
            actor=_participant(user),
            reason=AuditReason.INCOMPATIBLE_AFTER_CHANGE,
        )
        await fill_event(session, event.id, trigger=MatchTrigger.LEAVE)
    return await _finish(session, event, user)


async def set_my_marks(
    session: AsyncSession, event: Event, user: User, data: MarksInput
) -> Application:
    application = await _locked_application(session, event, user)
    if application.status == ApplicationStatus.CANCELLED:
        raise AppError(ErrorCode.APPLICATION_LOCKED, "Участие отменено", 409)
    if application.departed_at is not None:
        # повтор «Уехал» идемпотентен; `departed=false` без других полей — исправление
        # ошибочной отметки; любое другое изменение после отъезда — нет
        if data.departed is True and "at_meeting_point" not in data.model_fields_set:
            return await _finish(session, event, user)
        if data.departed is False and "at_meeting_point" not in data.model_fields_set:
            return await _undo_departure(session, event, application, user)
        raise _already_departed()
    meeting_changed = (
        data.at_meeting_point is not None and data.at_meeting_point != application.at_meeting_point
    )
    if data.at_meeting_point is not None:
        application.at_meeting_point = data.at_meeting_point
    departing = bool(data.departed)
    if departing:
        application.departed_at = func.now()
    if meeting_changed or departing:
        # отметка, не изменившая состояние, в историю не попадает
        record(
            session,
            event_id=event.id,
            action=AuditAction.MARKS_CHANGED,
            actor=_participant(user),
            application=application,
            details={"at_meeting_point": application.at_meeting_point, "departed": departing},
        )
    if departing:
        await session.flush()
        transfer_id = application.transfer_id
        if transfer_id is not None and await all_departed(session, transfer_id):
            await mark_transfer_departed(session, event.id, transfer_id, _participant(user))
    return await _finish(session, event, user)
