"""GET /flights/search: поиск рейса у поставщика, доступен и участнику группы (CAP-05)."""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import CurrentUser, SessionDep
from app.schemas.trip import Trip, TripNumber
from app.services import flights as flights_service
from app.services.access import get_event_for_member

router = APIRouter(tags=["trips"])


@router.get("/flights/search")
async def search_flights(
    event_id: uuid.UUID,
    number: TripNumber,
    on_date: Annotated[date, Query(alias="date")],
    user: CurrentUser,
    session: SessionDep,
) -> list[Trip]:
    """Паттерн и нормализация номера — те же, что у `TripInput.number` (`TripNumber`)."""
    event = await get_event_for_member(session, event_id, user)
    trips = await flights_service.search_flights(
        session, event, user, number=number, on_date=on_date
    )
    return [Trip.build(trip) for trip in trips]
