import { ArrowLeft, ArrowRight } from 'lucide-react';
import { isApiErrorCode } from '../../api/errors';
import { useSearchFlights, useTrips } from '../../api/hooks';
import type { Trip } from '../../api/types';
import { formatDayMonth } from '../../lib/datetime';
import { formatTripNumber, isTrainTripNumber } from '../../lib/trip';
import { Button } from '../../ui/Button/Button';
import { EmptyState } from '../../ui/EmptyState/EmptyState';
import { Form, FormFooter } from '../../ui/Form/Form';
import { Icon } from '../../ui/Icon/Icon';
import { Option } from '../../ui/Option/Option';
import { Screen } from '../../ui/Screen/Screen';
import { Skeleton } from '../../ui/Skeleton/Skeleton';
import { TextInput } from '../../ui/TextInput/TextInput';
import { TripInfo } from '../../ui/TripInfo/TripInfo';
import { TripOption } from '../../ui/TripOption/TripOption';
import { EventErrorScreen } from '../ErrorScreen/EventErrorScreen';
import styles from './ApplicationWizard.module.css';
import { arrivalCities, departureCities, findTrips, tripsFromCity } from './tripChoice';
import { WizardHeader } from './WizardHeader';

const STEP = 2;
const FROM_TITLE = 'Откуда едете?';

/** Под-экраны шага «Рейс». */
export type TripView =
  { name: 'cities' } | { name: 'city'; city: string } | { name: 'number' } | { name: 'search' };

export interface NumberQuery {
  number: string;
  /** `YYYY-MM-DD` — дата отправления в поясе точки отправления. */
  date: string;
}

interface Props {
  eventId: string;
  view: TripView;
  query: NumberQuery;
  onQueryChange: (query: NumberQuery) => void;
  /** Перейти на под-экран шага. */
  onOpen: (view: TripView) => void;
  onPick: (trip: Trip) => void;
  onBack: () => void;
  /** Сообщение над списком (например, выбранный рейс больше недоступен). */
  notice?: string | null;
}

/** «Город → город»: если прибытие в один город — с ним, иначе только город отправления. */
function routeSubtitle(city: string, trips: Trip[]): string {
  const arrivals = arrivalCities(trips);
  return arrivals.length === 1 ? `${city} → ${arrivals[0]}` : city;
}

function TripList({ trips, onPick }: { trips: Trip[]; onPick: (trip: Trip) => void }) {
  return (
    <ul className={styles.list}>
      {trips.map((trip) => (
        <li key={trip.id}>
          <TripOption trip={trip} withDate onClick={() => onPick(trip)} />
        </li>
      ))}
    </ul>
  );
}

/** Совпадения поставщика и ручные рейсы группы без дублей, по времени отправления. */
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
 * Результаты поиска по номеру и дате (CAP-05, MVP): для авиарейса сначала спрашиваем поставщика
 * и показываем ручные рейсы организатора; поездной номер ищется только среди ручных рейсов группы.
 */
function TripSearch({ eventId, query, trips, onPick, onBack }: SearchProps) {
  const isTrainNumber = isTrainTripNumber(query.number);
  const search = useSearchFlights(eventId, query.number, query.date, {
    enabled: !isTrainNumber,
  });
  const local = findTrips(trips, query.number, query.date);
  const found = isTrainNumber ? local : mergeFound(search.data ?? [], local);
  // У выключенного запроса TanStack Query держит isPending: «ищем» — только когда запрос реально ушёл.
  const providerSearching = !isTrainNumber && search.isFetching;
  const providerFailed = !isTrainNumber && search.error !== null;
  const providerUnavailable = isApiErrorCode(search.error, 'FLIGHT_PROVIDER_UNAVAILABLE');
  const providerNoticeText = providerFailed
    ? providerUnavailable
      ? 'Сервис поиска рейсов недоступен. Показываем рейсы, которые внёс организатор.'
      : (search.error?.message ?? 'Не удалось выполнить поиск у поставщика')
    : null;
  const providerNotice = providerNoticeText && (
    <p className={styles.notice} role="alert">
      {providerNoticeText}
    </p>
  );

  if (providerSearching) {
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
    const subtitle = isTrainNumber
      ? 'Проверьте номер поезда и дату. Если поезда нет в списке — напишите организатору'
      : providerUnavailable
        ? 'Поиск у поставщика недоступен. Проверьте номер и дату или напишите организатору'
        : providerFailed
          ? 'Не удалось выполнить поиск. Проверьте номер и дату или напишите организатору'
          : 'Проверьте номер рейса и дату. Если рейса нет в списке — напишите организатору';
    return (
      <Screen>
        <WizardHeader step={STEP} title="Мы не нашли рейсы" subtitle={subtitle} />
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
          <TripInfo trip={first} />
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

  const number = formatTripNumber(first.number, first.mode);
  const date = formatDayMonth(first.scheduled_departure, first.departure_location.timezone);
  return (
    <Screen>
      <WizardHeader step={STEP} title="Выберите рейс" subtitle={`${number} · ${date}`} />
      <div className={styles.content}>
        {providerNotice}
        <ul className={styles.list}>
          {found.map((trip) => (
            <li key={trip.id} className={styles.flightCard}>
              <TripInfo trip={trip} />
              <Button variant="secondary" onClick={() => onPick(trip)}>
                Выбрать рейс {formatTripNumber(trip.number, trip.mode)}
              </Button>
            </li>
          ))}
        </ul>
      </div>
    </Screen>
  );
}

/** Шаг 2 «Рейс»: выбор из рейсов группы — по городу отправления или по номеру и дате. */
export function TripStep({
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
          ? `Выберите город, из которого едете в ${arrivals[0]}`
          : 'Выберите город, из которого едете';
      return (
        <Screen>
          <WizardHeader step={STEP} title={FROM_TITLE} subtitle={subtitle} />
          <div className={styles.content}>
            {noticeLine}
            <ul className={styles.list}>
              <li>
                <Option
                  title="Найти по номеру рейса или поезда"
                  onClick={() => onOpen({ name: 'number' })}
                />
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
                  text="Можно найти рейс или поезд по номеру и дате или написать организатору"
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
              label="Номер рейса или поезда"
              value={query.number}
              onChange={(number) => onQueryChange({ ...query, number })}
              placeholder="Например SU 1405 или 001А"
              autoCapitalize="characters"
              autoComplete="off"
              maxLength={10}
            />
            <TextInput
              label="Дата отправления"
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
        <TripSearch eventId={eventId} query={query} trips={trips} onPick={onPick} onBack={onBack} />
      );
  }
}
