import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import CurrentUser, SessionDep
from app.models import ActorKind, ApplicationStatus, TripStatus, User
from app.schemas.admin import AdminParticipant, AdminParticipants, Board
from app.schemas.application import Application
from app.schemas.history import HistoryPage
from app.schemas.transfer import Transfer, TransferMembersInput
from app.services import admin as admin_service
from app.services import history as history_service
from app.services.access import get_event_for_admin
from app.services.audit import Actor

router = APIRouter(prefix="/events/{event_id}/admin", tags=["admin"])


def _actor(user: User) -> Actor:
    """Действия эндпоинтов помечаются видом `admin`: управляет группой её создатель."""
    return Actor(ActorKind.ADMIN, user.id)


@router.get("/participants")
async def list_participants(
    event_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    status: Annotated[list[ApplicationStatus] | None, Query()] = None,
    trip_id: uuid.UUID | None = None,
    arrival_location_id: uuid.UUID | None = None,
) -> AdminParticipants:
    event = await get_event_for_admin(session, event_id, user)
    counters = await admin_service.get_counters(session, event.id)
    rows = await admin_service.list_participants(
        session, event.id, statuses=status, trip_id=trip_id, arrival_location_id=arrival_location_id
    )
    return AdminParticipants(
        counters=counters,
        participants=[AdminParticipant.build(u, a) for u, a in rows],
    )


@router.get("/board")
async def get_board(
    event_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    trip_status: Annotated[list[TripStatus] | None, Query()] = None,
    arrival_location_id: uuid.UUID | None = None,
) -> Board:
    """Табло рейсов группы со сводными количествами (M-03b)."""
    event = await get_event_for_admin(session, event_id, user)
    return await admin_service.get_board(
        session, event.id, statuses=trip_status, arrival_location_id=arrival_location_id
    )


@router.get("/transfers")
async def list_transfers(
    event_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> list[Transfer]:
    event = await get_event_for_admin(session, event_id, user)
    transfers = await admin_service.list_transfers(session, event.id)
    return [Transfer.build(t, viewer_id=None) for t in transfers]


@router.post("/transfers", status_code=201)
async def create_transfer(
    event_id: uuid.UUID, data: TransferMembersInput, user: CurrentUser, session: SessionDep
) -> Transfer:
    """Собирает новый трансфер из выбранных заявок (CAP-11)."""
    event = await get_event_for_admin(session, event_id, user)
    created = await admin_service.create_transfer_manual(session, event, data, _actor(user))
    return Transfer.build(created, viewer_id=None)


@router.put("/transfers/{transfer_id}/members")
async def set_transfer_members(
    event_id: uuid.UUID,
    transfer_id: uuid.UUID,
    data: TransferMembersInput,
    user: CurrentUser,
    session: SessionDep,
) -> Transfer:
    """Задаёт состав трансфера целиком; пустой список расформировывает (CAP-11)."""
    event = await get_event_for_admin(session, event_id, user)
    updated = await admin_service.set_transfer_members(
        session, event, transfer_id, data, _actor(user)
    )
    return Transfer.build(updated, viewer_id=None)


@router.post("/applications/{application_id}/departed")
async def mark_application_departed(
    event_id: uuid.UUID, application_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> Application:
    """Отмечает отъезд заявки за участника (CAP-11)."""
    event = await get_event_for_admin(session, event_id, user)
    return Application.build(
        await admin_service.admin_mark_application_departed(
            session, event, application_id, _actor(user)
        )
    )


@router.post("/transfers/{transfer_id}/departed")
async def mark_transfer_departed(
    event_id: uuid.UUID, transfer_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> Transfer:
    """Отмечает отъезд всего трансфера (CAP-11)."""
    event = await get_event_for_admin(session, event_id, user)
    return Transfer.build(
        await admin_service.admin_mark_transfer_departed(session, event, transfer_id, _actor(user)),
        viewer_id=None,
    )


@router.get("/history")
async def get_history(
    event_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
) -> HistoryPage:
    event = await get_event_for_admin(session, event_id, user)
    return await history_service.list_history(session, event.id, limit=limit, before_seq=before_seq)
