import type { Location, Trip, TripInput, TripUpdate } from '../../api/types';
import { isoToLocalInput, localInputToApi } from '../../lib/datetime';
import {
  arrivalPointLabel,
  departurePointLabel,
  formatTripNumber,
  normalizeTripNumberInput,
  tripNumberError,
  tripNumberPattern,
  type TripMode,
  tripWords,
} from '../../lib/trip';

/** Значения формы рейса; время — как в `<input type="datetime-local">`, в поясе своей точки. */
export interface TripFormValues {
  mode: TripMode;
  number: string;
  departure: Location | null;
  arrival: Location | null;
  departure_at: string;
  arrival_at: string;
  /** Расчётное прибытие (только при правке); пусто — по расписанию. */
  estimated_at: string;
}

export type TripFormField = keyof TripFormValues;
export type TripFormErrors = Partial<Record<TripFormField, string>>;

export const TRIP_NUMBER_MAX = 9;

export const EMPTY_TRIP_FORM: TripFormValues = {
  mode: 'flight',
  number: '',
  departure: null,
  arrival: null,
  departure_at: '',
  arrival_at: '',
  estimated_at: '',
};

export function tripToForm(trip: Trip): TripFormValues {
  const arrTz = trip.arrival_location.timezone;
  return {
    mode: trip.mode,
    number: formatTripNumber(trip.number, trip.mode),
    departure: trip.departure_location,
    arrival: trip.arrival_location,
    departure_at: isoToLocalInput(trip.scheduled_departure, trip.departure_location.timezone),
    arrival_at: isoToLocalInput(trip.scheduled_arrival, arrTz),
    estimated_at: trip.estimated_arrival ? isoToLocalInput(trip.estimated_arrival, arrTz) : '',
  };
}

export function validateTripForm(v: TripFormValues): TripFormErrors {
  const errors: TripFormErrors = {};
  const words = tripWords(v.mode);
  const number = v.number.trim();
  if (!number) {
    errors.number = `Укажите номер ${v.mode === 'flight' ? 'рейса' : 'поезда'}`;
  } else if (!tripNumberPattern(v.mode).test(number)) {
    errors.number = tripNumberError(v.mode);
  }
  if (!v.departure) errors.departure = `Выберите ${departurePointLabel(v.mode).toLowerCase()}`;
  if (!v.arrival) errors.arrival = `Выберите ${arrivalPointLabel(v.mode).toLowerCase()}`;
  else if (v.departure && v.departure.id === v.arrival.id) {
    errors.arrival =
      v.mode === 'flight'
        ? 'Аэропорт прилёта совпадает с аэропортом вылета'
        : 'Вокзал прибытия совпадает с вокзалом отправления';
  }
  if (!localInputToApi(v.departure_at))
    errors.departure_at = `Укажите время ${words.departureGenitive}`;
  if (!localInputToApi(v.arrival_at)) errors.arrival_at = `Укажите время ${words.arrivalGenitive}`;
  if (v.estimated_at && !localInputToApi(v.estimated_at)) {
    errors.estimated_at = 'Укажите время полностью или очистите поле';
  }
  return errors;
}

/** Тело POST; вызывать только для прошедших проверку значений. */
export function formToTripInput(v: TripFormValues): TripInput {
  return {
    mode: v.mode,
    number: normalizeTripNumberInput(v.number, v.mode),
    departure_location_id: v.departure?.id ?? '',
    arrival_location_id: v.arrival?.id ?? '',
    scheduled_departure: localInputToApi(v.departure_at) ?? '',
    scheduled_arrival: localInputToApi(v.arrival_at) ?? '',
  };
}

/**
 * Только изменённые поля для PATCH. Вид транспорта не меняется, поэтому `mode` не отправляем.
 * Время без смещения бэкенд трактует в поясе точки, а непереданное время не трогает — поэтому при
 * смене точки отправляем и её время: введённое «08:40» должно остаться 08:40 по новой точке.
 */
export function formToTripUpdate(v: TripFormValues, trip: Trip): TripUpdate {
  const initial = tripToForm(trip);
  const body: TripUpdate = {};
  const number = normalizeTripNumberInput(v.number, trip.mode);
  if (number !== trip.number) body.number = number;

  const departureChanged = v.departure?.id !== trip.departure_location.id;
  const arrivalChanged = v.arrival?.id !== trip.arrival_location.id;
  if (departureChanged && v.departure) body.departure_location_id = v.departure.id;
  if (arrivalChanged && v.arrival) body.arrival_location_id = v.arrival.id;

  if (departureChanged || v.departure_at !== initial.departure_at) {
    body.scheduled_departure = localInputToApi(v.departure_at) ?? '';
  }
  if (arrivalChanged || v.arrival_at !== initial.arrival_at) {
    body.scheduled_arrival = localInputToApi(v.arrival_at) ?? '';
  }
  if (v.estimated_at !== initial.estimated_at || (arrivalChanged && v.estimated_at)) {
    body.estimated_arrival = v.estimated_at ? localInputToApi(v.estimated_at) : null;
  }
  return body;
}

const API_FIELD_TO_FORM: Record<string, TripFormField> = {
  number: 'number',
  departure_location_id: 'departure',
  arrival_location_id: 'arrival',
  scheduled_departure: 'departure_at',
  scheduled_arrival: 'arrival_at',
  estimated_arrival: 'estimated_at',
};

/** `details.fields` из 422 → ошибки полей формы рейса. */
export function apiFieldsToTripForm(fields: Record<string, string> | undefined): TripFormErrors {
  const errors: TripFormErrors = {};
  for (const [key, message] of Object.entries(fields ?? {})) {
    const field = API_FIELD_TO_FORM[key.split('.')[0] ?? ''];
    if (field && !errors[field]) errors[field] = message;
  }
  return errors;
}
