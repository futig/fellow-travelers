import { Send } from 'lucide-react';
import { useId } from 'react';
import type { ParticipantsFilters } from '../../api/admin';
import { useAdminParticipants, useAdminTransfers } from '../../api/hooks';
import type { ApplicationStatus, Trip } from '../../api/types';
import { formatDayMonth } from '../../lib/datetime';
import { formatTripNumber } from '../../lib/trip';
import { Button } from '../../ui/Button/Button';
import { EmptyState } from '../../ui/EmptyState/EmptyState';
import { Icon } from '../../ui/Icon/Icon';
import { Skeleton } from '../../ui/Skeleton/Skeleton';
import { sortParticipants, STATUS_FILTERS, transferNumbers } from './admin';
import styles from './AdminTabs.module.css';
import { CountersCard } from './CountersCard';
import { ParticipantCard } from './ParticipantCard';
import { TabError } from './TabError';

/** Подпись рейса в фильтре: «SU 1148 · 22 августа». */
function tripLabel(trip: Trip): string {
  return `${formatTripNumber(trip.number, trip.mode)} · ${formatDayMonth(trip.scheduled_departure, trip.departure_location.timezone)}`;
}

interface Props {
  eventId: string;
  filters: ParticipantsFilters;
  trips: Trip[] | undefined;
  onToggleStatus: (status: ApplicationStatus) => void;
  onTripChange: (tripId: string) => void;
  onOpenTransfer: (transferId: string) => void;
  onInvite: () => void;
}

/** Вкладка «Участники»: сводка, фильтры (уходят в API), карточки участников. */
export function ParticipantsTab({
  eventId,
  filters,
  trips,
  onToggleStatus,
  onTripChange,
  onOpenTransfer,
  onInvite,
}: Props) {
  const tripSelectId = useId();
  const { data, error, isPending, isPlaceholderData, refetch } = useAdminParticipants(
    eventId,
    filters,
  );
  const transfers = useAdminTransfers(eventId);
  const numbers = transferNumbers(transfers.data ?? []);
  const selected = new Set(filters.status ?? []);
  const filtered = selected.size > 0 || filters.trip_id !== undefined;
  // Выбранный рейс мог пропасть из списка — оставляем его в select, чтобы фильтр не потерялся.
  const unknownTrip =
    filters.trip_id !== undefined &&
    trips !== undefined &&
    !trips.some((t) => t.id === filters.trip_id);

  const filtersBlock = (
    <div className={styles.filters}>
      <fieldset className={styles.chips}>
        <legend className={styles.srOnly}>Статус заявки</legend>
        {STATUS_FILTERS.map(({ id, label }) => (
          <button
            key={id}
            type="button"
            className={`${styles.chip} ${selected.has(id) ? styles.chipActive : ''}`}
            aria-pressed={selected.has(id)}
            onClick={() => onToggleStatus(id)}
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
          value={filters.trip_id ?? ''}
          onChange={(e) => onTripChange(e.target.value)}
        >
          <option value="">Все рейсы</option>
          {trips?.map((trip) => (
            <option key={trip.id} value={trip.id}>
              {tripLabel(trip)}
            </option>
          ))}
          {unknownTrip && <option value={filters.trip_id}>Выбранный рейс</option>}
        </select>
      </div>
    </div>
  );

  if (isPending) {
    return (
      <div className={styles.tab} aria-busy="true">
        <Skeleton height={140} />
        <Skeleton height={120} count={3} />
      </div>
    );
  }
  if (!data) {
    // Ошибка без данных (в т.ч. после смены фильтров) — фильтры оставляем, чтобы можно было их сменить.
    return (
      <div className={styles.tab}>
        {filtersBlock}
        <TabError error={error} onRetry={() => void refetch()} />
      </div>
    );
  }

  const participants = sortParticipants(data.participants);
  return (
    <div className={styles.tab}>
      <CountersCard counters={data.counters} />
      {filtersBlock}
      {error && (
        <p className={styles.error} role="alert">
          Не удалось обновить список: {error.message}
        </p>
      )}
      {participants.length === 0 ? (
        filtered ? (
          <EmptyState title="Никого не нашли" text="Измените фильтры" />
        ) : (
          <>
            <EmptyState title="Пока никто не вступил" text="Отправьте приглашение участникам" />
            <Button variant="secondary" icon={<Icon icon={Send} />} onClick={onInvite}>
              Приглашение
            </Button>
          </>
        )
      ) : (
        <ul
          className={styles.list}
          aria-label="Участники"
          aria-busy={isPlaceholderData || undefined}
        >
          {participants.map((p) => (
            <li key={p.contact.user_id}>
              <ParticipantCard
                eventId={eventId}
                participant={p}
                transferNumber={
                  p.application?.transfer_id ? numbers.get(p.application.transfer_id) : undefined
                }
                onOpenTransfer={onOpenTransfer}
              />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
