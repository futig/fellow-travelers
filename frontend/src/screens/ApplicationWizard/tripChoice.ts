import type { Trip } from '../../api/types';

const collator = new Intl.Collator('ru');

function byDeparture(a: Trip, b: Trip): number {
  return Date.parse(a.scheduled_departure) - Date.parse(b.scheduled_departure);
}

function uniqueSorted(values: string[]): string[] {
  return [...new Set(values)].sort(collator.compare);
}

/** Города отправления по алфавиту, без повторов. */
export function departureCities(trips: Trip[]): string[] {
  return uniqueSorted(trips.map((t) => t.departure_location.city));
}

/** Города прибытия по алфавиту, без повторов. */
export function arrivalCities(trips: Trip[]): string[] {
  return uniqueSorted(trips.map((t) => t.arrival_location.city));
}

/** Рейсы из города по времени отправления. */
export function tripsFromCity(trips: Trip[], city: string): Trip[] {
  return trips.filter((t) => t.departure_location.city === city).sort(byDeparture);
}
