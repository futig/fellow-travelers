import { Plane, PlaneTakeoff, TrainFront } from 'lucide-react';
import { describe, expect, it } from 'vitest';
import {
  arrivalActionLabel,
  arrivalPointLabel,
  arrivalTimeLabel,
  arrivesEarlierLabel,
  compactTripNumber,
  departureActionLabel,
  departurePointLabel,
  departureTimeLabel,
  estimatedArrivalHint,
  estimatedArrivalLabel,
  formatTripNumber,
  locationKindForMode,
  locationKindIcon,
  locationSearchPlaceholder,
  modeLabel,
  normalizeTripNumberInput,
  pointPlacePhrase,
  pointWord,
  tripModeIcon,
  tripNumberError,
  tripNumberPattern,
  tripNumberPlaceholder,
  tripStatusLabel,
  tripSubject,
  tripWords,
  travelModeWord,
} from './trip';

describe('trip mode helpers', () => {
  it('подписи, слова и иконки по режиму', () => {
    expect(modeLabel('flight')).toBe('Самолёт');
    expect(modeLabel('train')).toBe('Поезд');
    expect(travelModeWord('flight')).toBe('самолёт');
    expect(travelModeWord('train')).toBe('поезд');
    expect(tripSubject('flight')).toBe('рейс');
    expect(tripSubject('train')).toBe('поезд');
    expect(tripModeIcon('flight')).toBe(Plane);
    expect(tripModeIcon('train')).toBe(TrainFront);
    expect(tripWords('flight').firstPerson).toBe('Лечу');
    expect(tripWords('train').firstPerson).toBe('Еду');
    expect(tripWords('flight').secondPersonPlural).toBe('Летите');
    expect(tripWords('train').secondPersonPlural).toBe('Едете');
    expect(tripWords('flight').thirdPerson).toBe('Летит');
    expect(tripWords('train').thirdPerson).toBe('Едет');
  });

  it('точки: аэропорт для самолёта, вокзал для поезда', () => {
    expect(locationKindForMode('flight')).toBe('airport');
    expect(locationKindForMode('train')).toBe('station');
    expect(pointWord('airport')).toBe('Аэропорт');
    expect(pointWord('station')).toBe('Вокзал');
    expect(pointPlacePhrase('airport')).toBe('в аэропорту');
    expect(pointPlacePhrase('station')).toBe('на вокзале');
    expect(locationKindIcon('airport')).toBe(PlaneTakeoff);
    expect(locationKindIcon('station')).toBe(TrainFront);
    expect(locationSearchPlaceholder('airport')).toBe('Город, аэропорт или код');
    expect(locationSearchPlaceholder('station')).toBe('Город, вокзал или код');
    expect(departurePointLabel('flight')).toBe('Аэропорт вылета');
    expect(departurePointLabel('train')).toBe('Вокзал отправления');
    expect(arrivalPointLabel('flight')).toBe('Аэропорт прилёта');
    expect(arrivalPointLabel('train')).toBe('Вокзал прибытия');
    expect(departureActionLabel('train')).toBe('Отправление');
    expect(arrivalActionLabel('train')).toBe('Прибытие');
  });

  it('подписи времени и расчётного времени', () => {
    expect(departureTimeLabel('flight')).toBe('Вылет (местное время аэропорта вылета)');
    expect(departureTimeLabel('train')).toBe('Отправление (местное время вокзала отправления)');
    expect(arrivalTimeLabel('flight')).toBe('Прилёт (местное время аэропорта прилёта)');
    expect(arrivalTimeLabel('train')).toBe('Прибытие (местное время вокзала прибытия)');
    expect(estimatedArrivalLabel('flight')).toBe(
      'Расчётное время прилёта (если рейс задерживается)',
    );
    expect(estimatedArrivalLabel('train')).toBe(
      'Расчётное время прибытия (если поезд задерживается)',
    );
    expect(estimatedArrivalHint('train')).toContain('поезд прибывает по расписанию');
    expect(estimatedArrivalHint('flight')).toContain('рейс прилетает по расписанию');
    expect(tripWords('train').whenYouArrive).toBe('приедете');
  });
});

describe('trip number helpers', () => {
  it('formatTripNumber: рейс — через пробел, поезд — как есть', () => {
    expect(formatTripNumber('SU1148', 'flight')).toBe('SU 1148');
    expect(formatTripNumber('001А', 'train')).toBe('001А');
  });

  it('normalizeTripNumberInput: капсом, ведущие пробелы убраны, внутренний пробел один', () => {
    expect(normalizeTripNumberInput(' su 1148', 'flight')).toBe('SU 1148');
    expect(normalizeTripNumberInput(' 001  а', 'train')).toBe('001 А');
    // хвостовой пробел не режем: иначе нельзя набрать «SU 1234»
    expect(normalizeTripNumberInput('su ', 'flight')).toBe('SU ');
  });

  it('compactTripNumber: для отправки в API без пробелов', () => {
    expect(compactTripNumber(' su 1148 ')).toBe('SU1148');
    expect(compactTripNumber('001 а')).toBe('001А');
  });

  it('pattern и placeholder по режиму', () => {
    expect(tripNumberPattern('flight').test('SU 1148')).toBe(true);
    expect(tripNumberPattern('flight').test('001А')).toBe(false);
    expect(tripNumberPattern('train').test('001А')).toBe(true);
    expect(tripNumberPattern('train').test('7001')).toBe(true);
    expect(tripNumberPattern('train').test('SU 1148')).toBe(false);
    expect(tripNumberPlaceholder('flight')).toBe('SU 1148');
    expect(tripNumberPlaceholder('train')).toBe('001А');
    expect(tripNumberError('train')).toBe('Номер поезда — например, 001А');
  });
});

describe('tripStatusLabel', () => {
  it('статусы по режиму', () => {
    expect(tripStatusLabel('departed', 'flight')).toBe('Вылетел');
    expect(tripStatusLabel('landed', 'flight')).toBe('Прилетел');
    expect(tripStatusLabel('departed', 'train')).toBe('Отправился');
    expect(tripStatusLabel('landed', 'train')).toBe('Прибыл');
    expect(arrivesEarlierLabel('flight')).toBe('Прилетит раньше');
    expect(arrivesEarlierLabel('train')).toBe('Прибудет раньше');
  });

  it('общие статусы не зависят от режима', () => {
    for (const mode of ['flight', 'train'] as const) {
      expect(tripStatusLabel('scheduled', mode)).toBe('По расписанию');
      expect(tripStatusLabel('delayed', mode)).toBe('Задержан');
      expect(tripStatusLabel('cancelled', mode)).toBe('Отменён');
      expect(tripStatusLabel('unknown', mode)).toBe('Нет данных');
    }
  });
});
