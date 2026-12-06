import { api } from './client';
import { ensureInitData, unwrap } from './request';
import type {
  AdminParticipants,
  Application,
  ApplicationStatus,
  Board,
  HistoryPage,
  Transfer,
  TripStatus,
} from './types';

export interface ParticipantsFilters {
  status?: ApplicationStatus[];
  trip_id?: string;
}

/** Фильтры табло: backend отбирает сами рейсы, сводка остаётся по всей группе. */
export interface BoardFilters {
  trip_status?: TripStatus[];
  arrival_location_id?: string;
}

export interface HistoryFilters {
  limit?: number;
  before_seq?: number;
}

export async function fetchAdminParticipants(
  eventId: string,
  filters: ParticipantsFilters = {},
): Promise<AdminParticipants> {
  ensureInitData();
  const query: ParticipantsFilters = {};
  if (filters.status?.length) query.status = filters.status;
  if (filters.trip_id) query.trip_id = filters.trip_id;
  return unwrap(
    await api.GET('/events/{event_id}/admin/participants', {
      params: { path: { event_id: eventId }, query },
    }),
  );
}

export async function fetchAdminTransfers(eventId: string): Promise<Transfer[]> {
  ensureInitData();
  return unwrap(
    await api.GET('/events/{event_id}/admin/transfers', {
      params: { path: { event_id: eventId } },
    }),
  );
}

/** Табло рейсов группы (MVP, CAP-11): рейсы, статусы и люди на каждом. */
export async function fetchAdminBoard(eventId: string, filters: BoardFilters = {}): Promise<Board> {
  ensureInitData();
  const query: BoardFilters = {};
  if (filters.trip_status?.length) query.trip_status = filters.trip_status;
  if (filters.arrival_location_id) query.arrival_location_id = filters.arrival_location_id;
  return unwrap(
    await api.GET('/events/{event_id}/admin/board', {
      params: { path: { event_id: eventId }, query },
    }),
  );
}

/** Вручную собрать трансфер из заявок (MVP, CAP-11). Состав автоматически не дополняется. */
export async function createAdminTransfer(
  eventId: string,
  applicationIds: string[],
): Promise<Transfer> {
  ensureInitData();
  return unwrap(
    await api.POST('/events/{event_id}/admin/transfers', {
      params: { path: { event_id: eventId } },
      body: { application_ids: applicationIds },
    }),
  );
}

/** Задать состав трансфера целиком; пустой список расформировывает его. */
export async function setAdminTransferMembers(
  eventId: string,
  transferId: string,
  applicationIds: string[],
): Promise<Transfer> {
  ensureInitData();
  return unwrap(
    await api.PUT('/events/{event_id}/admin/transfers/{transfer_id}/members', {
      params: { path: { event_id: eventId, transfer_id: transferId } },
      body: { application_ids: applicationIds },
    }),
  );
}

/** Админ отмечает отъезд одной заявки (CAP-08, CAP-11). Повтор идемпотентен. */
export async function markAdminApplicationDeparted(
  eventId: string,
  applicationId: string,
): Promise<Application> {
  ensureInitData();
  return unwrap(
    await api.POST('/events/{event_id}/admin/applications/{application_id}/departed', {
      params: { path: { event_id: eventId, application_id: applicationId } },
    }),
  );
}

/** Админ отмечает отъезд всего трансфера (CAP-08, CAP-11). */
export async function markAdminTransferDeparted(
  eventId: string,
  transferId: string,
): Promise<Transfer> {
  ensureInitData();
  return unwrap(
    await api.POST('/events/{event_id}/admin/transfers/{transfer_id}/departed', {
      params: { path: { event_id: eventId, transfer_id: transferId } },
    }),
  );
}

/** История изменений группы (кто, когда, почему); новые записи первыми. */
export async function fetchAdminHistory(
  eventId: string,
  filters: HistoryFilters = {},
): Promise<HistoryPage> {
  ensureInitData();
  const query: HistoryFilters = {};
  if (filters.limit !== undefined) query.limit = filters.limit;
  if (filters.before_seq !== undefined) query.before_seq = filters.before_seq;
  return unwrap(
    await api.GET('/events/{event_id}/admin/history', {
      params: { path: { event_id: eventId }, query },
    }),
  );
}
