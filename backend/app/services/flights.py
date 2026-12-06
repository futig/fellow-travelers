"""Сценарий «Найти рейс у поставщика» (CAP-05): найденное сохраняется в группу сразу.

Аэропорты берутся из справочника `locations` (сиды): не засеянный код — рейс пропускается.
Совпадение с существующим рейсом группы по уникальному ключу — обновление данными
поставщика: поиск перезаписывает и ручные правки, это разрешено CAP-05.
Здесь же периодический опрос воркером (`poll_due_trips`): поиск — по запросу пользователя,
опрос — по расписанию; оба читают один и тот же контракт `FlightProvider`.
"""

import logging
import time
import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.errors import AppError, ErrorCode
from app.flights import FlightInfo, FlightProvider, ProviderUnavailableError
from app.flights.aeroapi import AeroApiProvider
from app.models import (
    AuditAction,
    AuditReason,
    Event,
    Location,
    LocationKind,
    NotifyKind,
    TransportMode,
    Trip,
    TripSource,
    TripStatus,
    User,
)
from app.observability import metrics
from app.observability.metrics import FlightPollOutcome
from app.schemas.trip import normalize_number
from app.services.audit import SYSTEM, iso, record
from app.services.jobs import enqueue_reconcile
from app.services.matching import lock_event
from app.services.notifications import enqueue_notification

logger = logging.getLogger(__name__)

_UNIQUE_VIOLATION = "23505"
_UNIQUE_TRIP = "uq_trips_event_mode_number_departure"

_WITH_LOCATIONS = (selectinload(Trip.departure_location), selectinload(Trip.arrival_location))


def provider_unavailable() -> AppError:
    """Токен не задан и ошибка поставщика для пользователя выглядят одинаково."""
    return AppError(
        ErrorCode.FLIGHT_PROVIDER_UNAVAILABLE,
        "Сервис поиска рейсов недоступен, попробуйте позже",
        503,
    )


def get_provider() -> FlightProvider | None:
    """AeroAPI-клиент, если токен задан; иначе None. Тесты подменяют функцию целиком."""
    settings = get_settings()
    token = settings.flight_provider_token.get_secret_value()
    if not token:
        return None
    return AeroApiProvider(settings.flight_provider_base_url, token)


def _unique_trip_violation(exc: IntegrityError) -> bool:
    """IntegrityError от уникального ключа рейса: параллельная вставка успела раньше."""
    if getattr(exc.orig, "sqlstate", None) != _UNIQUE_VIOLATION:
        return False
    cause = getattr(exc.orig, "__cause__", None)
    name = getattr(exc.orig, "constraint_name", None) or getattr(cause, "constraint_name", None)
    return bool(name == _UNIQUE_TRIP)


async def _load_trips(session: AsyncSession, trip_ids: list[uuid.UUID]) -> list[Trip]:
    """Затронутые рейсы свежими из БД (после коммита серверные поля устарели), с локациями."""
    stmt = (
        select(Trip)
        .where(Trip.id.in_(trip_ids))
        .options(*_WITH_LOCATIONS)
        .order_by(Trip.scheduled_arrival, Trip.number, Trip.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(stmt)).all())


async def _find_airports(session: AsyncSession, codes: set[str]) -> dict[str, Location]:
    """Аэропорты справочника по IATA-кодам; не засеянный код в результате отсутствует."""
    stmt = select(Location).where(Location.kind == LocationKind.AIRPORT, Location.code.in_(codes))
    return {location.code: location for location in await session.scalars(stmt)}


async def _find_trip(
    session: AsyncSession, event_id: uuid.UUID, number: str, scheduled_departure: datetime
) -> Trip | None:
    """Рейс группы по уникальному ключу `(event, flight, number, scheduled_departure)`."""
    stmt = select(Trip).where(
        Trip.event_id == event_id,
        Trip.mode == TransportMode.FLIGHT,
        Trip.number == number,
        Trip.scheduled_departure == scheduled_departure,
    )
    return (await session.scalars(stmt)).first()


async def _save_flight(
    session: AsyncSession,
    event: Event,
    number: str,
    flight: FlightInfo,
    departure: Location,
    arrival: Location,
) -> uuid.UUID:
    """Создаёт или обновляет рейс группы данными поставщика, возвращает id рейса.

    Если поставщик сдвинул расчётное прибытие, в той же транзакции ставится задание
    пересчёта трансферов (аэропорт прилёта поставщик не меняет, поэтому условие то же,
    что в `update_trip`). Вставка идёт в savepoint: гонка с параллельным созданием того же
    рейса (ручное создание блокировку группы не берёт) ловится на уникальном ключе —
    savepoint откатывается, чужая вставка находится и обновляется как своя.
    """
    trip = await _find_trip(session, event.id, number, flight.scheduled_departure)
    if trip is None:
        trip = Trip(
            event_id=event.id,
            mode=TransportMode.FLIGHT,
            number=number,
            departure_location_id=departure.id,
            arrival_location_id=arrival.id,
            scheduled_departure=flight.scheduled_departure,
            scheduled_arrival=flight.scheduled_arrival,
            estimated_arrival=flight.estimated_arrival,
            status=flight.status,
            source=TripSource.PROVIDER,
            provider_ref=flight.provider_ref,
        )
        try:
            async with session.begin_nested():
                session.add(trip)
                await session.flush()
        except IntegrityError as exc:
            if not _unique_trip_violation(exc):
                raise
            trip = await _find_trip(session, event.id, number, flight.scheduled_departure)
            if trip is None:
                raise
    arrival_before = trip.effective_arrival
    trip.departure_location_id = departure.id
    trip.arrival_location_id = arrival.id
    trip.scheduled_arrival = flight.scheduled_arrival
    trip.estimated_arrival = flight.estimated_arrival
    trip.status = flight.status
    trip.source = TripSource.PROVIDER
    trip.provider_ref = flight.provider_ref
    await session.flush()
    if trip.effective_arrival != arrival_before:
        await enqueue_reconcile(session, event_id=event.id, trip_id=trip.id)
    return trip.id


async def search_flights(
    session: AsyncSession,
    event: Event,
    user: User,
    *,
    number: str,
    on_date: date,
) -> list[Trip]:
    """Поиск рейса у поставщика и сохранение найденного в группу; ответ — затронутые рейсы.

    HTTP к поставщику идёт до блокировки группы: медленный поставщик не должен держать
    `lock_event`, на котором ждёт подбор. Найденные с не засеянными аэропортами рейсы
    молча пропускаются: сохранить рейс без аэропорта нельзя, а поиск не должен падать
    из-за одного кода.
    """
    provider = get_provider()
    if provider is None:
        raise provider_unavailable()
    normalized = normalize_number(number)
    try:
        found = await provider.search(normalized, on_date)
    except ProviderUnavailableError as exc:
        raise provider_unavailable() from exc

    await lock_event(session, event.id)
    airports = await _find_airports(
        session, {code for f in found for code in (f.departure_code, f.arrival_code)}
    )
    trip_ids: list[uuid.UUID] = []
    for flight in found:
        departure = airports.get(flight.departure_code)
        arrival = airports.get(flight.arrival_code)
        if departure is None or arrival is None:
            continue
        trip_ids.append(await _save_flight(session, event, normalized, flight, departure, arrival))
    await session.commit()
    return await _load_trips(session, trip_ids)


# ---------------------------------------------------------------- опрос воркером (M-01b)

_STOP_STATUSES = (TripStatus.LANDED, TripStatus.CANCELLED)
# обновления прекращаются через два часа после расчётного прибытия («Допущения» плана):
# зависший рейс не должен опрашиваться вечно
_ARRIVED_WINDOW = timedelta(hours=2)
# в полёте поставщик обычно молчит до получаса до расчётного прибытия (CAP-05)
_IN_FLIGHT_WINDOW = timedelta(minutes=30)
_IN_FLIGHT_INTERVAL = timedelta(minutes=15)
# интервал до вылета по остатку времени: (порог остатка, интервал опроса)
_BEFORE_DEPARTURE_INTERVALS: tuple[tuple[timedelta, timedelta], ...] = (
    (timedelta(hours=24), timedelta(hours=1)),
    (timedelta(hours=6), timedelta(minutes=30)),
)
_LAST_INTERVAL = timedelta(minutes=15)

# поля рейса, которые опрос обновляет данными поставщика, в порядке модели: они же —
# `changed_fields` в истории. Аэропорты опрос не трогает: их смена — дело поиска (CAP-05)
_POLL_FIELD_ORDER = ("scheduled_departure", "scheduled_arrival", "estimated_arrival", "status")

_BACKOFF_BASE_SECONDS = 5 * 60.0
_BACKOFF_MAX_SECONDS = 60 * 60.0

# trip_id -> момент (time.monotonic()), до которого рейс не опрашивается после
# ProviderUnavailableError, и число неудач подряд (для удвоения паузы): память процесса,
# пережить рестарт не должна — после рестарта рейс просто опрашивается снова
_poll_backoff_until: dict[uuid.UUID, float] = {}
_poll_backoff_failures: dict[uuid.UUID, int] = {}


def _backoff_active(trip_id: uuid.UUID) -> bool:
    """На бэкоффе ли рейс после недоступности поставщика (см. `_poll_backoff_until`)."""
    deadline = _poll_backoff_until.get(trip_id)
    if deadline is None:
        return False
    if time.monotonic() < deadline:
        return True
    _backoff_clear(trip_id)
    return False


def _backoff_clear(trip_id: uuid.UUID) -> None:
    """Снимает бэкофф: до поставщика доехал успешный ответ или у рейса больше нет provider_ref."""
    _poll_backoff_until.pop(trip_id, None)
    _poll_backoff_failures.pop(trip_id, None)


def _backoff_record(trip_id: uuid.UUID) -> None:
    """Продлевает бэкофф: 5 минут и удвоение за каждую неудачу подряд, не дольше часа."""
    failures = _poll_backoff_failures.get(trip_id, 0)
    _poll_backoff_failures[trip_id] = failures + 1
    delay = min(_BACKOFF_BASE_SECONDS * 2**failures, _BACKOFF_MAX_SECONDS)
    _poll_backoff_until[trip_id] = time.monotonic() + delay


def _provider_values(flight: FlightInfo) -> dict[str, datetime | TripStatus | None]:
    """Данные `FlightInfo` по полям рейса, которые опрос применяет."""
    return {
        "scheduled_departure": flight.scheduled_departure,
        "scheduled_arrival": flight.scheduled_arrival,
        "estimated_arrival": flight.estimated_arrival,
        "status": flight.status,
    }


def poll_after(
    status: TripStatus,
    scheduled_departure: datetime,
    effective_arrival: datetime,
    updated_at: datetime,
    now: datetime,
) -> bool:
    """Пора ли опрашивать рейс у поставщика; все моменты aware (UTC) — сравнения честные.

    Частота — компромисс между свежестью данных и квотой AeroAPI: чем ближе вылет и посадка,
    тем чаще (сутки — раз в час, шесть часов — раз в полчаса, дальше — раз в 15 минут).
    После `landed`/`cancelled` обновлений не бывает; через два часа после расчётного прибытия
    обновления прекращаются совсем, чтобы зависший рейс не опрашивался вечно. В полёте тот же
    ритм в 15 минут включается только в получасе до расчётного прибытия (CAP-05): пока рейс
    в воздухе, поставщик обычно молчит. Опрошенный только что рейс (`updated_at = now`) —
    не пора; «без изменений» опрос двигает `updated_at` сам (см. `poll_due_trips`).
    """
    if status in _STOP_STATUSES:
        return False
    if now > effective_arrival + _ARRIVED_WINDOW:
        return False
    if status == TripStatus.DEPARTED:
        return (
            now >= effective_arrival - _IN_FLIGHT_WINDOW and now >= updated_at + _IN_FLIGHT_INTERVAL
        )
    remaining = scheduled_departure - now
    for threshold, interval in _BEFORE_DEPARTURE_INTERVALS:
        if remaining >= threshold:
            return now >= updated_at + interval
    return now >= updated_at + _LAST_INTERVAL


async def poll_due_trips(
    session_factory: async_sessionmaker[AsyncSession],
    provider: FlightProvider,
    *,
    now: datetime | None = None,
) -> int:
    """Опрашивает у поставщика рейсы, чей срок наступил; возвращает число опрошенных.

    Опрошенным считается рейс, чей ответ поставщика доехал до БД: изменение (`ok`), его
    отсутствие (`no_change`) и «данных нет» (`no_data`). Рейс с `ProviderUnavailableError`
    (`error`) не считается — данных нет, вместо них бэкофф в памяти процесса (5 минут,
    удвоение до часа), чтобы постоянный сбой поставщика не бил по API на каждом скане.
    Рейс, у которого запрос к поставщику даже не состоялся (исчез вместе с группой,
    потерял `provider_ref` или уже не дью после перечитывания под блокировкой),
    не учитывается ни там, ни там и метрик не пишет.

    Один SELECT на скан; по каждому дью-рейсу — отдельная транзакция: HTTP к поставщику идёт
    уже под `lock_event` группы и после перечитывания рейса, иначе медленный ответ мог бы
    перезаписать параллельную правку админа устаревшими данными. Медленный поставщик задержит
    чужую правку этой группы — допустимо: опросы редки (интервалы от 15 минут), а поиск,
    в отличие от него, блокировку не держит (см. `search_flights`). «Без изменений» и «данных
    нет» только двигают `updated_at` (явное присваивание: `onupdate` не перезаписывает его) —
    без истории, заданий и уведомлений, чтобы тихий рейс не создавал шума. При изменении
    статуса или времени запись уходит в историю с причиной `provider_update`, при сдвиге
    расчётного прибытия ставится задание пересчёта, при любом изменении — уведомление
    `trip_changed`; состав трансферов синхронно не трогается, его пересчитает воркер заданий.
    """
    moment = now if now is not None else datetime.now(UTC)
    # join на events: группа удалена — CASCADE уберёт и рейсы, но при параллельном удалении
    # рейс мог быть выбран раньше, чем удаление доехало; join отсеивает такие гонки
    stmt = select(Trip).join(Event, Event.id == Trip.event_id).where(Trip.provider_ref.is_not(None))
    async with session_factory() as session:
        trips = list((await session.scalars(stmt)).all())
    due = [
        trip
        for trip in trips
        if not _backoff_active(trip.id)
        and poll_after(
            trip.status, trip.scheduled_departure, trip.effective_arrival, trip.updated_at, moment
        )
    ]
    polled = 0
    for trip in due:
        outcome = await _poll_one(session_factory, provider, trip.id, trip.event_id, moment)
        if outcome is not None:
            # после commit: откатившаяся транзакция опроса счётчик не меняет
            metrics.flight_polls_total.labels(outcome.value).inc()
        if outcome not in (None, FlightPollOutcome.ERROR):
            polled += 1
    return polled


async def _poll_one(
    session_factory: async_sessionmaker[AsyncSession],
    provider: FlightProvider,
    trip_id: uuid.UUID,
    event_id: uuid.UUID,
    moment: datetime,
) -> FlightPollOutcome | None:
    """Опрашивает один рейс в своей транзакции; `None` — опрос не состоялся без ошибки.

    `None` означает, что между сканом и транзакцией рейс исчез (группа удалена параллельно),
    потерял `provider_ref` или он больше не дью: считать такой пропуск ни успехом, ни ошибкой
    нельзя — данных поставщика он не касался.
    """
    async with session_factory() as session:
        await lock_event(session, event_id)
        fresh = (
            await session.scalars(
                select(Trip)
                .where(Trip.id == trip_id)
                .options(selectinload(Trip.arrival_location))
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if (
            fresh is None
            or fresh.provider_ref is None
            or not poll_after(
                fresh.status,
                fresh.scheduled_departure,
                fresh.effective_arrival,
                fresh.updated_at,
                moment,
            )
        ):
            _backoff_clear(trip_id)
            return None
        arrival_before = fresh.effective_arrival
        try:
            flight = await provider.fetch(fresh.provider_ref)
        except ProviderUnavailableError as exc:
            # имена классов безопасны, тексты чужих исключений могут содержать персональные данные
            _backoff_record(trip_id)
            logger.warning(
                "Поставщик рейсов недоступен (%s): рейс поставлен на бэкофф", type(exc).__name__
            )
            return FlightPollOutcome.ERROR
        if flight is None:
            # данных нет: двигаем время последнего опроса, чтобы не спрашивать чаще интервала
            fresh.updated_at = moment
            await session.commit()
            _backoff_clear(trip_id)
            return FlightPollOutcome.NO_DATA
        values = _provider_values(flight)
        changed_fields = [
            name for name in _POLL_FIELD_ORDER if values[name] != getattr(fresh, name)
        ]
        if not changed_fields:
            # ручная правка provider-рейса не отменяет опрос: даже при совпавших данных
            # источник снова поставщик. Это метаданные, поэтому без истории и уведомления.
            fresh.source = TripSource.PROVIDER
            fresh.updated_at = moment
            await session.commit()
            _backoff_clear(trip_id)
            return FlightPollOutcome.NO_CHANGE
        for name in changed_fields:
            setattr(fresh, name, values[name])
        # поставщик заменил ручное исправление админа — источник снова provider (CAP-05)
        fresh.source = TripSource.PROVIDER
        await session.flush()
        record(
            session,
            event_id=event_id,
            action=AuditAction.TRIP_UPDATED,
            actor=SYSTEM,
            reason=AuditReason.PROVIDER_UPDATE,
            trip_id=trip_id,
            details={
                "changed_fields": changed_fields,
                "effective_arrival_before": iso(arrival_before),
                "effective_arrival_after": iso(fresh.effective_arrival),
            },
        )
        if fresh.effective_arrival != arrival_before:
            await enqueue_reconcile(session, event_id=event_id, trip_id=trip_id)
        await enqueue_notification(
            session, event_id=event_id, kind=NotifyKind.TRIP_CHANGED, trip_id=trip_id
        )
        await session.commit()
        _backoff_clear(trip_id)
        return FlightPollOutcome.OK
