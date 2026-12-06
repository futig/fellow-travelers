import type { Counters } from '../../api/types';
import { plural } from '../../lib/datetime';
import styles from './AdminTabs.module.css';

const PEOPLE = ['человек', 'человека', 'человек'] as const;

const COUNTER_LABELS: readonly { key: Exclude<keyof Counters, 'expected'>; label: string }[] = [
  { key: 'searching', label: 'Ищут' },
  { key: 'assigned', label: 'В трансферах' },
  { key: 'solo', label: 'Едут сами' },
  { key: 'at_meeting_point', label: 'На месте' },
  { key: 'departed', label: 'Уехали' },
];

/** Сводка по группе: ожидаемые люди и разбивка по статусам и отметкам. */
export function CountersCard({ counters }: { counters: Counters }) {
  return (
    <section className={styles.card} aria-label="Сводка">
      <p className={styles.expected}>
        Ожидается {counters.expected} {plural(counters.expected, PEOPLE)}
      </p>
      <dl className={styles.counters}>
        {COUNTER_LABELS.map(({ key, label }) => (
          <div key={key} className={styles.counter}>
            <dt className={styles.counterLabel}>{label}</dt>
            <dd className={styles.counterValue}>{counters[key]}</dd>
          </div>
        ))}
      </dl>
      <p className={styles.muted}>Считаем людей вместе со спутниками; отменённые не входят</p>
    </section>
  );
}
