import { Plane, PlaneTakeoff, TrainFront, type LucideIcon } from 'lucide-react';
import type { LocationKind, Trip, TripStatus } from '../api/types';
import { formatFlightNumber } from './format';

/** Вид транспорта рейса: `flight` — самолёт, `train` — поезд. */
export type TripMode = Trip['mode'];

/** Порядок переключателя «Самолёт / Поезд». */
export const TRIP_MODES: readonly TripMode[] = ['flight', 'train'];

/** «Самолёт» / «Поезд» — для переключателя вида транспорта. */
export function modeLabel(mode: TripMode): string {
  return mode === 'flight' ? 'Самолёт' : 'Поезд';
}

/** Иконка вида транспорта для карточек и списков. */
export function tripModeIcon(mode: TripMode): LucideIcon {
  return mode === 'flight' ? Plane : TrainFront;
}

/** «самолёт» / «поезд» — для общего текста. */
export function travelModeWord(mode: TripMode): string {
  return mode === 'flight' ? 'самолёт' : 'поезд';
}

/** «рейс» / «поезд» — когда речь о самом рейсе. */
export function tripSubject(mode: TripMode): string {
  return mode === 'flight' ? 'рейс' : 'поезд';
}

/** Номер рейса как в контракте: самолёт — «SU 1148», поезд — как хранится («001А»). */
export function formatTripNumber(number: string, mode: TripMode): string {
  return mode === 'flight' ? formatFlightNumber(number) : number;
}

/**
 * Ввод номера: верхний регистр, ведущие пробелы убираем, несколько подряд — один.
 * Хвостовой пробел сохраняем, иначе нельзя набрать «SU 1234». Транслитерацию поезда делает бэкенд.
 */
export function normalizeTripNumberInput(value: string, mode: TripMode): string {
  // Режим пока не меняет нормализацию: для поезда допустимы и кириллица, и латиница.
  void mode;
  return value.replace(/^\s+/, '').replace(/\s+/g, ' ').toUpperCase();
}

/** Номер для отправки в API: верхний регистр без пробелов (бэкенд принимает и с пробелом). */
export function compactTripNumber(value: string): string {
  return value.replace(/\s+/g, '').toUpperCase();
}

const FLIGHT_NUMBER_RE = /^[A-Za-z0-9]{2,3}\s?\d{1,5}$/;
const TRAIN_NUMBER_RE = /^\d{3,4}\s?[A-Za-zА-Яа-яЁё]?$/;

/** Формат номера из контракта — по виду транспорта. */
export function tripNumberPattern(mode: TripMode): RegExp {
  return mode === 'flight' ? FLIGHT_NUMBER_RE : TRAIN_NUMBER_RE;
}

/** Пример номера для placeholder и подсказки. */
export function tripNumberPlaceholder(mode: TripMode): string {
  return mode === 'flight' ? 'SU 1148' : '001А';
}

/** Подпись поля номера: «Номер рейса» / «Номер поезда». */
export function tripNumberLabel(mode: TripMode): string {
  return mode === 'flight' ? 'Номер рейса' : 'Номер поезда';
}

/** Ошибка формата номера: «Номер рейса — например, SU 1148» / «Номер поезда — например, 001А». */
export function tripNumberError(mode: TripMode): string {
  return `${tripNumberLabel(mode)} — например, ${tripNumberPlaceholder(mode)}`;
}

/** Какие точки искать: для самолёта — аэропорты, для поезда — вокзалы. */
export function locationKindForMode(mode: TripMode): LocationKind {
  return mode === 'flight' ? 'airport' : 'station';
}

/** «Аэропорт» / «Вокзал». */
export function pointWord(kind: LocationKind): string {
  return kind === 'airport' ? 'Аэропорт' : 'Вокзал';
}

/** Иконка точки: самолёт для аэропорта, поезд для вокзала. */
export function locationKindIcon(kind: LocationKind): LucideIcon {
  return kind === 'airport' ? PlaneTakeoff : TrainFront;
}

/** Placeholder поиска точки: «Город, аэропорт или код» / «Город, вокзал или код». */
export function locationSearchPlaceholder(kind: LocationKind): string {
  return `Город, ${kind === 'airport' ? 'аэропорт' : 'вокзал'} или код`;
}

/** «в аэропорту» / «на вокзале». */
export function pointPlacePhrase(kind: LocationKind): string {
  return kind === 'airport' ? 'в аэропорту' : 'на вокзале';
}

/** «аэропорта» / «вокзала» — родительный падеж для подписей. */
export function pointWordGenitive(kind: LocationKind): string {
  return kind === 'airport' ? 'аэропорта' : 'вокзала';
}

/** Слова, зависящие от вида транспорта. */
export interface TripWords {
  /** «вылет» / «отправление». */
  departure: string;
  /** «вылета» / «отправления». */
  departureGenitive: string;
  /** «прилёт» / «прибытие». */
  arrival: string;
  /** «прилёта» / «прибытия». */
  arrivalGenitive: string;
  /** «Летит» / «Едет». */
  thirdPerson: string;
  /** «Летите» / «Едете». */
  secondPersonPlural: string;
  /** «Лечу» / «Еду». */
  firstPerson: string;
  /** «Прилетел» / «Прибыл». */
  arrivedPast: string;
  /** «Вылетел» / «Отправился». */
  departedPast: string;
  /** «Прилетит» / «Прибудет». */
  willArrive: string;
  /** «прилетает» / «прибывает». */
  arrivesPresent: string;
  /** «прилетите» / «приедете». */
  whenYouArrive: string;
}

const FLIGHT_WORDS: TripWords = {
  departure: 'вылет',
  departureGenitive: 'вылета',
  arrival: 'прилёт',
  arrivalGenitive: 'прилёта',
  thirdPerson: 'Летит',
  secondPersonPlural: 'Летите',
  firstPerson: 'Лечу',
  arrivedPast: 'Прилетел',
  departedPast: 'Вылетел',
  willArrive: 'Прилетит',
  arrivesPresent: 'прилетает',
  whenYouArrive: 'прилетите',
};

const TRAIN_WORDS: TripWords = {
  departure: 'отправление',
  departureGenitive: 'отправления',
  arrival: 'прибытие',
  arrivalGenitive: 'прибытия',
  thirdPerson: 'Едет',
  secondPersonPlural: 'Едете',
  firstPerson: 'Еду',
  arrivedPast: 'Прибыл',
  departedPast: 'Отправился',
  willArrive: 'Прибудет',
  arrivesPresent: 'прибывает',
  whenYouArrive: 'приедете',
};

/** Слова по виду транспорта: «вылет/отправление», «летит/едет» и т.п. */
export function tripWords(mode: TripMode): TripWords {
  return mode === 'flight' ? FLIGHT_WORDS : TRAIN_WORDS;
}

function upperFirst(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** «Аэропорт вылета» / «Вокзал отправления». */
export function departurePointLabel(mode: TripMode): string {
  return `${pointWord(locationKindForMode(mode))} ${tripWords(mode).departureGenitive}`;
}

/** «Аэропорт прилёта» / «Вокзал прибытия». */
export function arrivalPointLabel(mode: TripMode): string {
  return `${pointWord(locationKindForMode(mode))} ${tripWords(mode).arrivalGenitive}`;
}

/** «Вылет (местное время аэропорта вылета)» / «Отправление (местное время вокзала отправления)». */
export function departureTimeLabel(mode: TripMode): string {
  const words = tripWords(mode);
  const kind = pointWordGenitive(locationKindForMode(mode));
  return `${upperFirst(words.departure)} (местное время ${kind} ${words.departureGenitive})`;
}

/** «Прилёт (местное время аэропорта прилёта)» / «Прибытие (местное время вокзала прибытия)». */
export function arrivalTimeLabel(mode: TripMode): string {
  const words = tripWords(mode);
  const kind = pointWordGenitive(locationKindForMode(mode));
  return `${upperFirst(words.arrival)} (местное время ${kind} ${words.arrivalGenitive})`;
}

/** «Расчётное время прилёта (если рейс задерживается)» / «…прибытия (если поезд задерживается)». */
export function estimatedArrivalLabel(mode: TripMode): string {
  const words = tripWords(mode);
  return `Расчётное время ${words.arrivalGenitive} (если ${tripSubject(mode)} задерживается)`;
}

/** Подсказка под расчётным временем. */
export function estimatedArrivalHint(mode: TripMode): string {
  const words = tripWords(mode);
  return `Необязательно. Очистите поле, если ${tripSubject(mode)} ${words.arrivesPresent} по расписанию`;
}

/** «Прилетит раньше» / «Прибудет раньше». */
export function arrivesEarlierLabel(mode: TripMode): string {
  return `${tripWords(mode).willArrive} раньше`;
}

/** «Вылет» / «Отправление» — действие в начале маршрута. */
export function departureActionLabel(mode: TripMode): string {
  return upperFirst(tripWords(mode).departure);
}

/** «Прилёт» / «Прибытие» — действие в конце маршрута. */
export function arrivalActionLabel(mode: TripMode): string {
  return upperFirst(tripWords(mode).arrival);
}

/** Статус рейса по-русски с учётом вида транспорта. */
export function tripStatusLabel(status: TripStatus, mode: TripMode): string {
  const words = tripWords(mode);
  switch (status) {
    case 'scheduled':
      return 'По расписанию';
    case 'delayed':
      return 'Задержан';
    case 'departed':
      return words.departedPast;
    case 'landed':
      return words.arrivedPast;
    case 'cancelled':
      return 'Отменён';
    case 'unknown':
      return 'Нет данных';
  }
}
