import { api } from './client';
import { ensureInitData, unwrap } from './request';
import type { Location, LocationKind } from './types';

/** Поиск точек нужного вида (аэропорт или вокзал) по коду, городу или названию. */
export async function searchLocations(q: string, kind: LocationKind): Promise<Location[]> {
  ensureInitData();
  return unwrap(await api.GET('/locations', { params: { query: { q, kind } } }));
}
