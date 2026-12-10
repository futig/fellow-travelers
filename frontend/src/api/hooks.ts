import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from '@tanstack/react-query';
import {
  createAdminTransfer,
  fetchAdminBoard,
  fetchAdminHistory,
  fetchAdminParticipants,
  fetchAdminTransfers,
  markAdminApplicationDeparted,
  markAdminTransferDeparted,
  setAdminTransferMembers,
  type BoardFilters,
  type ParticipantsFilters,
} from './admin';
import {
  cancelMyApplication,
  fetchMyApplication,
  goSolo,
  resumeSearch,
  setMyMarks,
  upsertMyApplication,
} from './applications';
import { createEvent, fetchEvent, fetchMyEvents, updateEvent } from './events';
import { fetchEventInvite, fetchInvitePreview, joinByInvite } from './invites';
import { queryKeys } from './keys';
import { searchLocations } from './locations';
import { fetchMe } from './me';
import { fetchMyTrip } from './myTrip';
import { searchProviderTrips, saveProviderTrip, type ProviderTripSearchParams } from './tripSearch';
import { createTrip, deleteTrip, fetchEventTrips, updateTrip } from './trips';
import type {
  Application,
  ApplicationInput,
  Event,
  EventCreate,
  EventUpdate,
  HistoryPage,
  LocationKind,
  MarksInput,
  ProviderTripInput,
  Transfer,
  TripInput,
  TripUpdate,
} from './types';

/** Минимальная длина строки поиска точек (контракт: от 2 символов). */
export const LOCATIONS_MIN_QUERY = 2;

// ---------- Запросы ----------

export function useMe() {
  return useQuery({ queryKey: queryKeys.me, queryFn: fetchMe });
}

export function useMyEvents() {
  return useQuery({ queryKey: queryKeys.myEvents, queryFn: fetchMyEvents });
}

export function useEvent(eventId: string) {
  return useQuery({ queryKey: queryKeys.event(eventId), queryFn: () => fetchEvent(eventId) });
}

/** Код и ссылка приглашения (админ). */
export function useInvite(eventId: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: queryKeys.invite(eventId),
    queryFn: () => fetchEventInvite(eventId),
    enabled,
  });
}

export function useInvitePreview(code: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: queryKeys.invitePreview(code),
    queryFn: () => fetchInvitePreview(code),
    enabled,
  });
}

/** Поиск точек (аэропортов или вокзалов); запрос уходит от 2 символов, пока печатают — прошлый результат. */
export function useLocations(q: string, kind: LocationKind) {
  const query = q.trim();
  return useQuery({
    queryKey: queryKeys.locations(query, kind),
    queryFn: () => searchLocations(query, kind),
    enabled: query.length >= LOCATIONS_MIN_QUERY,
    placeholderData: keepPreviousData,
    staleTime: 5 * 60_000,
  });
}

export function useTrips(eventId: string) {
  return useQuery({ queryKey: queryKeys.trips(eventId), queryFn: () => fetchEventTrips(eventId) });
}

/**
 * Поиск рейсов и поездов у поставщика по маршруту и дате (CAP-05). Запрос — только
 * на экране результатов; результат не сохраняется, пока пользователь не выберет рейс.
 */
export function useSearchProviderTrips(
  eventId: string,
  params: ProviderTripSearchParams,
  { enabled = true }: { enabled?: boolean } = {},
) {
  return useQuery({
    queryKey: queryKeys.providerTripSearch(eventId, params),
    queryFn: () => searchProviderTrips(eventId, params),
    enabled:
      enabled &&
      params.departure_location_id !== '' &&
      params.arrival_location_id !== '' &&
      params.date !== '',
    // Поставщик может быть недоступен: повтор не ускорит ответ, показываем ошибку сразу.
    retry: false,
    staleTime: 5 * 60_000,
  });
}

export function useMyApplication(eventId: string) {
  return useQuery({
    queryKey: queryKeys.myApplication(eventId),
    queryFn: () => fetchMyApplication(eventId),
  });
}

export function useMyTrip(eventId: string) {
  return useQuery({ queryKey: queryKeys.myTrip(eventId), queryFn: () => fetchMyTrip(eventId) });
}

/** Участники группы (админ); пока меняют фильтры — показываем прошлый результат. */
export function useAdminParticipants(
  eventId: string,
  filters: ParticipantsFilters = {},
  { enabled = true }: { enabled?: boolean } = {},
) {
  return useQuery({
    queryKey: queryKeys.adminParticipants(eventId, filters),
    queryFn: () => fetchAdminParticipants(eventId, filters),
    placeholderData: keepPreviousData,
    enabled,
  });
}

export function useAdminTransfers(eventId: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: queryKeys.adminTransfers(eventId),
    queryFn: () => fetchAdminTransfers(eventId),
    enabled,
  });
}

/** Табло рейсов группы; фильтры уходят в API, прошлый результат виден во время загрузки. */
export function useAdminBoard(
  eventId: string,
  filters: BoardFilters = {},
  { enabled = true }: { enabled?: boolean } = {},
) {
  return useQuery({
    queryKey: queryKeys.adminBoard(eventId, filters),
    queryFn: () => fetchAdminBoard(eventId, filters),
    placeholderData: keepPreviousData,
    enabled,
  });
}

/** История изменений группы с подгрузкой страниц назад (`before_seq`). */
export function useAdminHistory(eventId: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useInfiniteQuery({
    queryKey: queryKeys.adminHistory(eventId),
    queryFn: ({ pageParam }) => fetchAdminHistory(eventId, { limit: 50, before_seq: pageParam }),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (lastPage: HistoryPage) => lastPage.next_before_seq ?? undefined,
    enabled,
  });
}

// ---------- Инвалидация ----------

function invalidate(client: QueryClient, keys: readonly (readonly unknown[])[]) {
  return Promise.all(keys.map((queryKey) => client.invalidateQueries({ queryKey })));
}

/** После изменения группы: сама группа, список групп, «Моя поездка» (в ней `event`). */
function afterEventChange(client: QueryClient, event: Event) {
  client.setQueryData(queryKeys.event(event.id), event);
  return invalidate(client, [queryKeys.myEvents, queryKeys.myTrip(event.id)]);
}

/** После изменения заявки: заявка — из ответа; поездка, список групп (статус), админские списки. */
function afterApplicationChange(client: QueryClient, eventId: string, app: Application) {
  client.setQueryData(queryKeys.myApplication(eventId), app);
  return invalidate(client, [
    queryKeys.myTrip(eventId),
    queryKeys.myEvents,
    queryKeys.admin(eventId),
  ]);
}

/** После изменения рейсов: рейсы группы и всё, где рейс встроен (заявка, поездка, админка). */
function afterTripsChange(client: QueryClient, eventId: string) {
  return invalidate(client, [
    queryKeys.trips(eventId),
    queryKeys.myApplication(eventId),
    queryKeys.myTrip(eventId),
    queryKeys.admin(eventId),
  ]);
}

/** После ручного вмешательства админа: табло, списки, трансферы и «поездка» участника. */
function afterAdminChange(client: QueryClient, eventId: string) {
  return invalidate(client, [
    queryKeys.admin(eventId),
    queryKeys.myApplication(eventId),
    queryKeys.myTrip(eventId),
    queryKeys.myEvents,
  ]);
}

/** Обновляет список трансферов в кэше, пока invalidate не перезапросит его. */
function setTransferInCache(client: QueryClient, eventId: string, transfer: Transfer) {
  client.setQueryData(queryKeys.adminTransfers(eventId), (old: Transfer[] | undefined) => {
    if (!old) return old;
    const others = old.filter((t) => t.id !== transfer.id);
    return transfer.members.length === 0 ? others : [...others, transfer];
  });
}

// ---------- Мутации ----------

export function useCreateEvent() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: EventCreate) => createEvent(body),
    onSuccess: (event) => afterEventChange(client, event),
  });
}

export function useUpdateEvent(eventId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: EventUpdate) => updateEvent(eventId, body),
    onSuccess: (event) => afterEventChange(client, event),
  });
}

export function useJoin() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (code: string) => joinByInvite(code),
    // Превью приглашения не инвалидируем: экран после вступления уходит,
    // а при следующем открытии превью запросится заново.
    onSuccess: (event) => {
      client.setQueryData(queryKeys.event(event.id), event);
      return invalidate(client, [
        queryKeys.myEvents,
        queryKeys.myTrip(event.id),
        queryKeys.admin(event.id),
      ]);
    },
  });
}

/**
 * Админ без участия вступает в свою группу как участник: код берём из `GET /events/{id}/invite`
 * (запрос — только при `enabled`), затем `POST /invites/{code}/join`.
 */
export function useJoinAsParticipant(eventId: string, { enabled }: { enabled: boolean }) {
  const invite = useInvite(eventId, { enabled });
  const join = useJoin();
  const code = invite.data?.code;
  return {
    /** Код получен, вступление не идёт. */
    canJoin: code !== undefined && !join.isPending,
    isPending: join.isPending,
    error: join.error ?? invite.error,
    join: (onSuccess?: () => void) => {
      if (code) join.mutate(code, { onSuccess: () => onSuccess?.() });
    },
  };
}

export function useCreateTrip(eventId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: TripInput) => createTrip(eventId, body),
    onSuccess: () => afterTripsChange(client, eventId),
  });
}

export function useUpdateTrip(eventId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ tripId, body }: { tripId: string; body: TripUpdate }) =>
      updateTrip(tripId, body),
    onSuccess: () => afterTripsChange(client, eventId),
  });
}

export function useDeleteTrip(eventId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (tripId: string) => deleteTrip(tripId),
    onSuccess: () => afterTripsChange(client, eventId),
  });
}

/** Сохранить выбранный рейс поставщика в группу: обновляем рейсы и всё, где рейс встроен. */
export function useSaveProviderTrip(eventId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: ProviderTripInput) => saveProviderTrip(eventId, input),
    onSuccess: () => afterTripsChange(client, eventId),
  });
}

function useApplicationMutation<V>(
  eventId: string,
  mutationFn: (variables: V) => Promise<Application>,
) {
  const client = useQueryClient();
  return useMutation({
    mutationFn,
    onSuccess: (app) => afterApplicationChange(client, eventId, app),
  });
}

export function useUpsertApplication(eventId: string) {
  return useApplicationMutation(eventId, (body: ApplicationInput) =>
    upsertMyApplication(eventId, body),
  );
}

export function useGoSolo(eventId: string) {
  return useApplicationMutation(eventId, () => goSolo(eventId));
}

export function useResumeSearch(eventId: string) {
  return useApplicationMutation(eventId, () => resumeSearch(eventId));
}

export function useCancelApplication(eventId: string) {
  return useApplicationMutation(eventId, () => cancelMyApplication(eventId));
}

export function useSetMarks(eventId: string) {
  return useApplicationMutation(eventId, (body: MarksInput) => setMyMarks(eventId, body));
}

export function useCreateAdminTransfer(eventId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (applicationIds: string[]) => createAdminTransfer(eventId, applicationIds),
    onSuccess: (transfer) => {
      // Даже без прогретого списка кладём новый трансфер: экран деталей откроется сразу.
      client.setQueryData(queryKeys.adminTransfers(eventId), (old: Transfer[] | undefined) => [
        ...(old ?? []).filter((t) => t.id !== transfer.id),
        transfer,
      ]);
      return afterAdminChange(client, eventId);
    },
  });
}

export function useSetAdminTransferMembers(eventId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      transferId,
      applicationIds,
    }: {
      transferId: string;
      applicationIds: string[];
    }) => setAdminTransferMembers(eventId, transferId, applicationIds),
    onSuccess: (transfer) => {
      setTransferInCache(client, eventId, transfer);
      return afterAdminChange(client, eventId);
    },
  });
}

export function useMarkAdminApplicationDeparted(eventId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (applicationId: string) => markAdminApplicationDeparted(eventId, applicationId),
    onSuccess: () => afterAdminChange(client, eventId),
  });
}

export function useMarkAdminTransferDeparted(eventId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (transferId: string) => markAdminTransferDeparted(eventId, transferId),
    onSuccess: (transfer) => {
      setTransferInCache(client, eventId, transfer);
      return afterAdminChange(client, eventId);
    },
  });
}
