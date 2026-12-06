import uuid
from collections.abc import Collection, Sequence
from datetime import timedelta

from sqlalchemy import ColumnElement, Integer, case, cast, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.errors import AppError, ErrorCode
from app.matching import MAX_BAGGAGE, MAX_PASSENGERS, MatchCandidate, is_compatible
from app.models import (
    Application,
    ApplicationStatus,
    AuditAction,
    AuditReason,
    Event,
    Membership,
    NotifyKind,
    Transfer,
    TransferOrigin,
    TransferStatus,
    Trip,
    TripStatus,
    User,
)
from app.observability import metrics
from app.observability.deferred import defer_increment
from app.schemas.admin import Board, BoardTrip, Counters
from app.schemas.transfer import TransferMembersInput
from app.services.applications import WITH_TRIP
from app.services.audit import Actor, record
from app.services.matching import all_departed, lock_event, mark_transfer_departed
from app.services.notifications import enqueue_notification
from app.services.transfers import load_transfers


async def get_counters(session: AsyncSession, event_id: uuid.UUID) -> Counters:
    """Счётчики по всей группе одним запросом; считаются люди (спутник = 2), не заявки."""
    people = case((Application.with_companion, 2), else_=1)
    active = Application.status != ApplicationStatus.CANCELLED

    def total(condition: ColumnElement[bool]) -> ColumnElement[int]:
        return cast(func.coalesce(func.sum(case((condition, people), else_=0)), 0), Integer)

    stmt = select(
        total(active).label("expected"),
        total(Application.status == ApplicationStatus.SEARCHING).label("searching"),
        total(Application.status == ApplicationStatus.ASSIGNED).label("assigned"),
        total(Application.status == ApplicationStatus.SOLO).label("solo"),
        total(active & Application.at_meeting_point).label("at_meeting_point"),
        total(Application.departed_at.is_not(None)).label("departed"),
    ).where(Application.event_id == event_id)
    row = (await session.execute(stmt)).one()
    return Counters(**row._asdict())


async def list_participants(
    session: AsyncSession,
    event_id: uuid.UUID,
    *,
    statuses: Sequence[ApplicationStatus] | None,
    trip_id: uuid.UUID | None,
    arrival_location_id: uuid.UUID | None,
) -> list[tuple[User, Application | None]]:
    """Участники группы с заявками (если есть). Только чтение, фиксированное число запросов.

    Любой фильтр исключает участников без заявки.
    """
    stmt = (
        select(User, Application)
        .join(Membership, Membership.user_id == User.id)
        .outerjoin(
            Application,
            (Application.user_id == User.id) & (Application.event_id == event_id),
        )
        .outerjoin(Trip, Trip.id == Application.trip_id)
        .where(Membership.event_id == event_id)
        .options(*WITH_TRIP)
        .order_by(
            Application.id.is_(None),
            Trip.effective_arrival,
            User.first_name,
            User.last_name,
            User.id,
        )
        .execution_options(populate_existing=True)
    )
    if statuses:
        stmt = stmt.where(Application.status.in_(statuses))
    if trip_id is not None:
        stmt = stmt.where(Application.trip_id == trip_id)
    if arrival_location_id is not None:
        stmt = stmt.where(Trip.arrival_location_id == arrival_location_id)
    return [(user, application) for user, application in (await session.execute(stmt)).all()]


async def list_transfers(session: AsyncSession, event_id: uuid.UUID) -> list[Transfer]:
    """Все трансферы группы: по самому раннему прибытию участников, затем created_at, id."""
    ordered = (
        select(Transfer.id)
        .outerjoin(Application, Application.transfer_id == Transfer.id)
        .outerjoin(Trip, Trip.id == Application.trip_id)
        .where(Transfer.event_id == event_id)
        .group_by(Transfer.id, Transfer.created_at)
        .order_by(func.min(Trip.effective_arrival), Transfer.created_at, Transfer.id)
    )
    ids = list((await session.scalars(ordered)).all())
    by_id = {t.id: t for t in await load_transfers(session, ids)}
    return [by_id[i] for i in ids]


async def get_board(
    session: AsyncSession,
    event_id: uuid.UUID,
    *,
    statuses: Sequence[TripStatus] | None,
    arrival_location_id: uuid.UUID | None,
) -> Board:
    """Табло рейсов группы: counters и «ожидаемые люди» каждым рейсом. Только чтение.

    Ожидаемые — заявки рейса не в `cancelled` (searching, solo, assigned; спутник = 2);
    рейс без заявок остаётся в выдаче с нулём. Фильтры `statuses` и `arrival_location_id`
    отбирают сами рейсы, на counters не влияют. Три запроса при любом числе рейсов и заявок.
    """
    counters = await get_counters(session, event_id)
    trips_stmt = (
        select(Trip)
        .where(Trip.event_id == event_id)
        .options(
            selectinload(Trip.departure_location),
            selectinload(Trip.arrival_location),
        )
        .order_by(Trip.effective_arrival, Trip.number, Trip.id)
        .execution_options(populate_existing=True)
    )
    if statuses:
        trips_stmt = trips_stmt.where(Trip.status.in_(statuses))
    if arrival_location_id is not None:
        trips_stmt = trips_stmt.where(Trip.arrival_location_id == arrival_location_id)
    trips = list((await session.scalars(trips_stmt)).all())

    by_trip: dict[uuid.UUID, list[Application]] = {}
    if trips:
        applications = list(
            (
                await session.scalars(
                    select(Application)
                    .where(
                        Application.event_id == event_id,
                        Application.trip_id.in_(trip.id for trip in trips),
                        Application.status != ApplicationStatus.CANCELLED,
                    )
                    .order_by(Application.id)
                    .execution_options(populate_existing=True)
                )
            ).all()
        )
        for application in applications:
            by_trip.setdefault(application.trip_id, []).append(application)

    return Board(
        counters=counters,
        trips=[
            BoardTrip.build(
                trip,
                people=sum(2 if a.with_companion else 1 for a in by_trip.get(trip.id, [])),
                application_ids=[a.id for a in by_trip.get(trip.id, [])],
            )
            for trip in trips
        ],
    )


# ------------------------------------------------------- ручные составы и отметки отъезда


def _not_found(message: str) -> AppError:
    return AppError(ErrorCode.NOT_FOUND, message, 404)


def _few_applications() -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        "Проверьте введённые данные",
        422,
        {"fields": {"application_ids": "Нужно минимум две заявки"}},
    )


def _capacity_error() -> AppError:
    return AppError(
        ErrorCode.CAPACITY_EXCEEDED,
        "В машину помещаются до трёх пассажиров и двух мест багажа",
        409,
    )


def _incompatible_error(message: str) -> AppError:
    return AppError(ErrorCode.INCOMPATIBLE_TRANSFER, message, 409)


def _candidate(application: Application, trip: Trip) -> MatchCandidate:
    """Кандидат подбора по заявке и её рейсу (как `_candidate` в services.matching)."""
    return MatchCandidate(
        id=application.id,
        arrival_location_id=trip.arrival_location_id,
        arrival_at=trip.effective_arrival,
        passengers=2 if application.with_companion else 1,
        baggage=application.baggage_count,
        max_wait=timedelta(minutes=application.max_wait_minutes),
    )


def _unique_ids(data: TransferMembersInput) -> list[uuid.UUID]:
    """Id заявок без дубликатов, в порядке запроса."""
    return list(dict.fromkeys(data.application_ids))


async def _load_with_trips(
    session: AsyncSession, event_id: uuid.UUID, application_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, tuple[Application, Trip]]:
    """Заявки группы по id вместе с рейсами, свежие из БД; чужие заявки в результате отсутствуют."""
    if not application_ids:
        return {}
    rows = (
        await session.execute(
            select(Application, Trip)
            .join(Trip, Trip.id == Application.trip_id)
            .where(Application.event_id == event_id, Application.id.in_(application_ids))
            .execution_options(populate_existing=True)
        )
    ).all()
    return {application.id: (application, trip) for application, trip in rows}


def _check_admission(application: Application, *, own_transfer_id: uuid.UUID | None) -> None:
    """Заявку можно включить в состав: не уехала, не отменена и не сидит в чужом трансфере.

    `own_transfer_id` — трансфер, состав которого задают: его неуехавших членов можно
    перечислять снова; уехавший член не допускается даже из этого трансфера.
    """
    if application.departed_at is not None:
        raise _incompatible_error("Заявка уже уехала — включить её в состав нельзя")
    if application.status == ApplicationStatus.CANCELLED:
        raise _incompatible_error("Заявка отменена — включить её в состав нельзя")
    if application.transfer_id is not None and application.transfer_id != own_transfer_id:
        raise _incompatible_error("Заявка уже сидит в другом трансфере")


def _check_capacity_and_wait(pairs: Sequence[tuple[Application, Trip]]) -> None:
    """Неуехавший состав помещается в машину (3 пассажира, 2 багажа) и совместим по ожиданию."""
    candidates = [_candidate(application, trip) for application, trip in pairs]
    if (
        sum(cand.passengers for cand in candidates) > MAX_PASSENGERS
        or sum(cand.baggage for cand in candidates) > MAX_BAGGAGE
    ):
        raise _capacity_error()
    if not is_compatible(candidates):
        raise _incompatible_error("Заявки несовместимы по времени прилёта, ожиданию или аэропорту")


def _transfer_left(
    session: AsyncSession,
    event_id: uuid.UUID,
    application: Application,
    transfer_id: uuid.UUID,
    actor: Actor,
    *,
    to_status: ApplicationStatus,
) -> None:
    """Выход заявки из трансфера по правке админа: статус с трансфером вместе, запись истории."""
    application.status = to_status
    application.transfer_id = None
    record(
        session,
        event_id=event_id,
        action=AuditAction.TRANSFER_LEFT,
        actor=actor,
        reason=AuditReason.ADMIN_EDIT,
        application=application,
        transfer_id=transfer_id,
        details={
            "from_status": ApplicationStatus.ASSIGNED.value,
            "to_status": to_status.value,
        },
    )
    defer_increment(session, metrics.transfer_exclusions_total.labels(AuditReason.ADMIN_EDIT.value))


async def create_transfer_manual(
    session: AsyncSession, event: Event, data: TransferMembersInput, actor: Actor
) -> Transfer:
    """Собирает новый трансфер из выбранных заявок; commit за сценарием (CAP-11).

    Под блокировкой группы: минимум две уникальные заявки, каждая не уехала, не отменена и
    не сидит в другом трансфере; неуехавший состав помещается в машину и совместим по
    ожиданию и аэропорту. Состав не дополняется автоподбором: `origin=admin`.
    """
    await lock_event(session, event.id)
    ids = _unique_ids(data)
    if len(data.application_ids) < 2 or len(ids) < 2:
        raise _few_applications()
    loaded = await _load_with_trips(session, event.id, ids)
    if len(loaded) != len(ids):
        # заявка другой группы: её существование не раскрываем
        raise _not_found("Заявка не найдена")
    pairs = [loaded[application_id] for application_id in ids]
    for application, _ in pairs:
        _check_admission(application, own_transfer_id=None)
    _check_capacity_and_wait(pairs)

    # id задаём сразу: transfer_id заявки должен быть готов до flush, чтобы статус и
    # трансфер ушли одним UPDATE и CHECK assigned_has_transfer остался цел
    transfer = Transfer(id=uuid.uuid4(), event_id=event.id, origin=TransferOrigin.ADMIN)
    session.add(transfer)
    for application, _ in pairs:
        application.status = ApplicationStatus.ASSIGNED
        application.transfer_id = transfer.id
    await session.flush()
    record(
        session,
        event_id=event.id,
        action=AuditAction.TRANSFER_CREATED,
        actor=actor,
        reason=AuditReason.ADMIN_EDIT,
        transfer_id=transfer.id,
        details={"application_ids": [str(application.id) for application, _ in pairs]},
    )
    await enqueue_notification(session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)
    await session.commit()
    return (await load_transfers(session, [transfer.id]))[0]


async def set_transfer_members(
    session: AsyncSession,
    event: Event,
    transfer_id: uuid.UUID,
    data: TransferMembersInput,
    actor: Actor,
) -> Transfer:
    """Задаёт состав трансфера целиком; commit за сценарием (CAP-11).

    Под блокировкой группы. Пустой список расформировывает: неуехавшие члены возвращаются в
    `searching`, уехавшие остаются в `solo` (одинокому в машине ехать не с кем), трансфер
    удаляется. Непустой список заменяет неуехавший состав: уехавшие члены остаются в составе
    автоматически и в совместимости не участвуют; добавлять можно заявки из поиска, solo и
    этого же трансфера. Если состав не изменился, ни истории, ни уведомления нет.
    """
    await lock_event(session, event.id)
    # участники загружаются связью: свежие из БД под блокировкой, а после расформирования
    # ответ собирается из объекта трансфера без обращения к БД
    transfer = (
        await session.scalars(
            select(Transfer)
            .where(Transfer.id == transfer_id, Transfer.event_id == event.id)
            .options(selectinload(Transfer.applications))
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if transfer is None:
        raise _not_found("Трансфер не найден")
    if transfer.status == TransferStatus.DEPARTED:
        raise AppError(ErrorCode.APPLICATION_LOCKED, "Трансфер уже уехал — состав не меняется", 409)

    members = sorted(transfer.applications, key=lambda a: (a.created_at, a.id))
    if not data.application_ids:
        return await _dissolve(session, event, transfer, members, actor)

    ids = _unique_ids(data)
    if len(ids) < 2:
        raise _few_applications()
    loaded = await _load_with_trips(session, event.id, ids)
    if len(loaded) != len(ids):
        raise _not_found("Заявка не найдена")
    pairs = [loaded[application_id] for application_id in ids]
    for application, _ in pairs:
        _check_admission(application, own_transfer_id=transfer.id)
    _check_capacity_and_wait(pairs)

    requested = set(ids)
    member_ids = {application.id for application in members}
    removed = [
        application
        for application in members
        if application.departed_at is None and application.id not in requested
    ]
    added = [(application, trip) for application, trip in pairs if application.id not in member_ids]
    for application in removed:
        _transfer_left(
            session,
            event.id,
            application,
            transfer.id,
            actor,
            to_status=ApplicationStatus.SEARCHING,
        )
    for application, _ in added:
        # статус и трансфер меняются вместе: один UPDATE, CHECK assigned_has_transfer цел
        application.status = ApplicationStatus.ASSIGNED
        application.transfer_id = transfer.id
        record(
            session,
            event_id=event.id,
            action=AuditAction.TRANSFER_JOINED,
            actor=actor,
            reason=AuditReason.ADMIN_EDIT,
            application=application,
            transfer_id=transfer.id,
        )
    if removed or added:
        # ручное решение фиксирует состав: автоподбор не дополняет его (CAP-06)
        transfer.origin = TransferOrigin.ADMIN
        await session.flush()
        # состав изменился: попутчикам уйдёт уведомление после commit (дедупликация индексом)
        await enqueue_notification(session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)
    await session.commit()
    return (await load_transfers(session, [transfer.id]))[0]


async def _dissolve(
    session: AsyncSession,
    event: Event,
    transfer: Transfer,
    members: list[Application],
    actor: Actor,
) -> Transfer:
    """Расформировывает трансфер по правке админа; commit. Порядок как в `leave_transfer`.

    Все члены уходят с трансфера одним блоком (уехавшие — в `solo`), затем трансфер
    удаляется и пишется `transfer_dissolved`: FK без отложенной проверки требует сначала
    снять ссылки. Возвращается сам трансфер: строки в БД больше нет, ответ собирается из
    его последнего состояния (без участников — состав у всех пуст).
    """
    for application in members:
        # уехавший остаток едет сам: «Ищем попутчиков» ему показывать нельзя
        to_status = (
            ApplicationStatus.SOLO
            if application.departed_at is not None
            else ApplicationStatus.SEARCHING
        )
        _transfer_left(session, event.id, application, transfer.id, actor, to_status=to_status)
    await session.flush()
    await session.execute(delete(Transfer).where(Transfer.id == transfer.id))
    record(
        session,
        event_id=event.id,
        action=AuditAction.TRANSFER_DISSOLVED,
        actor=actor,
        reason=AuditReason.ADMIN_EDIT,
        transfer_id=transfer.id,
        details={"application_ids": [str(application.id) for application in members]},
    )
    defer_increment(session, metrics.transfers_dissolved_total.labels(AuditReason.ADMIN_EDIT.value))
    await enqueue_notification(session, event_id=event.id, kind=NotifyKind.TRANSFERS_CHANGED)
    await session.commit()
    transfer.applications = []  # участники с трансфера сняты: в ответе их нет
    return transfer


async def admin_mark_application_departed(
    session: AsyncSession, event: Event, application_id: uuid.UUID, actor: Actor
) -> Application:
    """Отмечает отъезд заявки за участника; commit за сценарием (CAP-11).

    Под блокировкой группы. Повторная отметка идемпотентна; отменённое участие менять нельзя.
    Если после этого уехали все заявки её трансфера, трансфер уезжает целиком (`transfer_departed`).
    Сам отъезд уведомлений не ставит: состав трансфера не менялся.
    """
    await lock_event(session, event.id)
    application = await _find_application(session, application_id, event_id=event.id)
    if application is None:
        raise _not_found("Заявка не найдена")
    if application.departed_at is not None:
        await session.commit()  # идемпотентно: заявка уже уехала, отмечать больше нечего
        return application
    if application.status == ApplicationStatus.CANCELLED:
        raise AppError(ErrorCode.APPLICATION_LOCKED, "Участие отменено", 409)
    application.departed_at = func.now()
    record(
        session,
        event_id=event.id,
        action=AuditAction.MARKS_CHANGED,
        actor=actor,
        application=application,
        details={"at_meeting_point": application.at_meeting_point, "departed": True},
    )
    await session.flush()
    if application.transfer_id is not None and await all_departed(session, application.transfer_id):
        await mark_transfer_departed(session, event.id, application.transfer_id, actor)
    await session.commit()
    # свежая заявка: departed_at в ответе — момент из БД, а не SQL-выражение func.now()
    return await _application_with_trip(session, application_id)


async def admin_mark_transfer_departed(
    session: AsyncSession, event: Event, transfer_id: uuid.UUID, actor: Actor
) -> Transfer:
    """Отмечает отъезд трансфера целиком; commit за сценарием (CAP-11).

    Под блокировкой группы: каждой неуехавшей заявке ставится `departed_at` и запись
    `marks_changed`, затем трансфер уезжает (`mark_transfer_departed` пишет `transfer_departed`).
    Повтор идемпотентен.
    """
    await lock_event(session, event.id)
    transfer = (
        await session.scalars(
            select(Transfer)
            .where(Transfer.id == transfer_id, Transfer.event_id == event.id)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if transfer is None:
        raise _not_found("Трансфер не найден")
    if transfer.status != TransferStatus.DEPARTED:
        waiting = list(
            (
                await session.scalars(
                    select(Application)
                    .where(
                        Application.transfer_id == transfer.id,
                        Application.departed_at.is_(None),
                    )
                    .order_by(Application.created_at, Application.id)
                    .execution_options(populate_existing=True)
                )
            ).all()
        )
        for application in waiting:
            application.departed_at = func.now()
            record(
                session,
                event_id=event.id,
                action=AuditAction.MARKS_CHANGED,
                actor=actor,
                application=application,
                details={"at_meeting_point": application.at_meeting_point, "departed": True},
            )
        await session.flush()
        await mark_transfer_departed(session, event.id, transfer.id, actor)
        await session.commit()
    return (await load_transfers(session, [transfer.id]))[0]


async def _find_application(
    session: AsyncSession, application_id: uuid.UUID, *, event_id: uuid.UUID | None = None
) -> Application | None:
    """Заявка с рейсом и его локациями, свежая из БД; в группе, если задан `event_id`."""
    stmt = select(Application).where(Application.id == application_id)
    if event_id is not None:
        stmt = stmt.where(Application.event_id == event_id)
    return (
        await session.scalars(stmt.options(*WITH_TRIP).execution_options(populate_existing=True))
    ).one_or_none()


async def _application_with_trip(session: AsyncSession, application_id: uuid.UUID) -> Application:
    """Только что сохранённая заявка с рейсом: `.one()`, потому что заявка не могла исчезнуть."""
    stmt = (
        select(Application)
        .where(Application.id == application_id)
        .options(*WITH_TRIP)
        .execution_options(populate_existing=True)
    )
    return (await session.scalars(stmt)).one()
