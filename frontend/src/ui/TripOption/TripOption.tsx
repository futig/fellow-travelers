import type { components } from '../../api/schema';
import { arrivalDayShift, formatDayMonth, formatTime } from '../../lib/datetime';
import { formatTripNumber, tripModeIcon } from '../../lib/trip';
import { Icon } from '../Icon/Icon';
import { Option } from '../Option/Option';
import styles from './TripOption.module.css';

type Trip = components['schemas']['Trip'];

interface Props {
  trip: Trip;
  onClick?: () => void;
  disabled?: boolean;
  /** Добавить к номеру дату отправления («SU 1148 · 22 августа») — для списков рейсов на разные дни. */
  withDate?: boolean;
}

/** Строка маршрута «06:40 SVO → 10:40 GDZ» (+1 при прибытии на следующие сутки). */
export function tripRoute(trip: Trip): string {
  const dep = trip.departure_location;
  const arr = trip.arrival_location;
  const shift = arrivalDayShift(
    trip.scheduled_departure,
    dep.timezone,
    trip.effective_arrival,
    arr.timezone,
  );
  const route =
    `${formatTime(trip.scheduled_departure, dep.timezone)} ${dep.code} → ` +
    `${formatTime(trip.effective_arrival, arr.timezone)} ${arr.code}`;
  return shift > 0 ? `${route} +${shift}` : route;
}

/** Опция выбора рейса: номер и маршрут шрифтом Martian Mono. */
export function TripOption({ trip, onClick, disabled, withDate = false }: Props) {
  const number = formatTripNumber(trip.number, trip.mode);
  const date = formatDayMonth(trip.scheduled_departure, trip.departure_location.timezone);
  const ModeIcon = tripModeIcon(trip.mode);
  return (
    <Option
      leading={<Icon icon={ModeIcon} size={24} />}
      title={withDate ? `${number} · ${date}` : number}
      subtitle={<span className={styles.route}>{tripRoute(trip)}</span>}
      onClick={onClick}
      disabled={disabled}
    />
  );
}
