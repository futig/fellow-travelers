import { describe, expect, it } from 'vitest';
import {
  COORDINATES_FORMAT_ERROR,
  COORDINATES_RANGE_ERROR,
  formatCoordinates,
  parseCoordinates,
} from './coordinates';

describe('parseCoordinates', () => {
  it.each([
    ['55.9723, 37.4143', { lat: 55.9723, lon: 37.4143 }],
    [' 55.9723 37.4143 ', { lat: 55.9723, lon: 37.4143 }],
    ['55.9723;37.4143', { lat: 55.9723, lon: 37.4143 }],
    ['-33.9, -70.6', { lat: -33.9, lon: -70.6 }],
    ['90, 180', { lat: 90, lon: 180 }],
  ])('%s → координаты', (value, expected) => {
    expect(parseCoordinates(value)).toEqual({ kind: 'ok', value: expected });
  });

  it('пустая строка — координат нет', () => {
    expect(parseCoordinates('  ')).toEqual({ kind: 'empty' });
  });

  it.each(['55.9', '55.9, 37.4, 1', 'широта, долгота', '55,9, 37,4'])(
    'неверный формат: %s',
    (value) => {
      expect(parseCoordinates(value)).toEqual({
        kind: 'error',
        message: COORDINATES_FORMAT_ERROR,
      });
    },
  );

  it.each(['91, 37', '-91, 37', '55, 181', '55, -181'])('вне диапазона: %s', (value) => {
    expect(parseCoordinates(value)).toEqual({ kind: 'error', message: COORDINATES_RANGE_ERROR });
  });
});

describe('formatCoordinates', () => {
  it('координаты из API → строка поля', () => {
    expect(formatCoordinates(55.9723, 37.4143)).toBe('55.9723, 37.4143');
  });

  it.each([
    [null, 37],
    [55, null],
    [undefined, undefined],
  ])('неполные координаты → пустая строка (%s, %s)', (lat, lon) => {
    expect(formatCoordinates(lat, lon)).toBe('');
  });
});
