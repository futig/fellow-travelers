import { Pencil } from 'lucide-react';
import type { TripCard } from '../../api/types';
import {
  arrivalDayShift,
  formatDayMonth,
  formatDayMonthTime,
  formatTime,
} from '../../lib/datetime';
import { formatBaggage } from '../../lib/format';
import {
  arrivalActionLabel,
  arrivesEarlierLabel,
  departureActionLabel,
  formatTripNumber,
  tripModeIcon,
  tripStatusLabel,
} from '../../lib/trip';
import { Icon } from '../Icon/Icon';
import styles from './TripInfo.module.css';

interface Props {
  trip: TripCard;
  /** Число чемоданов в строке даты; не передано — не показываем. */
  baggageCount?: number;
  /** Без собственной карточки — когда TripInfo вставляется в другую белую карточку. */
  bare?: boolean;
  /** Кнопка-карандаш рядом с номером. */
  onEdit?: () => void;
  editLabel?: string;
}

type Tone = 'success' | 'error' | 'accent';

/** Сдвиг расчётного прибытия относительно планового в мс; 0, если расчётного нет. */
function arrivalDiffMs(trip: TripCard): number {
  if (!trip.estimated_arrival) return 0;
  return new Date(trip.estimated_arrival).getTime() - new Date(trip.scheduled_arrival).getTime();
}

/** Рейс задержан: статус `delayed` или расчётное прибытие позже планового. */
export function isTripDelayed(trip: TripCard): boolean {
  return trip.status === 'delayed' || arrivalDiffMs(trip) > 0;
}

function tripStatus(trip: TripCard): { text: string; tone: Tone } | null {
  // Итоговые статусы важнее сравнения расчётного и планового времени.
  if (trip.status === 'cancelled')
    return { text: tripStatusLabel('cancelled', trip.mode), tone: 'error' };
  if (trip.status === 'landed')
    return { text: tripStatusLabel('landed', trip.mode), tone: 'success' };
  if (isTripDelayed(trip)) return { text: tripStatusLabel('delayed', trip.mode), tone: 'error' };
  if (arrivalDiffMs(trip) < 0) return { text: arrivesEarlierLabel(trip.mode), tone: 'success' };
  switch (trip.status) {
    case 'scheduled':
      return { text: tripStatusLabel('scheduled', trip.mode), tone: 'success' };
    case 'departed':
      return { text: tripStatusLabel('departed', trip.mode), tone: 'accent' };
    default:
      return { text: tripStatusLabel('unknown', trip.mode), tone: 'accent' };
  }
}

/** Карточка рейса: номер, дата, время отправления и прибытия в поясах своих точек, статус. */
export function TripInfo({ trip, baggageCount, bare = false, onEdit, editLabel }: Props) {
  const dep = trip.departure_location;
  const arr = trip.arrival_location;
  const delayed = isTripDelayed(trip);
  // Плановое время зачёркиваем, только если расчётное известно и отличается.
  const rescheduled = arrivalDiffMs(trip) !== 0;
  const shift = arrivalDayShift(
    trip.scheduled_departure,
    dep.timezone,
    trip.effective_arrival,
    arr.timezone,
  );
  const status = tripStatus(trip);
  const date = formatDayMonth(trip.scheduled_departure, dep.timezone);
  const number = formatTripNumber(trip.number, trip.mode);
  const ModeIcon = tripModeIcon(trip.mode);

  return (
    <section className={`${styles.card} ${bare ? styles.bare : ''}`} aria-label={`Рейс ${number}`}>
      <div className={styles.head}>
        <div className={styles.headText}>
          <p className={styles.number}>{number}</p>
          <p className={styles.meta}>
            {baggageCount === undefined ? date : `${date} · ${formatBaggage(baggageCount)}`}
          </p>
        </div>
        {onEdit && (
          <button
            type="button"
            className={styles.edit}
            onClick={onEdit}
            aria-label={editLabel ?? 'Изменить рейс'}
          >
            <Icon icon={Pencil} />
          </button>
        )}
      </div>

      <div className={styles.route}>
        <div className={styles.point}>
          <span className={styles.time}>
            <span className={styles.srOnly}>{departureActionLabel(trip.mode)} </span>
            {formatTime(trip.scheduled_departure, dep.timezone)}
          </span>
        </div>
        <div className={styles.line} aria-hidden="true">
          <span className={styles.rule} />
          <Icon icon={ModeIcon} className={styles.mode} />
          <span className={styles.rule} />
        </div>
        <div className={`${styles.point} ${styles.end}`}>
          <span className={`${styles.time} ${delayed ? styles.late : ''}`}>
            <span className={styles.srOnly}>{arrivalActionLabel(trip.mode)} </span>
            {formatTime(trip.effective_arrival, arr.timezone)}
            {shift > 0 && <sup className={styles.shift}>+{shift}</sup>}
          </span>
          {rescheduled && (
            <s className={styles.planned}>
              <span className={styles.srOnly}>по расписанию </span>
              {formatTime(trip.scheduled_arrival, arr.timezone)}
            </s>
          )}
        </div>
      </div>

      <div className={styles.cities}>
        <span>
          {dep.city}, {dep.code}
        </span>
        <span>
          {arr.city}, {arr.code}
        </span>
      </div>

      {status && <p className={`${styles.status} ${styles[status.tone]}`}>● {status.text}</p>}
      <p className={styles.source}>
        {trip.source === 'manual' ? (
          'Расписание внесено организатором'
        ) : (
          <>
            Данные предоставлены сервисом{' '}
            <a href="https://rasp.yandex.ru/" target="_blank" rel="noopener noreferrer">
              Яндекс.Расписания
            </a>
          </>
        )}{' '}
        · обновлено {formatDayMonthTime(trip.updated_at, arr.timezone)}
      </p>
    </section>
  );
}
