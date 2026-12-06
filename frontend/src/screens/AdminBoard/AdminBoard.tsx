import { ArrowLeft, RefreshCw } from 'lucide-react';
import { useId } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router';
import type { BoardFilters } from '../../api/admin';
import { useAdminBoard, useAdminParticipants, useEvent, useTrips } from '../../api/hooks';
import type { BoardTrip, Trip } from '../../api/types';
import { formatDateRange, formatDayMonth, plural } from '../../lib/datetime';
import { formatFlightNumber, formatName } from '../../lib/format';
import { useBack, useReplaceSearch } from '../../lib/useBack';
import { Button } from '../../ui/Button/Button';
import { EmptyState } from '../../ui/EmptyState/EmptyState';
import { FlightInfo } from '../../ui/FlightInfo/FlightInfo';
import { Icon } from '../../ui/Icon/Icon';
import { Screen } from '../../ui/Screen/Screen';
import { ScreenHeader } from '../../ui/ScreenHeader/ScreenHeader';
import { Skeleton } from '../../ui/Skeleton/Skeleton';
import { EventErrorScreen, NotAdminScreen } from '../ErrorScreen/EventErrorScreen';
import {
  readBoardFilters,
  setBoardAirport,
  setBoardTrip,
  toggleTripStatus,
  TRIP_STATUS_FILTERS,
} from '../AdminHub/admin';
import { CountersCard } from '../AdminHub/CountersCard';
import styles from './AdminBoard.module.css';

const PEOPLE = ['человек', 'человека', 'человек'] as const;

function airportLabel(trip: Trip): string {
  return `${trip.arrival_location.city} · ${trip.arrival_location.code}`;
}

function tripLabel(trip: Trip): string {
  return `${formatFlightNumber(trip.number)} · ${formatDayMonth(trip.scheduled_departure, trip.departure_location.timezone)}`;
}

/** Уникальные аэропорты прилёта рейсов группы — для фильтра табло. */
function arrivalAirports(trips: readonly Trip[]): { id: string; label: string }[] {
  const byId = new Map<string, string>();
  for (const trip of trips) byId.set(trip.arrival_location.id, airportLabel(trip));
  return [...byId.entries()]
    .map(([id, label]) => ({ id, label }))
    .sort((a, b) => a.label.localeCompare(b.label, 'ru'));
}

/** Имена людей на рейсе: первые три, остальные — «и ещё N». */
function peopleNames(item: BoardTrip, namesById: Map<string, string>): string {
  const names = item.application_ids
    .map((id) => namesById.get(id))
    .filter((name): name is string => name !== undefined);
  if (names.length === 0) return '';
  const shown = names.slice(0, 3).join(', ');
  const rest = names.length - 3;
  return rest > 0 ? `${shown} и ещё ${rest}` : shown;
}

export function AdminBoard() {
  const eventId = useParams().id ?? '';
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const replaceSearch = useReplaceSearch();
  const back = useBack(`/events/${eventId}/admin`);
  const { status, airport, trip: tripFilter } = readBoardFilters(searchParams);
  const filters: BoardFilters = {};
  if (status.length > 0) filters.trip_status = status;
  if (airport) filters.arrival_location_id = airport;

  const event = useEvent(eventId);
  const isAdmin = event.data?.is_admin === true;
  const trips = useTrips(eventId);
  const board = useAdminBoard(eventId, filters, { enabled: isAdmin });
  const participants = useAdminParticipants(eventId, {}, { enabled: isAdmin });
  const airportSelectId = useId();
  const tripSelectId = useId();
  const airports = arrivalAirports(trips.data ?? []);
  const selectedStatuses = new Set(status);
  const filtered = status.length > 0 || airport !== undefined || tripFilter !== undefined;
  const sortedTrips = [...(trips.data ?? [])].sort(
    (a, b) => Date.parse(a.scheduled_departure) - Date.parse(b.scheduled_departure),
  );
  const boardTrips =
    board.data?.trips.filter((item) => !tripFilter || item.trip.id === tripFilter) ?? [];
  const namesById = new Map(
    (participants.data?.participants ?? []).flatMap((p) =>
      p.application
        ? [[p.application.id, formatName(p.contact.first_name, p.contact.last_name)] as const]
        : [],
    ),
  );

  if (event.isPending || (isAdmin && board.isPending)) {
    return (
      <Screen>
        <ScreenHeader eyebrow="Администратор" title="Табло рейсов" onEyebrowClick={back} />
        <div className={styles.content} aria-busy="true">
          <Skeleton height={140} />
          <Skeleton height={180} count={2} />
        </div>
      </Screen>
    );
  }
  const error = event.error ?? board.error;
  if (error) {
    const retry = () => void (event.error ? event.refetch() : board.refetch());
    return <EventErrorScreen error={error} eventId={eventId} onRetry={retry} />;
  }
  const loadedEvent = event.data;
  if (!loadedEvent) return null;
  if (!loadedEvent.is_admin) return <NotAdminScreen eventId={eventId} />;

  const refresh = () => {
    void board.refetch();
    void trips.refetch();
    void participants.refetch();
  };

  return (
    <Screen>
      <ScreenHeader
        eyebrow="Администратор"
        title="Табло рейсов"
        subtitle={`${loadedEvent.title} · ${formatDateRange(loadedEvent.starts_on, loadedEvent.ends_on)}`}
        onEyebrowClick={back}
      />
      <div className={styles.content}>
        {board.data && <CountersCard counters={board.data.counters} />}
        <p className={styles.caption}>
          Сводка — по всей группе, фильтры меняют только список рейсов
        </p>

        <div className={styles.filters}>
          <fieldset className={styles.chips}>
            <legend className={styles.srOnly}>Статус рейса</legend>
            {TRIP_STATUS_FILTERS.map(({ id, label }) => (
              <button
                key={id}
                type="button"
                className={`${styles.chip} ${selectedStatuses.has(id) ? styles.chipActive : ''}`}
                aria-pressed={selectedStatuses.has(id)}
                onClick={() => replaceSearch(toggleTripStatus(searchParams, id))}
              >
                {label}
              </button>
            ))}
          </fieldset>
          <div className={styles.select}>
            <label className={styles.selectLabel} htmlFor={tripSelectId}>
              Рейс
            </label>
            <select
              id={tripSelectId}
              className={styles.selectInput}
              value={tripFilter ?? ''}
              onChange={(e) => replaceSearch(setBoardTrip(searchParams, e.target.value))}
            >
              <option value="">Все рейсы</option>
              {sortedTrips.map((trip) => (
                <option key={trip.id} value={trip.id}>
                  {tripLabel(trip)}
                </option>
              ))}
              {tripFilter && !sortedTrips.some((trip) => trip.id === tripFilter) && (
                <option value={tripFilter}>Выбранный рейс</option>
              )}
            </select>
          </div>
          <div className={styles.select}>
            <label className={styles.selectLabel} htmlFor={airportSelectId}>
              Аэропорт прилёта
            </label>
            <select
              id={airportSelectId}
              className={styles.selectInput}
              value={airport ?? ''}
              onChange={(e) => replaceSearch(setBoardAirport(searchParams, e.target.value))}
            >
              <option value="">Все аэропорты</option>
              {airports.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.label}
                </option>
              ))}
              {airport && !airports.some((item) => item.id === airport) && (
                <option value={airport}>Выбранный аэропорт</option>
              )}
            </select>
          </div>
        </div>

        {boardTrips.length === 0 ? (
          <EmptyState
            title={filtered ? 'Рейсов не нашли' : 'Рейсов пока нет'}
            text={
              filtered
                ? 'Измените фильтры или добавьте рейсы группы'
                : 'Добавьте рейсы, которыми летят участники'
            }
          />
        ) : (
          <ul className={styles.list} aria-label="Рейсы табло">
            {boardTrips.map((item) => {
              const names = peopleNames(item, namesById);
              return (
                <li key={item.trip.id}>
                  <article className={styles.card} aria-label={`Рейс ${item.trip.number}`}>
                    <FlightInfo trip={item.trip} />
                    <p className={styles.people}>
                      Ожидается {item.people} {plural(item.people, PEOPLE)}
                    </p>
                    {names && <p className={styles.caption}>{names}</p>}
                    <Button
                      variant="secondary"
                      onClick={() =>
                        void navigate(
                          `/events/${eventId}/admin?tab=participants&trip=${item.trip.id}`,
                        )
                      }
                    >
                      Участники рейса
                    </Button>
                  </article>
                </li>
              );
            })}
          </ul>
        )}
        <div className={styles.footer}>
          <Button
            variant="secondary"
            icon={<Icon icon={RefreshCw} />}
            onClick={refresh}
            disabled={board.isFetching}
          >
            Обновить
          </Button>
          <Button variant="secondary" icon={<Icon icon={ArrowLeft} />} onClick={back}>
            К управлению группой
          </Button>
        </div>
      </div>
    </Screen>
  );
}
