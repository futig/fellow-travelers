import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { DEV_USER_LABELS, moscowDate, type DevUser } from './helpers';

/** Бэкенд E2E-стека (Vite проксирует /api на него же через 15173). */
const API_BASE = 'http://127.0.0.1:18000/api/v1';
const E2E_ENV_PATH = fileURLToPath(new URL('../.e2e/.env.e2e.local', import.meta.url));

export const MEETING_INSTRUCTION =
  'Встречаемся у стойки информации в терминале D, затем идём к парковке P1';
export const DESTINATION_WITH_COORDS = {
  address: 'Отель «Космос»',
  lat: 55.82,
  lon: 37.64,
} as const;

export interface ApiDestination {
  address: string;
  lat: number | null;
  lon: number | null;
}

export interface ApiEvent {
  id: string;
  title: string;
  starts_on: string;
  ends_on: string;
  destination: ApiDestination;
  meeting_instruction: string;
  chat_url: string | null;
  join_open: boolean;
  is_admin: boolean;
  is_participant: boolean;
}

export interface ApiLocation {
  id: string;
  kind: 'airport' | 'station';
  code: string;
  name: string;
  city: string;
  country: string;
  timezone: string;
}

export interface ApiTrip {
  id: string;
  event_id: string;
  mode: 'flight' | 'train';
  number: string;
  departure_location: ApiLocation;
  arrival_location: ApiLocation;
  scheduled_departure: string;
  scheduled_arrival: string;
  estimated_arrival: string | null;
  effective_arrival: string;
  status: string;
  source: 'manual' | 'provider';
  updated_at: string;
}

export interface ApiApplication {
  id: string;
  event_id: string;
  trip: ApiTrip;
  with_companion: boolean;
  passengers: number;
  baggage_count: number;
  max_wait_minutes: number;
  status: string;
  at_meeting_point: boolean;
  departed_at: string | null;
  transfer_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface ApiInvite {
  code: string;
  link: string;
}

/** initData пользователей читаем из сгенерированного setup-сервисом env-файла. */
let cachedInitData: Record<DevUser, string> | null = null;

function decodeBase64Url(encoded: string): string {
  const base64 = encoded.replace(/-/g, '+').replace(/_/g, '/');
  const padded = base64 + '='.repeat((4 - (base64.length % 4)) % 4);
  const binary = atob(padded);
  const bytes = Uint8Array.from(binary, (ch) => ch.charCodeAt(0));
  return new TextDecoder('utf-8', { fatal: true }).decode(bytes);
}

function loadInitData(): Record<DevUser, string> {
  if (cachedInitData) return cachedInitData;
  const text = readFileSync(E2E_ENV_PATH, 'utf8');
  const line = text.split(/\r?\n/).find((item) => item.startsWith('VITE_DEV_USERS='));
  if (!line) {
    throw new Error(`VITE_DEV_USERS не найден в ${E2E_ENV_PATH}; запустите make e2e-up`);
  }
  const parsed: unknown = JSON.parse(decodeBase64Url(line.slice('VITE_DEV_USERS='.length).trim()));
  if (!Array.isArray(parsed)) {
    throw new Error('VITE_DEV_USERS должен быть массивом пользователей');
  }
  const entries = new Map<string, string>();
  for (const item of parsed) {
    if (
      typeof item === 'object' &&
      item !== null &&
      'label' in item &&
      'init_data' in item &&
      typeof item.label === 'string' &&
      typeof item.init_data === 'string'
    ) {
      entries.set(item.label, item.init_data);
    }
  }
  const result = {} as Record<DevUser, string>;
  for (const user of Object.keys(DEV_USER_LABELS) as DevUser[]) {
    const initData = entries.get(DEV_USER_LABELS[user]);
    if (!initData) {
      throw new Error(`initData пользователя ${user} не найден в ${E2E_ENV_PATH}`);
    }
    result[user] = initData;
  }
  cachedInitData = result;
  return result;
}

/** Прямой запрос к API E2E-стека от имени dev-пользователя (для подготовки данных). */
export async function apiCall<T>(
  user: DevUser,
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  path: string,
  options: { body?: unknown; expect?: number } = {},
): Promise<T> {
  const headers: Record<string, string> = {
    Authorization: `tma ${loadInitData()[user]}`,
  };
  if (options.body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch(`${API_BASE}${path}`, {
    method,
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });
  const text = await response.text();
  const ok = options.expect === undefined ? response.ok : response.status === options.expect;
  if (!ok) {
    throw new Error(`${method} ${path} → ${response.status}: ${text}`);
  }
  return (text ? JSON.parse(text) : undefined) as T;
}

export interface CreateEventOptions {
  admin?: DevUser;
  destination?: { address: string; lat?: number | null; lon?: number | null };
  meetingInstruction?: string;
}

/** Подготовка группы через API (создатель по умолчанию — Иван/admin). */
export async function apiCreateEvent(
  title: string,
  options: CreateEventOptions = {},
): Promise<ApiEvent> {
  return apiCall<ApiEvent>(options.admin ?? 'admin', 'POST', '/events', {
    expect: 201,
    body: {
      title,
      starts_on: moscowDate(-1),
      ends_on: moscowDate(1),
      destination: options.destination ?? DESTINATION_WITH_COORDS,
      meeting_instruction: options.meetingInstruction ?? MEETING_INSTRUCTION,
    },
  });
}

export async function apiGetInvite(eventId: string, admin: DevUser = 'admin'): Promise<ApiInvite> {
  return apiCall<ApiInvite>(admin, 'GET', `/events/${eventId}/invite`, { expect: 200 });
}

export interface EventSetup {
  event: ApiEvent;
  code: string;
  title: string;
}

/** Подготовка группы и её кода приглашения через API. */
export async function apiCreateEventWithInvite(
  title: string,
  options: CreateEventOptions = {},
): Promise<EventSetup> {
  const event = await apiCreateEvent(title, options);
  const invite = await apiGetInvite(event.id, options.admin ?? 'admin');
  return { event, code: invite.code, title };
}

const locationIds = new Map<string, string>();

/** Id аэропорта/вокзала из справочника (кэшируем — справочник неизменен весь прогон). */
export async function apiLocationId(kind: 'airport' | 'station', code: string): Promise<string> {
  const key = `${kind}:${code}`;
  const cached = locationIds.get(key);
  if (cached) return cached;
  const items = await apiCall<ApiLocation[]>(
    'admin',
    'GET',
    `/locations?q=${encodeURIComponent(code)}&kind=${kind}`,
    { expect: 200 },
  );
  const found = items.find((item) => item.code === code && item.kind === kind);
  if (!found) throw new Error(`Точка ${kind} ${code} не найдена в справочнике`);
  locationIds.set(key, found.id);
  return found.id;
}

export interface CreateTripOptions {
  number: string;
  departureAt: string;
  arrivalAt: string;
  mode?: 'flight' | 'train';
  departureCode?: string;
  arrivalCode?: string;
}

/** Подготовка ручного рейса через API; время — местное время точек (без смещения). */
export async function apiCreateTrip(
  eventId: string,
  options: CreateTripOptions,
  user: DevUser = 'admin',
): Promise<ApiTrip> {
  const mode = options.mode ?? 'flight';
  const kind = mode === 'flight' ? 'airport' : 'station';
  const [departureId, arrivalId] = await Promise.all([
    apiLocationId(kind, options.departureCode ?? 'LED'),
    apiLocationId(kind, options.arrivalCode ?? 'SVO'),
  ]);
  return apiCall<ApiTrip>(user, 'POST', `/events/${eventId}/trips`, {
    expect: 201,
    body: {
      mode,
      number: options.number,
      departure_location_id: departureId,
      arrival_location_id: arrivalId,
      scheduled_departure: options.departureAt,
      scheduled_arrival: options.arrivalAt,
    },
  });
}

/** Вступление участника по коду через API (для подготовки данных). */
export async function apiJoin(code: string, user: DevUser): Promise<ApiEvent> {
  return apiCall<ApiEvent>(user, 'POST', `/invites/${code}/join`, {
    body: {},
  });
}

export interface ApplyOptions {
  with_companion?: boolean;
  baggage_count?: number;
  max_wait_minutes?: number;
  seek_companions?: boolean;
}

/** Подготовка заявки участника через API. */
export async function apiApply(
  eventId: string,
  user: DevUser,
  tripId: string,
  options: ApplyOptions = {},
): Promise<ApiApplication> {
  return apiCall<ApiApplication>(user, 'PUT', `/events/${eventId}/my-application`, {
    body: {
      trip_id: tripId,
      with_companion: options.with_companion ?? false,
      baggage_count: options.baggage_count ?? 0,
      max_wait_minutes: options.max_wait_minutes ?? 15,
      seek_companions: options.seek_companions ?? true,
    },
  });
}

/** Подготовка отметок «Я на месте» / «Уехал» через API. */
export async function apiMark(
  eventId: string,
  user: DevUser,
  marks: { at_meeting_point?: boolean; departed?: boolean },
): Promise<ApiApplication> {
  return apiCall<ApiApplication>(user, 'PUT', `/events/${eventId}/my-application/marks`, {
    body: marks,
  });
}

/** Правка рейса админом через API (например, перенос расчётного времени). */
export async function apiPatchTrip(
  tripId: string,
  body: {
    estimated_arrival?: string | null;
    scheduled_departure?: string;
    scheduled_arrival?: string;
  },
  user: DevUser = 'admin',
): Promise<ApiTrip> {
  return apiCall<ApiTrip>(user, 'PATCH', `/trips/${tripId}`, { body });
}
