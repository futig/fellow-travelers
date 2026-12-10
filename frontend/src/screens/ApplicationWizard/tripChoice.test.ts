import { describe, expect, it } from 'vitest';
import { GDZ, SVO, makeTrip } from '../../test/fixtures';
import { arrivalCities, departureCities, tripsFromCity } from './tripChoice';

const SVX = {
  ...SVO,
  id: 'svx',
  code: 'SVX',
  city: 'Екатеринбург',
  timezone: 'Asia/Yekaterinburg',
};
const AER = { ...GDZ, id: 'aer', code: 'AER', city: 'Сочи' };

describe('tripChoice', () => {
  it('города отправления и прибытия: уникальные, по алфавиту', () => {
    const trips = [
      makeTrip({ id: 'a' }),
      makeTrip({ id: 'b', departure_location: SVX }),
      makeTrip({ id: 'c', arrival_location: AER }),
    ];
    expect(departureCities(trips)).toEqual(['Екатеринбург', 'Москва']);
    expect(arrivalCities(trips)).toEqual(['Геленджик', 'Сочи']);
  });

  it('рейсы из города — по времени отправления', () => {
    const late = makeTrip({ id: 'late', scheduled_departure: '2026-08-22T13:00:00+03:00' });
    const early = makeTrip({ id: 'early', scheduled_departure: '2026-08-22T06:00:00+03:00' });
    const other = makeTrip({ id: 'other', departure_location: SVX });
    expect(tripsFromCity([late, other, early], 'Москва').map((t) => t.id)).toEqual([
      'early',
      'late',
    ]);
  });
});
