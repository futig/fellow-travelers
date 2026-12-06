import { api } from './client';
import { ensureInitData, unwrap } from './request';
import type { Trip } from './types';

/**
 * Поиск рейса у поставщика по номеру и дате вылета (MVP, CAP-05).
 * Найденные рейсы сохраняются в группу, поэтому их сразу можно выбрать в заявке.
 * `503 FLIGHT_PROVIDER_UNAVAILABLE` — поставщик недоступен, ручные рейсы остаются.
 */
export async function searchFlights(
  eventId: string,
  number: string,
  date: string,
): Promise<Trip[]> {
  ensureInitData();
  return unwrap(
    await api.GET('/flights/search', {
      params: { query: { event_id: eventId, number, date } },
    }),
  );
}
