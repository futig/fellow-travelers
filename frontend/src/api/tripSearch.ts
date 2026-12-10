import { compactTripNumber } from '../lib/trip';
import { api } from './client';
import { ensureInitData, unwrap } from './request';
import type { ProviderTrip, ProviderTripInput, TransportMode, Trip } from './types';

/** Параметры поиска рейсов и поездов у поставщика по маршруту и дате. */
export interface ProviderTripSearchParams {
  mode: TransportMode;
  departure_location_id: string;
  arrival_location_id: string;
  /** `YYYY-MM-DD` — дата отправления в поясе точки отправления. */
  date: string;
  /** Необязательный фильтр по номеру рейса или поезда. */
  number?: string;
}

/**
 * Поиск самолётов и поездов у поставщика (CAP-05). Результаты не сохраняются в группу:
 * выбранный рейс сохраняется через `saveProviderTrip`.
 * `503 TRIP_PROVIDER_UNAVAILABLE` — поставщик недоступен.
 */
export async function searchProviderTrips(
  eventId: string,
  params: ProviderTripSearchParams,
): Promise<ProviderTrip[]> {
  ensureInitData();
  const { number, ...route } = params;
  // Пустой номер не отправляем: без него поставщик вернёт все рейсы маршрута на дату.
  // В API номер уходит без пробелов, хотя в поле ввода пробел разрешён.
  const compact = number ? compactTripNumber(number) : '';
  const query = compact ? { ...route, number: compact } : route;
  return unwrap(
    await api.GET('/events/{event_id}/trips/search', {
      params: { path: { event_id: eventId }, query },
    }),
  );
}

/**
 * Сохранить выбранный рейс поставщика в группу: к поставщику не ходим, все поля
 * (включая времена) берём из preview. Повторное сохранение обновляет существующий рейс.
 */
export async function saveProviderTrip(eventId: string, input: ProviderTripInput): Promise<Trip> {
  ensureInitData();
  return unwrap(
    await api.POST('/events/{event_id}/trips/provider', {
      params: { path: { event_id: eventId } },
      body: input,
    }),
  );
}
