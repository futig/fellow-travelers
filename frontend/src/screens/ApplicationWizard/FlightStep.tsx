import { ArrowLeft, ArrowRight } from 'lucide-react';
import { isApiErrorCode } from '../../api/errors';
import { useSearchFlights, useTrips } from '../../api/hooks';
import type { Trip } from '../../api/types';
import { formatDayMonth } from '../../lib/datetime';
import { formatFlightNumber } from '../../lib/format';
import { Button } from '../../ui/Button/Button';
import { EmptyState } from '../../ui/EmptyState/EmptyState';
import { FlightInfo } from '../../ui/FlightInfo/FlightInfo';
import { FlightOption } from '../../ui/FlightOption/FlightOption';
import { Form, FormFooter } from '../../ui/Form/Form';
import { Icon } from '../../ui/Icon/Icon';
import { Option } from '../../ui/Option/Option';
import { Screen } from '../../ui/Screen/Screen';
import { Skeleton } from '../../ui/Skeleton/Skeleton';
import { TextInput } from '../../ui/TextInput/TextInput';
import { EventErrorScreen } from '../ErrorScreen/EventErrorScreen';
import styles from './ApplicationWizard.module.css';
import {
  arrivalCities,
  departureCities,
  findTrips,
  normalizeFlightNumber,
  tripsFromCity,
} from './flights';
import { WizardHeader } from './WizardHeader';

const STEP = 2;
const FROM_TITLE = 'Откуда прилетаете?';

/** Под-экраны шага «Рейс». */
export type FlightView =
  { name: 'cities' } | { name: 'city'; city: string } | { name: 'number' } | { name: 'search' };

export interface NumberQuery {
  number: string;
  /** `YYYY-MM-DD` — дата вылета в поясе аэропорта вылета. */
  date: string;
}

interface Props {
  eventId: string;
  view: FlightView;
  query: NumberQuery;
  onQueryChange: (query: NumberQuery) => void;
  /** Перейти на под-экран шага. */
  onOpen: (view: FlightView) => void;
  onPick: (trip: Trip) => void;
  onBack: () => void;
  /** Сообщение над списком (например, выбранный рейс больше недоступен). */
  notice?: string | null;
}

/** «Город → город»: если прилёт в один город — с ним, иначе только город вылета. */
function routeSubtitle(city: string, trips: Trip[]): string {
  const arrivals = arrivalCities(trips);
  return arrivals.length === 1 ? `${city} → ${arrivals[0]}` : city;
}

function TripList({ trips, onPick }: { trips: Trip[]; onPick: (trip: Trip) => void }) {
  return (
    <ul className={styles.list}>
      {trips.map((trip) => (
        <li key={trip.id}>
          <FlightOption trip={trip} withDate onClick={() => onPick(trip)} />
        </li>
      ))}
    </ul>
  );
}

/** Совпадения поставщика и ручные рейсы группы без дублей, по времени вылета. */
function mergeFound(provider: Trip[], local: Trip[]): Trip[] {
  const byId = new Map<string, Trip>();
  for (const trip of [...provider, ...local]) {
    if (!byId.has(trip.id)) byId.set(trip.id, trip);
  }
  return [...byId.values()].sort(
    (a, b) => Date.parse(a.scheduled_departure) - Date.parse(b.scheduled_departure),
  );
}

interface SearchProps {
  eventId: string;
  query: NumberQuery;
  trips: Trip[];
  onPick: (trip: Trip) => void;
  onBack: () => void;
}

/**
 * Результаты поиска по номеру и дате (CAP-05, MVP): сначала спрашиваем поставщика,
 * ручные рейсы организатора показываем даже при недоступном источнике.
 */
function FlightSearch({ eventId, query, trips, onPick, onBack }: SearchProps) {
  const search = useSearchFlights(eventId, query.number, query.date);
  const local = findTrips(trips, query.number, query.date);
  const found = mergeFound(search.data ?? [], local);
  const providerFailed = search.error !== null;
  const providerUnavailable = isApiErrorCode(search.error, 'FLIGHT_PROVIDER_UNAVAILABLE');
  const providerNoticeText = providerUnavailable
    ? 'Сервис поиска рейсов недоступен. Показываем рейсы, которые внёс организатор.'
    : (search.error?.message ?? 'Не удалось выполнить поиск у поставщика');
  const providerNotice = providerFailed && providerNoticeText && (
    <p className={styles.notice} role="alert">
      {providerNoticeText}
    </p>
  );

  if (search.isPending) {
    return (
      <Screen>
        <WizardHeader step={STEP} title="Ищем рейс" subtitle="Проверяем расписание у поставщика" />
        <div className={styles.content} aria-busy="true">
          <Skeleton count={2} />
        </div>
      </Screen>
    );
  }

  const [first] = found;
  if (!first) {
    return (
      <Screen>
        <WizardHeader
          step={STEP}
          title="Мы не нашли рейсы"
          subtitle={
            providerUnavailable
              ? 'Поиск у поставщика недоступен. Проверьте номер и дату или напишите организатору'
              : providerFailed
                ? 'Не удалось выполнить поиск. Проверьте номер и дату или напишите организатору'
                : 'Проверьте номер рейса и дату. Если рейса нет в списке — напишите организатору'
          }
        />
        <div className={styles.footer}>
          <Button icon={<Icon icon={ArrowLeft} />} onClick={onBack}>
            Назад
          </Button>
        </div>
      </Screen>
    );
  }

  if (found.length === 1) {
    return (
      <Screen>
        <WizardHeader step={STEP} title="Это ваш рейс?" />
        <div className={styles.content}>
          {providerNotice}
          <FlightInfo trip={first} />
        </div>
        <div className={styles.footer}>
          <Button onClick={() => onPick(first)}>Да</Button>
          <Button variant="secondary" onClick={onBack}>
            Нет
          </Button>
        </div>
      </Screen>
    );
  }

  const number = formatFlightNumber(normalizeFlightNumber(query.number));
  const date = formatDayMonth(first.scheduled_departure, first.departure_location.timezone);
  return (
    <Screen>
      <WizardHeader step={STEP} title="Выберите рейс" subtitle={`${number} · ${date}`} />
      <div className={styles.content}>
        {providerNotice}
        <ul className={styles.list}>
          {found.map((trip) => (
            <li key={trip.id} className={styles.flightCard}>
              <FlightInfo trip={trip} />
              <Button variant="secondary" onClick={() => onPick(trip)}>
                Выбрать рейс {formatFlightNumber(trip.number)}
              </Button>
            </li>
          ))}
        </ul>
      </div>
    </Screen>
  );
}

/** Шаг 2 «Рейс»: выбор из рейсов группы — по городу вылета или по номеру и дате. */
export function FlightStep({
  eventId,
  view,
  query,
  onQueryChange,
  onOpen,
  onPick,
  onBack,
  notice,
}: Props) {
  const { data: trips, error, isPending, isFetching, refetch } = useTrips(eventId);

  if (isPending) {
    return (
      <Screen>
        <WizardHeader step={STEP} title={FROM_TITLE} />
        <div className={styles.content} aria-busy="true">
          <Skeleton count={4} />
        </div>
      </Screen>
    );
  }
  if (error) {
    return <EventErrorScreen error={error} eventId={eventId} onRetry={() => void refetch()} />;
  }

  const noticeLine = notice && (
    <p className={styles.notice} role="alert">
      {notice}
    </p>
  );

  switch (view.name) {
    case 'cities': {
      const arrivals = arrivalCities(trips);
      const cities = departureCities(trips);
      const subtitle =
        arrivals.length === 1
          ? `Выберите город, из которого летите рейсом в ${arrivals[0]}`
          : 'Выберите город, из которого летите';
      return (
        <Screen>
          <WizardHeader step={STEP} title={FROM_TITLE} subtitle={subtitle} />
          <div className={styles.content}>
            {noticeLine}
            <ul className={styles.list}>
              <li>
                <Option title="Найти по номеру рейса" onClick={() => onOpen({ name: 'number' })} />
              </li>
              {cities.map((city) => (
                <li key={city}>
                  <Option title={city} onClick={() => onOpen({ name: 'city', city })} />
                </li>
              ))}
            </ul>
            {cities.length === 0 && (
              <>
                <EmptyState
                  title="Организатор ещё не добавил рейсы"
                  text="Можно найти рейс по номеру и дате или написать организатору"
                />
                <Button variant="secondary" onClick={() => void refetch()} disabled={isFetching}>
                  Обновить
                </Button>
              </>
            )}
          </div>
        </Screen>
      );
    }

    case 'city': {
      const fromCity = tripsFromCity(trips, view.city);
      return (
        <Screen>
          <WizardHeader
            step={STEP}
            title="Выберите рейс"
            subtitle={routeSubtitle(view.city, fromCity)}
          />
          <div className={styles.content}>
            {fromCity.length > 0 ? (
              <TripList trips={fromCity} onPick={onPick} />
            ) : (
              <EmptyState title="Рейсов из этого города больше нет" />
            )}
          </div>
        </Screen>
      );
    }

    case 'number': {
      const ready = query.number.trim() !== '' && query.date !== '';
      return (
        <Screen>
          <WizardHeader step={STEP} title={FROM_TITLE} />
          <Form onSubmit={() => ready && onOpen({ name: 'search' })}>
            <TextInput
              label="Номер рейса"
              value={query.number}
              onChange={(number) => onQueryChange({ ...query, number })}
              placeholder="Например SU1405"
              autoCapitalize="characters"
              autoComplete="off"
              maxLength={10}
            />
            <TextInput
              label="Дата"
              type="date"
              value={query.date}
              onChange={(date) => onQueryChange({ ...query, date })}
            />
            <FormFooter>
              <Button type="submit" arrow={<Icon icon={ArrowRight} />} disabled={!ready}>
                Далее
              </Button>
            </FormFooter>
          </Form>
        </Screen>
      );
    }

    case 'search':
      return (
        <FlightSearch
          eventId={eventId}
          query={query}
          trips={trips}
          onPick={onPick}
          onBack={onBack}
        />
      );
  }
}
