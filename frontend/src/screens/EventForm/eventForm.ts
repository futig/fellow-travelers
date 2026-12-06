import type { Event, EventCreate, EventUpdate, Point } from '../../api/types';
import { formatCoordinates, parseCoordinates } from '../../lib/coordinates';
import { isTelegramChatUrl } from '../../lib/links';

/** Значения формы группы — строки как в полях ввода. */
export interface EventFormValues {
  title: string;
  starts_on: string;
  ends_on: string;
  meeting_address: string;
  /** «Широта, долгота» для карты и Яндекс Go; пусто — координат нет. */
  meeting_coords: string;
  /** Посадка в такси там же, где сбор (`pickup_point: null`). */
  pickup_same: boolean;
  pickup_address: string;
  pickup_coords: string;
  destination_address: string;
  destination_coords: string;
  meeting_instruction: string;
  chat_url: string;
}

export type EventFormField = Exclude<keyof EventFormValues, 'pickup_same'>;
export type EventFormErrors = Partial<Record<EventFormField, string>>;

export const TITLE_MAX = 200;
export const ADDRESS_MAX = 500;
export const INSTRUCTION_MAX = 2000;

export const CHAT_URL_ERROR =
  'Укажите ссылку на чат в Telegram: https://t.me/имя_чата, https://t.me/+… или https://t.me/joinchat/…';

export const EMPTY_EVENT_FORM: EventFormValues = {
  title: '',
  starts_on: '',
  ends_on: '',
  meeting_address: '',
  meeting_coords: '',
  pickup_same: true,
  pickup_address: '',
  pickup_coords: '',
  destination_address: '',
  destination_coords: '',
  meeting_instruction: '',
  chat_url: '',
};

/**
 * Группа → значения формы. В ответе `pickup_point` уже подставлен (равен месту сбора, если не задан),
 * поэтому «посадка там же» — когда совпадают и адрес, и координаты.
 */
export function eventToForm(event: Event): EventFormValues {
  const pickup = event.pickup_point;
  const meeting = event.meeting_point;
  const same =
    pickup.address === meeting.address &&
    (pickup.lat ?? null) === (meeting.lat ?? null) &&
    (pickup.lon ?? null) === (meeting.lon ?? null);
  return {
    title: event.title,
    starts_on: event.starts_on,
    ends_on: event.ends_on,
    meeting_address: meeting.address,
    meeting_coords: formatCoordinates(meeting.lat, meeting.lon),
    pickup_same: same,
    pickup_address: same ? '' : pickup.address,
    pickup_coords: same ? '' : formatCoordinates(pickup.lat, pickup.lon),
    destination_address: event.destination.address,
    destination_coords: formatCoordinates(event.destination.lat, event.destination.lon),
    meeting_instruction: event.meeting_instruction,
    chat_url: event.chat_url ?? '',
  };
}

function required(value: string, message: string, max?: number): string | undefined {
  const v = value.trim();
  if (!v) return message;
  if (max !== undefined && v.length > max) return `Не длиннее ${max} символов`;
  return undefined;
}

/** Ошибка необязательных координат; пустое поле допустимо. */
export function coordinatesError(value: string): string | undefined {
  const parsed = parseCoordinates(value);
  return parsed.kind === 'error' ? parsed.message : undefined;
}

export const DATES_ORDER_ERROR = 'Дата окончания раньше даты начала';

/** Окончание раньше начала (обе даты заполнены). Даты `YYYY-MM-DD` сравниваются как строки. */
export function datesOrderError(
  v: Pick<EventFormValues, 'starts_on' | 'ends_on'>,
): string | undefined {
  const starts = v.starts_on.trim();
  const ends = v.ends_on.trim();
  return starts && ends && ends < starts ? DATES_ORDER_ERROR : undefined;
}

/** Проверка на клиенте; пустой объект — можно отправлять. */
export function validateEventForm(v: EventFormValues): EventFormErrors {
  const errors: EventFormErrors = {
    title: required(v.title, 'Укажите название', TITLE_MAX),
    starts_on: required(v.starts_on, 'Укажите дату начала'),
    ends_on: required(v.ends_on, 'Укажите дату окончания'),
    meeting_address: required(v.meeting_address, 'Укажите место сбора', ADDRESS_MAX),
    meeting_coords: coordinatesError(v.meeting_coords),
    pickup_address: v.pickup_same
      ? undefined
      : required(v.pickup_address, 'Укажите точку посадки', ADDRESS_MAX),
    pickup_coords: v.pickup_same ? undefined : coordinatesError(v.pickup_coords),
    destination_address: required(v.destination_address, 'Укажите адрес назначения', ADDRESS_MAX),
    destination_coords: coordinatesError(v.destination_coords),
    meeting_instruction: required(
      v.meeting_instruction,
      'Напишите инструкцию для участников',
      INSTRUCTION_MAX,
    ),
  };
  if (!errors.starts_on && !errors.ends_on) errors.ends_on = datesOrderError(v);
  const chat = v.chat_url.trim();
  if (chat && !isTelegramChatUrl(chat)) errors.chat_url = CHAT_URL_ERROR;
  return Object.fromEntries(
    Object.entries(errors).filter(([, message]) => message !== undefined),
  ) as EventFormErrors;
}

/**
 * Точка по адресу и необязательным координатам. Если адрес поменяли, старые координаты
 * к нему не относятся — форма очищает их при изменении адреса.
 */
function point(address: string, coords: string): Point {
  const parsed = parseCoordinates(coords);
  const result: Point = { address: address.trim() };
  if (parsed.kind === 'ok') {
    result.lat = parsed.value.lat;
    result.lon = parsed.value.lon;
  }
  return result;
}

export function formToCreate(v: EventFormValues): EventCreate {
  const chat = v.chat_url.trim();
  return {
    title: v.title.trim(),
    starts_on: v.starts_on,
    ends_on: v.ends_on,
    meeting_point: point(v.meeting_address, v.meeting_coords),
    pickup_point: v.pickup_same ? null : point(v.pickup_address, v.pickup_coords),
    destination: point(v.destination_address, v.destination_coords),
    meeting_instruction: v.meeting_instruction.trim(),
    chat_url: chat || null,
  };
}

/**
 * Только изменённые поля для PATCH.
 * «Посадка там же» → `pickup_point: null`, пустой чат → `chat_url: null`.
 */
export function formToUpdate(v: EventFormValues, event: Event): EventUpdate {
  const initial = eventToForm(event);
  const body: EventUpdate = {};
  const title = v.title.trim();
  if (title !== initial.title) body.title = title;
  if (v.starts_on !== initial.starts_on) body.starts_on = v.starts_on;
  if (v.ends_on !== initial.ends_on) body.ends_on = v.ends_on;

  const meeting = v.meeting_address.trim();
  const meetingCoords = v.meeting_coords.trim();
  const meetingChanged =
    meeting !== initial.meeting_address || meetingCoords !== initial.meeting_coords;
  if (meetingChanged) body.meeting_point = point(meeting, meetingCoords);

  if (v.pickup_same) {
    // Явный null: посадка следует за местом сбора, в том числе после его изменения.
    if (!initial.pickup_same || meetingChanged) body.pickup_point = null;
  } else {
    const pickup = v.pickup_address.trim();
    const pickupCoords = v.pickup_coords.trim();
    if (
      initial.pickup_same ||
      pickup !== initial.pickup_address ||
      pickupCoords !== initial.pickup_coords
    ) {
      body.pickup_point = point(pickup, pickupCoords);
    }
  }

  const destination = v.destination_address.trim();
  const destinationCoords = v.destination_coords.trim();
  if (
    destination !== initial.destination_address ||
    destinationCoords !== initial.destination_coords
  ) {
    body.destination = point(destination, destinationCoords);
  }
  const instruction = v.meeting_instruction.trim();
  if (instruction !== initial.meeting_instruction) body.meeting_instruction = instruction;
  const chat = v.chat_url.trim();
  if (chat !== initial.chat_url) body.chat_url = chat || null;
  return body;
}

const API_FIELD_TO_FORM: Record<string, EventFormField> = {
  title: 'title',
  starts_on: 'starts_on',
  ends_on: 'ends_on',
  meeting_point: 'meeting_address',
  'meeting_point.lat': 'meeting_coords',
  'meeting_point.lon': 'meeting_coords',
  pickup_point: 'pickup_address',
  'pickup_point.lat': 'pickup_coords',
  'pickup_point.lon': 'pickup_coords',
  destination: 'destination_address',
  'destination.lat': 'destination_coords',
  'destination.lon': 'destination_coords',
  meeting_instruction: 'meeting_instruction',
  chat_url: 'chat_url',
};

/**
 * `details.fields` из 422 → ошибки полей формы. Сначала ищем полный ключ (координаты),
 * затем первый сегмент пути (`meeting_point.address`).
 */
export function apiFieldsToForm(fields: Record<string, string> | undefined): EventFormErrors {
  const errors: EventFormErrors = {};
  for (const [key, message] of Object.entries(fields ?? {})) {
    const field = API_FIELD_TO_FORM[key] ?? API_FIELD_TO_FORM[key.split('.')[0] ?? ''] ?? undefined;
    if (field && !errors[field]) errors[field] = message;
  }
  return errors;
}
