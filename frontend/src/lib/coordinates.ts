/** Координаты точки в формате, который принимает контракт (`Point.lat`, `Point.lon`). */
export interface Coordinates {
  lat: number;
  lon: number;
}

export type CoordinatesParse =
  { kind: 'empty' } | { kind: 'ok'; value: Coordinates } | { kind: 'error'; message: string };

const NUMBER_RE = /^[-+]?(?:\d+(?:\.\d+)?|\.\d+)$/;

export const COORDINATES_FORMAT_ERROR =
  'Напишите широту и долготу через запятую, например 55.9723, 37.4143';
export const COORDINATES_RANGE_ERROR = 'Широта от -90 до 90, долгота от -180 до 180';

/** `55.9723, 37.4143` → координаты; пустая строка — `empty`, мусор — `error`. */
export function parseCoordinates(value: string): CoordinatesParse {
  const trimmed = value.trim();
  if (!trimmed) return { kind: 'empty' };
  const parts = trimmed.split(/[\s,;]+/).filter(Boolean);
  if (parts.length !== 2) return { kind: 'error', message: COORDINATES_FORMAT_ERROR };
  const [latText, lonText] = parts;
  if (!NUMBER_RE.test(latText ?? '') || !NUMBER_RE.test(lonText ?? '')) {
    return { kind: 'error', message: COORDINATES_FORMAT_ERROR };
  }
  const lat = Number(latText);
  const lon = Number(lonText);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) {
    return { kind: 'error', message: COORDINATES_FORMAT_ERROR };
  }
  if (lat < -90 || lat > 90 || lon < -180 || lon > 180) {
    return { kind: 'error', message: COORDINATES_RANGE_ERROR };
  }
  return { kind: 'ok', value: { lat, lon } };
}

/** Координаты из ответа API → строка для поля ввода; `null`/неполные координаты — пустая строка. */
export function formatCoordinates(lat: number | null | undefined, lon: number | null | undefined) {
  if (lat === null || lat === undefined || lon === null || lon === undefined) return '';
  return `${lat}, ${lon}`;
}
