import { coordinates, type Coordinates } from './coordinates';

export interface GeocodeResult {
  coordinates: Coordinates;
  address: string | null;
}

const GEOCODE_URL = '/event-map-geocode';

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

/** `Point.pos` у Яндекса — «долгота широта» через пробел. */
function parsePos(value: unknown): Coordinates | null {
  if (typeof value !== 'string') return null;
  const parts = value.trim().split(/\s+/);
  if (parts.length !== 2) return null;
  const lon = Number(parts[0]);
  const lat = Number(parts[1]);
  return coordinates({ lat, lon });
}

function parseAddress(metaDataProperty: unknown): string | null {
  if (!isRecord(metaDataProperty)) return null;
  const meta = metaDataProperty.GeocoderMetaData;
  if (!isRecord(meta)) return null;
  if (typeof meta.text === 'string') {
    const text = meta.text.trim();
    if (text) return text;
  }
  const address = meta.Address;
  if (isRecord(address) && typeof address.formatted === 'string') {
    return address.formatted.trim() || null;
  }
  return null;
}

function parseGeocodeResponse(data: unknown): GeocodeResult | null {
  if (!isRecord(data)) return null;
  const response = data.response;
  if (!isRecord(response)) return null;
  const collection = response.GeoObjectCollection;
  if (!isRecord(collection)) return null;
  const members = collection.featureMember;
  const member = Array.isArray(members) ? members[0] : members;
  if (!isRecord(member)) return null;
  const geoObject = member.GeoObject;
  if (!isRecord(geoObject)) return null;
  const point = geoObject.Point;
  if (!isRecord(point)) return null;
  const parsed = parsePos(point.pos);
  if (!parsed) return null;
  return { coordinates: parsed, address: parseAddress(geoObject.metaDataProperty) };
}

async function requestGeocode(query: string, signal?: AbortSignal): Promise<GeocodeResult | null> {
  try {
    const response = await fetch(`${GEOCODE_URL}?${new URLSearchParams({ geocode: query })}`, {
      credentials: 'omit',
      referrerPolicy: 'origin',
      redirect: 'error',
      cache: 'no-store',
      signal,
    });
    if (!response.ok || !response.headers.get('content-type')?.toLowerCase().includes('json')) {
      return null;
    }
    let data: unknown;
    try {
      data = await response.json();
    } catch {
      return null;
    }
    return parseGeocodeResponse(data);
  } catch {
    return null;
  }
}

/** Ищет координаты по введённому адресу; `null`, если геокодер недоступен или ничего не нашёл. */
export async function geocodeAddress(
  address: string,
  signal?: AbortSignal,
): Promise<GeocodeResult | null> {
  const query = address.trim();
  if (!query) return null;
  return requestGeocode(query, signal);
}

/** Определяет адрес по точке; `null`, если геокодер недоступен или адрес не найден. */
export async function reverseGeocode(
  point: Coordinates,
  signal?: AbortSignal,
): Promise<GeocodeResult | null> {
  return requestGeocode(`${point.lon},${point.lat}`, signal);
}
