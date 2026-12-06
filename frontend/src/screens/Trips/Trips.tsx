import { ArrowLeft, Plus, RefreshCw } from 'lucide-react';
import { useId } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router';
import { useAdminBoard, useEvent } from '../../api/hooks';
import type { BoardTrip, Trip } from '../../api/types';
import { plural } from '../../lib/datetime';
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
  readTripFilters,
  setTripAirport,
  toggleTripStatus,
  TRIP_STATUS_FILTERS,
} from '../AdminHub/admin';
import styles from './Trips.module.css';

const PEOPLE = ['человек', 'человека', 'человек'] as const;

/** Уникальные аэропорты прилёта рейсов — для фильтра. */
function arrivalAirports(trips: readonly Trip[]): { id: string; label: string }[] {
  const byId = new Map<string, string>();
  for (const trip of trips) {
    byId.set(
      trip.arrival_location.id,
      `${trip.arrival_location.city} · ${trip.arrival_location.code}`,
    );
  }
  return [...byId.entries()]
    .map(([id, label]) => ({ id, label }))
    .sort((a, b) => a.label.localeCompare(b.label, 'ru'));
}

/** Рейсы группы и табло: расписание, статусы, количество людей и переходы. */
export function Trips() {
  const eventId = useParams().id ?? '';
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const replaceSearch = useReplaceSearch();
  const back = useBack(`/events/${eventId}/admin`);
  const event = useEvent(eventId);
  const isAdmin = event.data?.is_admin === true;
  const board = useAdminBoard(eventId, {}, { enabled: isAdmin });
  const airportSelectId = useId();
  const { status, airport } = readTripFilters(searchParams);
  const selectedStatuses = new Set(status);
  const filtered = status.length > 0 || airport !== undefined;
  const allTrips = board.data?.trips ?? [];
  const airports = arrivalAirports(allTrips.map((item) => item.trip));
  const visible = allTrips.filter(
    (item) =>
      (status.length === 0 || status.includes(item.trip.status)) &&
      (!airport || item.trip.arrival_location.id === airport),
  );
  const base = `/events/${eventId}/admin/trips`;

  if (event.isPending || (isAdmin && board.isPending)) {
    return (
      <Screen>
        <ScreenHeader eyebrow="Администратор" title="Рейсы и табло" onEyebrowClick={back} />
        <div className={styles.content} aria-busy="true">
          <Skeleton height={54} />
          <Skeleton height={160} count={2} />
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

  const add = () => void navigate(`${base}/new`);
  const refresh = () => void board.refetch();

  return (
    <Screen>
      <ScreenHeader
        eyebrow="Администратор"
        title="Рейсы и табло"
        subtitle="Расписание, статусы и количество людей"
        onEyebrowClick={back}
      />
      <div className={styles.content}>
        <Button icon={<Icon icon={Plus} />} onClick={add}>
          Добавить рейс
        </Button>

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
            <label className={styles.selectLabel} htmlFor={airportSelectId}>
              Аэропорт прилёта
            </label>
            <select
              id={airportSelectId}
              className={styles.selectInput}
              value={airport ?? ''}
              onChange={(e) => replaceSearch(setTripAirport(searchParams, e.target.value))}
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

        {visible.length === 0 ? (
          <EmptyState
            title={filtered ? 'Рейсов не нашли' : 'Рейсов пока нет'}
            text={
              filtered
                ? 'Измените фильтры или добавьте рейсы группы'
                : 'Добавьте рейсы, которыми летят участники'
            }
          />
        ) : (
          <ul className={styles.list} aria-label="Рейсы группы">
            {visible.map((item: BoardTrip) => (
              <li key={item.trip.id}>
                <article className={styles.card} aria-label={`Рейс ${item.trip.number}`}>
                  <FlightInfo
                    trip={item.trip}
                    onEdit={() => void navigate(`${base}/${item.trip.id}`)}
                    editLabel="Изменить рейс"
                  />
                  <p className={styles.people}>
                    {item.people > 0
                      ? `Ожидается ${item.people} ${plural(item.people, PEOPLE)}`
                      : 'Пока никто не выбрал рейс'}
                  </p>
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
            ))}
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
