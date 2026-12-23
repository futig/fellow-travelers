"""Поиск, сохранение и опрос рейсов у поставщика расписаний (Яндекс.Расписания).

Поиск не сохраняет найденное в группу: пользователь сначала смотрит расписание
(`search_provider_trips`), затем сохраняет выбранный рейс (`save_provider_trip`).
Сохранение к поставщику не ходит — берёт времена из preview; следующий фоновый
опрос (`poll_due_trips`) уточнит расписание. Ручные рейсы и рейсы без
`provider_ref` воркер не трогает.
"""

import logging
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.errors import AppError, ErrorCode
from app.models import (
    AuditAction,
    AuditReason,
    Event,
    Location,
    NotifyKind,
    TransportMode,
    Trip,
    TripSource,
    TripStatus,
)
from app.observability import metrics
from app.observability.metrics import TripPollOutcome
from app.providers import (
    ProviderTripRef,
    ProviderUnavailableError,
    TripInfo,
    TripProvider,
    TripQuery,
)
from app.providers.yandex import YandexRaspProvider
from app.schemas.trip import (
    ProviderTrip,
    ProviderTripInput,
    normalize_trip_number,
    trip_number_error,
    trip_number_re,
)
from app.services.audit import SYSTEM, iso, record
from app.services.jobs import enqueue_reconcile
from app.services.matching import lock_event
from app.services.notifications import enqueue_notification
from app.services.trips import resolve_locations
from app.timezones import from_local_or_aware

logger = logging.getLogger(__name__)

_UNIQUE_VIOLATION = "23505"
_UNIQUE_TRIP = "uq_trips_event_mode_number_departure"

# сообщения — как у ручных рейсов: вид транспорта задаёт формулировку
_ARRIVAL_ORDER = {
    TransportMode.FLIGHT: "Прилёт должен быть позже вылета",
    TransportMode.TRAIN: "Прибытие должно быть позже отправления",
}

_WITH_LOCATIONS = (selectinload(Trip.departure_location), selectinload(Trip.arrival_location))


def get_provider() -> TripProvider | None:
    """Клиент Яндекс.Расписаний, если задан ключ; иначе None. Тесты подменяют функцию целиком."""
    settings = get_settings()
    key = settings.yandex_rasp_api_key.get_secret_value()
    if not key:
        return None
    return YandexRaspProvider(settings.yandex_rasp_base_url, key)


def provider_unavailable() -> AppError:
    """Ключ не задан и ошибка поставщика для пользователя выглядят одинаково."""
    return AppError(
        ErrorCode.TRIP_PROVIDER_UNAVAILABLE,
        "Сервис поиска рейсов недоступен, попробуйте позже",
        503,
    )


def provider_code(location: Location, mode: TransportMode, field: str) -> str:
    """Код точки в терминах поставщика: IATA у аэропорта, s-код у вокзала.

    Вокзал без `provider_code` поиском не поддерживается: вернуть осмысленный код нечем.
    """
    if mode is TransportMode.FLIGHT:
        return location.code
    code = location.provider_code
    if not code:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Проверьте введённые данные",
            422,
            {"fields": {field: "Вокзал не поддерживается поиском"}},
        )
    return code


def _checked_number(number: str, mode: TransportMode) -> str:
    """Проверяет формат номера по виду транспорта и возвращает нормализованный номер."""
    number = number.strip()
    if not trip_number_re(mode).fullmatch(number):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Проверьте введённые данные",
            422,
            {"fields": {"number": trip_number_error(mode)}},
        )
    return normalize_trip_number(number, mode)


def _unique_trip_violation(exc: IntegrityError) -> bool:
    """IntegrityError от уникального ключа рейса: параллельная вставка успела раньше."""
    if getattr(exc.orig, "sqlstate", None) != _UNIQUE_VIOLATION:
        return False
    cause = getattr(exc.orig, "__cause__", None)
    name = getattr(exc.orig, "constraint_name", None) or getattr(cause, "constraint_name", None)
    return bool(name == _UNIQUE_TRIP)


async def _find_trip(session: AsyncSession, event_id: uuid.UUID, info: TripInfo) -> Trip | None:
    """Рейс группы по уникальному ключу `(event, mode, number, scheduled_departure)`."""
    stmt = select(Trip).where(
        Trip.event_id == event_id,
        Trip.mode == info.mode,
        Trip.number == info.number,
        Trip.scheduled_departure == info.scheduled_departure,
    )
    return (await session.scalars(stmt)).first()


async def _load_trip(session: AsyncSession, trip_id: uuid.UUID) -> Trip:
    """Рейс с локациями, свежий из БД (после коммита серверные поля устарели)."""
    stmt = (
        select(Trip)
        .where(Trip.id == trip_id)
        .options(*_WITH_LOCATIONS)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one()


async def _save_trip(
    session: AsyncSession,
    event: Event,
    info: TripInfo,
    departure: Location,
    arrival: Location,
) -> Trip:
    """Создаёт или обновляет рейс группы данными поставщика; возвращает рейс.

    Upsert по уникальному ключу. Если поставщик сдвинул расчётное прибытие, в той же
    транзакции ставится задание пересчёта трансферов. Вставка идёт в savepoint: гонка с
    параллельным созданием того же рейса (ручное создание блокировку группы не берёт)
    ловится на уникальном ключе — savepoint откатывается, чужая вставка находится и
    обновляется как своя. Истории и уведомлений здесь нет: поиск не шумит.
    """
    trip = await _find_trip(session, event.id, info)
    if trip is None:
        trip = Trip(
            event_id=event.id,
            mode=info.mode,
            number=info.number,
            departure_location_id=departure.id,
            arrival_location_id=arrival.id,
            scheduled_departure=info.scheduled_departure,
            scheduled_arrival=info.scheduled_arrival,
            estimated_arrival=info.estimated_arrival,
            status=info.status,
            source=TripSource.PROVIDER,
            provider_ref=info.provider_ref,
        )
        try:
            async with session.begin_nested():
                session.add(trip)
                await session.flush()
        except IntegrityError as exc:
            if not _unique_trip_violation(exc):
                raise
            trip = await _find_trip(session, event.id, info)
            if trip is None:
                raise
    arrival_before = trip.effective_arrival
    trip.departure_location_id = departure.id
    trip.arrival_location_id = arrival.id
    trip.scheduled_arrival = info.scheduled_arrival
    trip.estimated_arrival = info.estimated_arrival
    trip.status = info.status
    trip.source = TripSource.PROVIDER
    trip.provider_ref = info.provider_ref
    await session.flush()
    if trip.effective_arrival != arrival_before:
        await enqueue_reconcile(session, event_id=event.id, trip_id=trip.id)
    return trip


def _codes(departure: Location, arrival: Location, mode: TransportMode) -> tuple[str, str]:
    """Коды точек у поставщика; у вокзала без `provider_code` — 422 с полем точки."""
    return (
        provider_code(departure, mode, "departure_location_id"),
        provider_code(arrival, mode, "arrival_location_id"),
    )


async def _search(
    provider: TripProvider,
    *,
    mode: TransportMode,
    departure_code: str,
    arrival_code: str,
    on_date: date,
    number: str | None,
) -> list[TripInfo]:
    """Запрос расписания у поставщика; его недоступность — 503 для пользователя."""
    query = TripQuery(
        mode=mode,
        departure_code=departure_code,
        arrival_code=arrival_code,
        on_date=on_date,
        number=number,
    )
    try:
        return await provider.search(query)
    except ProviderUnavailableError as exc:
        raise provider_unavailable() from exc


async def search_provider_trips(
    session: AsyncSession,
    event: Event,
    *,
    mode: TransportMode,
    departure_id: uuid.UUID,
    arrival_id: uuid.UUID,
    on_date: date,
    number: str | None,
) -> list[ProviderTrip]:
    """Расписание маршрута на дату; найденное не сохраняется в группу."""
    provider = get_provider()
    if provider is None:
        raise provider_unavailable()
    departure, arrival = await resolve_locations(session, mode, departure_id, arrival_id)
    normalized = None if number is None else _checked_number(number, mode)
    departure_code, arrival_code = _codes(departure, arrival, mode)
    found = await _search(
        provider,
        mode=mode,
        departure_code=departure_code,
        arrival_code=arrival_code,
        on_date=on_date,
        number=normalized,
    )
    now = datetime.now(UTC)
    return [
        ProviderTrip.build(info, departure, arrival, now)
        for info in sorted(found, key=lambda trip: trip.scheduled_departure)
    ]


async def save_provider_trip(session: AsyncSession, event: Event, data: ProviderTripInput) -> Trip:
    """Сохраняет выбранный в preview рейс в группу, повторно к поставщику не ходя.

    Номер проверяется и нормализуется, времена из preview переводятся в таймзоны своих
    точек (без смещения — местное время точки), прилёт обязан быть позже вылета.
    Upsert идёт под `lock_event`; повторное сохранение обновляет существующий рейс.
    История и уведомления здесь не пишутся: сохранение не шумит, а уточнение
    расписания принесёт следующий фоновый опрос (`poll_due_trips`).
    """
    departure, arrival = await resolve_locations(
        session, data.mode, data.departure_location_id, data.arrival_location_id
    )
    number = _checked_number(data.number, data.mode)
    scheduled_departure = from_local_or_aware(data.scheduled_departure, departure.timezone)
    scheduled_arrival = from_local_or_aware(data.scheduled_arrival, arrival.timezone)
    if scheduled_arrival <= scheduled_departure:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Проверьте введённые данные",
            422,
            {"fields": {"scheduled_arrival": _ARRIVAL_ORDER[data.mode]}},
        )
    departure_code, arrival_code = _codes(departure, arrival, data.mode)
    info = TripInfo(
        provider_ref=data.provider_ref,
        mode=data.mode,
        number=number,
        departure_code=departure_code,
        arrival_code=arrival_code,
        scheduled_departure=scheduled_departure,
        scheduled_arrival=scheduled_arrival,
        estimated_arrival=None,
        status=TripStatus.SCHEDULED,
    )
    await lock_event(session, event.id)
    trip = await _save_trip(session, event, info, departure, arrival)
    await session.commit()
    return await _load_trip(session, trip.id)


# ---------------------------------------------------------------- опрос воркером


_STOP_STATUSES = (TripStatus.LANDED, TripStatus.CANCELLED)
# обновления прекращаются через два часа после расчётного прибытия: зависший рейс
# не должен опрашиваться вечно
_ARRIVED_WINDOW = timedelta(hours=2)
# в полёте поставщик обычно молчит до получаса до расчётного прибытия
_IN_FLIGHT_WINDOW = timedelta(minutes=30)
_IN_FLIGHT_INTERVAL = timedelta(minutes=15)
# интервал до вылета по остатку времени: (порог остатка, интервал опроса)
_BEFORE_DEPARTURE_INTERVALS: tuple[tuple[timedelta, timedelta], ...] = (
    (timedelta(hours=24), timedelta(hours=1)),
    (timedelta(hours=6), timedelta(minutes=30)),
)
_LAST_INTERVAL = timedelta(minutes=15)

# поля рейса, которые опрос обновляет данными поставщика, в порядке модели: они же —
# `changed_fields` в истории. Локации опрос не трогает: их смена — дело поиска
_POLL_FIELD_ORDER = ("scheduled_departure", "scheduled_arrival", "estimated_arrival", "status")

_BACKOFF_BASE_SECONDS = 5 * 60.0
_BACKOFF_MAX_SECONDS = 60 * 60.0

# trip_id -> момент (time.monotonic()), до которого рейс не опрашивается после
# ProviderUnavailableError, и число неудач подряд (для удвоения паузы): память процесса,
# пережить рестарт не должна — после рестарта рейс просто опрашивается снова
_poll_backoff_until: dict[uuid.UUID, float] = {}
_poll_backoff_failures: dict[uuid.UUID, int] = {}

# бюджет запросов воркера к поставщику на календарные сутки UTC: память процесса,
# ручной поиск из API в него не входит
_poll_budget_day: date | None = None
_poll_budget_used = 0


def reset_poll_budget() -> None:
    """Сбрасывает суточный счётчик бюджета (для тестов и после смены конфигурации)."""
    global _poll_budget_day, _poll_budget_used
    _poll_budget_day = None
    _poll_budget_used = 0


def _budget_remaining(moment: datetime, budget: int) -> int:
    """Сколько запросов осталось на сутки `moment`; новые сутки начинают счёт заново."""
    global _poll_budget_day, _poll_budget_used
    day = moment.astimezone(UTC).date()
    if _poll_budget_day != day:
        _poll_budget_day = day
        _poll_budget_used = 0
    return budget - _poll_budget_used


def _budget_spend() -> None:
    """Учитывает попытку опроса: каждая тратит один запрос бюджета."""
    global _poll_budget_used
    _poll_budget_used += 1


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
    """Снимает бэкофф: до поставщика доехал успешный ответ или рейс больше не опрашивается."""
    _poll_backoff_until.pop(trip_id, None)
    _poll_backoff_failures.pop(trip_id, None)


def _backoff_record(trip_id: uuid.UUID) -> None:
    """Продлевает бэкофф: 5 минут и удвоение за каждую неудачу подряд, не дольше часа."""
    failures = _poll_backoff_failures.get(trip_id, 0)
    _poll_backoff_failures[trip_id] = failures + 1
    delay = min(_BACKOFF_BASE_SECONDS * 2**failures, _BACKOFF_MAX_SECONDS)
    _poll_backoff_until[trip_id] = time.monotonic() + delay


def derive_status(
    now: datetime, scheduled_departure: datetime, scheduled_arrival: datetime
) -> TripStatus:
    """Статус из расписания: после прибытия — landed, после вылета — departed, иначе scheduled."""
    if now >= scheduled_arrival:
        return TripStatus.LANDED
    if now >= scheduled_departure:
        return TripStatus.DEPARTED
    return TripStatus.SCHEDULED


def _provider_values(info: TripInfo, now: datetime) -> dict[str, datetime | TripStatus | None]:
    """Данные `TripInfo` по полям рейса, которые опрос применяет.

    Яндекс отдаёт только расписание, поэтому статус выводится из времени и `now`,
    а не берётся из `info.status` (там всегда `scheduled`).
    """
    return {
        "scheduled_departure": info.scheduled_departure,
        "scheduled_arrival": info.scheduled_arrival,
        "estimated_arrival": info.estimated_arrival,
        "status": derive_status(now, info.scheduled_departure, info.scheduled_arrival),
    }


def poll_after(
    status: TripStatus,
    scheduled_departure: datetime,
    effective_arrival: datetime,
    updated_at: datetime,
    now: datetime,
) -> bool:
    """Пора ли опрашивать рейс у поставщика; все моменты aware (UTC) — сравнения честные.

    Частота — компромисс между свежестью данных и суточным бюджетом запросов: чем ближе
    вылет и посадка, тем чаще (сутки — раз в час, шесть часов — раз в полчаса, дальше —
    раз в 15 минут). После `landed`/`cancelled` обновлений не бывает; через два часа после
    расчётного прибытия обновления прекращаются совсем, чтобы зависший рейс не опрашивался
    вечно. В полёте тот же ритм в 15 минут включается только в получасе до расчётного
    прибытия: пока рейс в пути, поставщик обычно молчит. Опрошенный только что рейс
    (`updated_at = now`) — не пора; «без изменений» опрос двигает `updated_at` сам.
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
    provider: TripProvider,
    *,
    now: datetime | None = None,
    budget: int | None = None,
) -> int:
    """Опрашивает у поставщика рейсы, чей срок наступил; возвращает число опрошенных.

    Опрошенным считается рейс, чей ответ поставщика доехал до БД: изменение (`ok`), его
    отсутствие (`no_change`) и «данных нет» (`no_data`). Рейс с `ProviderUnavailableError`
    (`error`) не считается — данных нет, вместо них бэкофф в памяти процесса (5 минут,
    удвоение до часа). Рейс, у которого запрос к поставщику даже не состоялся (исчез вместе
    с группой, потерял `provider_ref` или уже не дью после перечитывания под блокировкой),
    не учитывается и метрик не пишет.

    Каждая попытка `_poll_one` тратит один запрос суточного бюджета
    (`YANDEX_RASP_POLL_BUDGET`, параметр `budget` — для тестов). 0 выключает опрос.
    Счётчик — в памяти процесса на календарные сутки UTC: исчерпан — скан пропускается
    до следующих суток. Ручной поиск из API в бюджет воркера не входит.

    Один SELECT на скан; по каждому дью-рейсу — отдельная транзакция: HTTP к поставщику
    идёт уже под `lock_event` группы и после перечитывания рейса, иначе медленный ответ мог
    бы перезаписать параллельную правку админа устаревшими данными. «Без изменений» и
    «данных нет» только двигают `updated_at` — без истории, заданий и уведомлений, чтобы
    тихий рейс не создавал шума. Любое изменение полей опроса (время или статус) попадает в
    историю с причиной `provider_update`, но пересчёт трансферов ставится только при сдвиге
    расчётного прибытия (`effective_arrival`), а уведомление `trip_changed` — при сдвиге
    расчётного прибытия или планового вылета: к новому времени отправления участникам тоже
    нужно успеть в аэропорт. Изменение лишь статуса (вылет/посадка выводятся из времени)
    уведомлений и пересчёта не создаёт.
    """
    moment = now if now is not None else datetime.now(UTC)
    limit = get_settings().yandex_rasp_poll_budget if budget is None else budget
    if limit <= 0 or _budget_remaining(moment, limit) <= 0:
        return 0
    # join на events: группа удалена — CASCADE уберёт и рейсы, но при параллельном удалении
    # рейс мог быть выбран раньше, чем удаление доехало; join отсеивает такие гонки
    stmt = (
        select(Trip)
        .join(Event, Event.id == Trip.event_id)
        .where(Trip.provider_ref.is_not(None))
        .order_by(Trip.scheduled_departure, Trip.id)
    )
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
        if _budget_remaining(moment, limit) <= 0:
            break
        _budget_spend()
        outcome = await _poll_one(session_factory, provider, trip.id, trip.event_id, moment)
        if outcome is not None:
            # после commit: откатившаяся транзакция опроса счётчик не меняет
            metrics.trip_polls_total.labels(outcome.value).inc()
        if outcome not in (None, TripPollOutcome.ERROR):
            polled += 1
    return polled


async def _poll_one(
    session_factory: async_sessionmaker[AsyncSession],
    provider: TripProvider,
    trip_id: uuid.UUID,
    event_id: uuid.UUID,
    moment: datetime,
) -> TripPollOutcome | None:
    """Опрашивает один рейс в своей транзакции; `None` — опрос не состоялся без ошибки.

    `None` означает, что между сканом и транзакцией рейс исчез (группа удалена параллельно),
    потерял `provider_ref` или уже не дью: считать такой пропуск ни успехом, ни ошибкой
    нельзя — данных поставщика он не касался. Ручная правка (`source=manual`) опрос не
    отменяет: у рейса остался `provider_ref`, и данные поставщика снова станут главными.
    """
    async with session_factory() as session:
        await lock_event(session, event_id)
        fresh = (
            await session.scalars(
                select(Trip)
                .where(Trip.id == trip_id)
                .options(*_WITH_LOCATIONS)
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
        try:
            ref = ProviderTripRef(
                provider_ref=fresh.provider_ref,
                mode=fresh.mode,
                number=fresh.number,
                departure_code=provider_code(
                    fresh.departure_location, fresh.mode, "departure_location_id"
                ),
                arrival_code=provider_code(
                    fresh.arrival_location, fresh.mode, "arrival_location_id"
                ),
                on_date=fresh.scheduled_departure.astimezone(
                    ZoneInfo(fresh.departure_location.timezone)
                ).date(),
                scheduled_departure=fresh.scheduled_departure,
            )
        except AppError:
            # у сохранённого рейса поставщика точки без кода быть не должно; если это всё
            # же случилось, опрос такой рейс пропускает, а не роняет весь скан
            logger.warning("Рейс поставщика без кода точки пропущен при опросе")
            _backoff_clear(trip_id)
            return None
        arrival_before = fresh.effective_arrival
        departure_before = fresh.scheduled_departure
        try:
            info = await provider.refresh(ref)
        except ProviderUnavailableError as exc:
            # имена классов безопасны, тексты чужих исключений могут содержать персональные данные
            _backoff_record(trip_id)
            logger.warning(
                "Поставщик рейсов недоступен (%s): рейс поставлен на бэкофф", type(exc).__name__
            )
            return TripPollOutcome.ERROR
        if info is None:
            # данных нет: двигаем время последнего опроса, чтобы не спрашивать чаще интервала
            fresh.updated_at = moment
            await session.commit()
            _backoff_clear(trip_id)
            return TripPollOutcome.NO_DATA
        values = _provider_values(info, moment)
        changed_fields = [
            name for name in _POLL_FIELD_ORDER if values[name] != getattr(fresh, name)
        ]
        # поставщик мог сменить uid нитки: ссылку обновляем молча, это метаданные
        fresh.provider_ref = info.provider_ref
        if not changed_fields:
            # данные совпали: только подтверждаем источник и двигаем время опроса —
            # без истории, заданий и уведомлений, чтобы тихий рейс не создавал шума
            fresh.source = TripSource.PROVIDER
            fresh.updated_at = moment
            await session.commit()
            _backoff_clear(trip_id)
            return TripPollOutcome.NO_CHANGE
        for name in changed_fields:
            setattr(fresh, name, values[name])
        # данные поставщика главные: источник рейса остаётся provider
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
        # пересчёт — только при сдвиге расчётного прибытия: смена статуса (вылет/посадка)
        # или одного планового вылета прибытие не меняет. Уведомляем также при сдвиге
        # планового вылета: к новому времени отправления нужно успеть в аэропорт
        if fresh.effective_arrival != arrival_before:
            await enqueue_reconcile(session, event_id=event_id, trip_id=trip_id)
        if (
            fresh.effective_arrival != arrival_before
            or fresh.scheduled_departure != departure_before
        ):
            await enqueue_notification(
                session, event_id=event_id, kind=NotifyKind.TRIP_CHANGED, trip_id=trip_id
            )
        await session.commit()
        _backoff_clear(trip_id)
        return TripPollOutcome.OK
