import { ArrowRight } from 'lucide-react';
import { useState } from 'react';
import { ApiError } from '../../api/errors';
import { useCreateTrip } from '../../api/hooks';
import type { Trip } from '../../api/types';
import {
  arrivalPointLabel,
  arrivalTimeLabel,
  departurePointLabel,
  departureTimeLabel,
  locationKindForMode,
  modeLabel,
  normalizeTripNumberInput,
  pointWordGenitive,
  TRIP_MODES,
  tripModeIcon,
  tripNumberLabel,
  tripNumberPlaceholder,
} from '../../lib/trip';
import { Button } from '../../ui/Button/Button';
import { Form, FormFields, FormFooter } from '../../ui/Form/Form';
import { Icon } from '../../ui/Icon/Icon';
import { Screen } from '../../ui/Screen/Screen';
import { TextInput } from '../../ui/TextInput/TextInput';
import { LocationPicker } from '../TripForm/LocationPicker';
import {
  apiFieldsToTripForm,
  formToTripInput,
  validateTripForm,
  type TripFormField,
  type TripFormValues,
} from '../TripForm/tripForm';
import styles from './ApplicationWizard.module.css';
import type { ProviderQuery } from './TripStep';
import { WizardHeader } from './WizardHeader';

const STEP = 2;

interface Props {
  eventId: string;
  query: ProviderQuery;
  onPick: (trip: Trip) => void;
  onBack: () => void;
  backLabel: string;
}

/** Ручной рейс участника: маршрут и номер подставляются из поиска, время вводит сам. */
export function ManualTrip({ eventId, query, onPick, onBack, backLabel }: Props) {
  const [values, setValues] = useState<TripFormValues>(() => ({
    mode: query.mode,
    number: query.number,
    departure: query.departure,
    arrival: query.arrival,
    departure_at: '',
    arrival_at: '',
    estimated_at: '',
  }));
  const [submitted, setSubmitted] = useState(false);
  const create = useCreateTrip(eventId);
  // Серверные ошибки полей гасим, как только поле поменяли.
  const [edited, setEdited] = useState<Set<TripFormField>>(new Set());
  // Ошибки точек после смены вида транспорта: их сброс не должен сразу вернуть валидацию.
  const [cleared, setCleared] = useState<Set<TripFormField>>(new Set());

  const clientErrors = submitted ? validateTripForm(values) : {};
  const serverErrors =
    create.error instanceof ApiError ? apiFieldsToTripForm(create.error.fields) : {};
  const errorOf = (field: TripFormField) =>
    cleared.has(field)
      ? undefined
      : (clientErrors[field] ?? (edited.has(field) ? undefined : serverErrors[field]));

  function set<K extends TripFormField>(key: K, value: TripFormValues[K]) {
    setValues((v) => ({ ...v, [key]: value }));
    setEdited((s) => new Set(s).add(key));
    setCleared((s) => {
      if (!s.has(key)) return s;
      const next = new Set(s);
      next.delete(key);
      return next;
    });
  }

  /** Вид транспорта меняет вид точек: старые аэропорты/вокзалы больше не подходят. */
  function setMode(mode: TripFormValues['mode']) {
    if (mode === values.mode) return;
    setValues((v) => ({ ...v, mode, departure: null, arrival: null }));
    setSubmitted(false);
    setEdited((s) => new Set(s).add('mode'));
    setCleared(new Set<TripFormField>(['departure', 'arrival']));
  }

  function submit() {
    setSubmitted(true);
    setCleared(new Set());
    if (Object.keys(validateTripForm(values)).length > 0) return;
    setEdited(new Set());
    create.mutate(formToTripInput(values), { onSuccess: onPick });
  }

  const pointKind = locationKindForMode(values.mode);

  return (
    <Screen>
      <WizardHeader
        step={STEP}
        title="Добавить рейс вручную"
        subtitle={`Время — местное, по часовому поясу ${pointWordGenitive(pointKind)}`}
        backLabel={backLabel}
        onBack={onBack}
      />
      <Form onSubmit={submit} aria-busy={create.isPending}>
        <FormFields>
          <fieldset className={styles.mode}>
            <legend className={styles.modeLegend}>Вид транспорта</legend>
            <div className={styles.modeButtons}>
              {TRIP_MODES.map((mode) => {
                const ModeIcon = tripModeIcon(mode);
                return (
                  <button
                    key={mode}
                    type="button"
                    className={`${styles.modeButton} ${
                      values.mode === mode ? styles.modeButtonActive : ''
                    }`}
                    aria-pressed={values.mode === mode}
                    onClick={() => setMode(mode)}
                  >
                    <Icon icon={ModeIcon} size={20} />
                    {modeLabel(mode)}
                  </button>
                );
              })}
            </div>
          </fieldset>
          <TextInput
            label={tripNumberLabel(values.mode)}
            value={values.number}
            onChange={(v) => set('number', normalizeTripNumberInput(v, values.mode))}
            placeholder={tripNumberPlaceholder(values.mode)}
            hint={`Например: ${tripNumberPlaceholder(values.mode)}`}
            maxLength={10}
            autoCapitalize="characters"
            autoComplete="off"
            error={errorOf('number')}
            required
          />
          <LocationPicker
            key={`departure-${values.mode}`}
            label={departurePointLabel(values.mode)}
            kind={pointKind}
            value={values.departure}
            onChange={(v) => set('departure', v)}
            error={errorOf('departure')}
          />
          <LocationPicker
            key={`arrival-${values.mode}`}
            label={arrivalPointLabel(values.mode)}
            kind={pointKind}
            value={values.arrival}
            onChange={(v) => set('arrival', v)}
            error={errorOf('arrival')}
          />
          <TextInput
            label={departureTimeLabel(values.mode)}
            type="datetime-local"
            value={values.departure_at}
            onChange={(v) => set('departure_at', v)}
            error={errorOf('departure_at')}
            required
          />
          <TextInput
            label={arrivalTimeLabel(values.mode)}
            type="datetime-local"
            value={values.arrival_at}
            onChange={(v) => set('arrival_at', v)}
            error={errorOf('arrival_at')}
            required
          />
        </FormFields>
        <FormFooter>
          <Button type="submit" arrow={<Icon icon={ArrowRight} />} disabled={create.isPending}>
            Добавить рейс
          </Button>
          {create.error && (
            <p className={styles.notice} role="alert">
              {create.error.message}
            </p>
          )}
        </FormFooter>
      </Form>
    </Screen>
  );
}
