import type { HistoryEntry, HistoryReason } from '../../api/types';
import { formatLocalDateTime } from '../../lib/datetime';
import { formatName } from '../../lib/format';
import { APPLICATION_STATUS_LABEL } from '../../lib/status';

const REASON_LABEL: Record<HistoryReason, string> = {
  go_solo: 'еду самостоятельно',
  cancel: 'участие отменено',
  resume_search: 'снова в поиске',
  auto_match: 'автоподбор',
  auto_fill: 'свободное место',
  incompatible_after_change: 'данные перестали подходить',
  member_left: 'попутчик вышел',
  all_departed: 'все уехали',
  admin_edit: 'правка организатора',
  provider_update: 'обновление поставщика',
};

const FIELD_LABEL: Record<string, string> = {
  trip_id: 'рейс',
  with_companion: 'спутник',
  baggage_count: 'багаж',
  max_wait_minutes: 'ожидание',
  number: 'номер рейса или поезда',
  departure_location_id: 'точка отправления',
  arrival_location_id: 'точка прибытия',
  scheduled_departure: 'время отправления',
  scheduled_arrival: 'время прибытия',
  estimated_arrival: 'расчётное время',
  status: 'статус',
};

function person(entry: HistoryEntry['subject']): string {
  return entry ? formatName(entry.first_name, entry.last_name) : 'участник';
}

function status(value: unknown): string {
  if (typeof value !== 'string') return '';
  return value in APPLICATION_STATUS_LABEL
    ? APPLICATION_STATUS_LABEL[value as keyof typeof APPLICATION_STATUS_LABEL]
    : value;
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [];
}

/** Короткий заголовок записи: что произошло. */
export function historyTitle(entry: HistoryEntry): string {
  switch (entry.action) {
    case 'application_submitted':
      return `${person(entry.subject)} отправил заявку`;
    case 'application_updated':
      return `${person(entry.subject)} изменил заявку`;
    case 'status_changed':
      return `${person(entry.subject)}: ${status(entry.details.from_status)} → ${status(entry.details.to_status)}`;
    case 'marks_changed':
      if (entry.details.departed === true) return `${person(entry.subject)}: отмечен отъезд`;
      if (entry.details.at_meeting_point === true) return `${person(entry.subject)}: на месте`;
      if (entry.details.at_meeting_point === false) return `${person(entry.subject)}: не на месте`;
      return `${person(entry.subject)}: отметки изменены`;
    case 'transfer_created': {
      const count = strings(entry.details.application_ids).length;
      return count > 0 ? `Собран трансфер · ${count}` : 'Собран трансфер';
    }
    case 'transfer_joined':
      return `${person(entry.subject)} добавлен в трансфер`;
    case 'transfer_left':
      return `${person(entry.subject)} вышел из трансфера`;
    case 'transfer_dissolved':
      return 'Трансфер расформирован';
    case 'transfer_departed':
      return 'Трансфер уехал';
    case 'trip_updated':
      return 'Рейс изменён';
    default:
      return entry.action;
  }
}

/** Кто сделал изменение: участник, организатор или сервис. */
export function historyActor(entry: HistoryEntry): string {
  if (entry.actor_kind === 'system' || !entry.actor) return 'Сервис';
  const name = formatName(entry.actor.first_name, entry.actor.last_name);
  return entry.actor_kind === 'admin' ? `Организатор: ${name}` : name;
}

export function historyReason(entry: HistoryEntry): string | null {
  return entry.reason ? REASON_LABEL[entry.reason] : null;
}

export function historyTime(entry: HistoryEntry): string {
  return formatLocalDateTime(entry.occurred_at);
}

/** Дополнительные детали записи одной строкой (может быть пустой). */
export function historyDetails(entry: HistoryEntry): string {
  if (entry.action === 'application_updated' || entry.action === 'trip_updated') {
    const fields = strings(entry.details.changed_fields)
      .map((field) => FIELD_LABEL[field] ?? field)
      .join(', ');
    return fields ? `Изменились: ${fields}` : '';
  }
  if (entry.action === 'application_submitted') {
    return entry.details.status ? `Статус: ${status(entry.details.status)}` : '';
  }
  if (entry.action === 'marks_changed') {
    const parts: string[] = [];
    if (typeof entry.details.at_meeting_point === 'boolean') {
      parts.push(entry.details.at_meeting_point ? 'на месте' : 'не на месте');
    }
    if (typeof entry.details.departed === 'boolean') {
      parts.push(entry.details.departed ? 'уехал' : 'не уехал');
    }
    return parts.join(' · ');
  }
  if (entry.action === 'transfer_dissolved') {
    const count = strings(entry.details.application_ids).length;
    return count > 0 ? `Осталось заявок: ${count}` : '';
  }
  return '';
}
