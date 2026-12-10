import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { makeTrip } from '../test/fixtures';
import {
  createAdminTransfer,
  fetchAdminBoard,
  fetchAdminHistory,
  fetchAdminParticipants,
  markAdminApplicationDeparted,
  markAdminTransferDeparted,
  setAdminTransferMembers,
} from './admin';
import { upsertMyApplication } from './applications';
import { ApiError, NoInitDataError, shouldRetry, toApiError } from './errors';
import {
  useCreateAdminTransfer,
  useDeleteTrip,
  useJoin,
  useLocations,
  useMarkAdminApplicationDeparted,
  useSaveProviderTrip,
  useSearchProviderTrips,
  useUpdateEvent,
  useUpsertApplication,
} from './hooks';
import { queryKeys } from './keys';
import { fetchMyTrip } from './myTrip';
import { saveProviderTrip, searchProviderTrips, type ProviderTripSearchParams } from './tripSearch';
import { deleteTrip } from './trips';
import type { Application } from './types';

const api = vi.hoisted(() => ({
  GET: vi.fn(),
  POST: vi.fn(),
  PUT: vi.fn(),
  PATCH: vi.fn(),
  DELETE: vi.fn(),
}));
const initData = vi.hoisted(() => ({ value: 'raw-init-data' as string | undefined }));

vi.mock('./client', () => ({ api }));
vi.mock('../lib/telegram', () => ({ getInitDataRaw: () => initData.value }));

const EVENT_ID = '44444444-4444-4444-8444-444444444444';

function ok<T>(data: T, status = 200) {
  return { data, error: undefined, response: new Response(null, { status }) };
}

function fail(status: number, body: unknown) {
  return { data: undefined, error: body, response: new Response(null, { status }) };
}

const application: Application = {
  id: '66666666-6666-4666-8666-666666666666',
  event_id: EVENT_ID,
  trip: makeTrip(),
  with_companion: false,
  passengers: 1,
  baggage_count: 0,
  max_wait_minutes: 15,
  status: 'searching',
  at_meeting_point: false,
  departed_at: null,
  transfer_id: null,
  created_at: '2026-08-01T10:00:00+00:00',
  updated_at: '2026-08-01T10:00:00+00:00',
};

beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset());
  initData.value = 'raw-init-data';
});

describe('errors', () => {
  it('422: details.fields попадает в ApiError.fields', () => {
    const err = toApiError(422, {
      error: {
        code: 'VALIDATION_ERROR',
        message: 'Неверные поля',
        details: { fields: { number: 'Обязательное поле', bad: 1 } },
      },
    });
    expect(err.code).toBe('VALIDATION_ERROR');
    expect(err.fields).toEqual({ number: 'Обязательное поле' });
  });

  it('без details.fields — fields не заданы', () => {
    expect(
      toApiError(409, { error: { code: 'JOIN_CLOSED', message: 'x', details: null } }).fields,
    ).toBeUndefined();
  });

  it('shouldRetry: 4xx и отсутствие initData не повторяем, 5xx — до 2 раз', () => {
    expect(shouldRetry(0, new ApiError(404, 'NOT_FOUND', ''))).toBe(false);
    expect(shouldRetry(0, new NoInitDataError())).toBe(false);
    expect(shouldRetry(0, new ApiError(503, 'INTERNAL_ERROR', ''))).toBe(true);
    expect(shouldRetry(1, new TypeError('Failed to fetch'))).toBe(true);
    expect(shouldRetry(2, new ApiError(500, 'INTERNAL_ERROR', ''))).toBe(false);
  });
});

describe('API-функции', () => {
  it('fetchMyTrip: путь с event_id, данные из ответа', async () => {
    const myTrip = { application: null, transfer: null };
    api.GET.mockResolvedValue(ok(myTrip));
    expect(await fetchMyTrip(EVENT_ID)).toBe(myTrip);
    expect(api.GET).toHaveBeenCalledWith('/events/{event_id}/my-trip', {
      params: { path: { event_id: EVENT_ID } },
    });
  });

  it('без initData — NoInitDataError без запроса', async () => {
    initData.value = undefined;
    await expect(fetchMyTrip(EVENT_ID)).rejects.toBeInstanceOf(NoInitDataError);
    expect(api.GET).not.toHaveBeenCalled();
  });

  it('upsertMyApplication: ошибка контракта → ApiError с кодом', async () => {
    api.PUT.mockResolvedValue(
      fail(409, {
        error: { code: 'APPLICATION_LOCKED', message: 'Заявку уже нельзя менять', details: null },
      }),
    );
    const body = {
      trip_id: application.trip.id,
      with_companion: false,
      baggage_count: 0,
      max_wait_minutes: 15 as const,
      seek_companions: true,
    };
    const err = await upsertMyApplication(EVENT_ID, body).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 409, code: 'APPLICATION_LOCKED' });
    expect(api.PUT).toHaveBeenCalledWith('/events/{event_id}/my-application', {
      params: { path: { event_id: EVENT_ID } },
      body,
    });
  });

  it('deleteTrip: 204 без тела — успех', async () => {
    api.DELETE.mockResolvedValue({
      data: undefined,
      error: undefined,
      response: new Response(null, { status: 204 }),
    });
    await expect(deleteTrip('t1')).resolves.toBeUndefined();
  });

  it('fetchAdminParticipants: пустые фильтры не передаются', async () => {
    api.GET.mockResolvedValue(ok({ counters: {}, participants: [] }));
    await fetchAdminParticipants(EVENT_ID, { status: [], trip_id: undefined });
    expect(api.GET).toHaveBeenLastCalledWith('/events/{event_id}/admin/participants', {
      params: { path: { event_id: EVENT_ID }, query: {} },
    });
    await fetchAdminParticipants(EVENT_ID, { status: ['searching', 'solo'] });
    expect(api.GET).toHaveBeenLastCalledWith('/events/{event_id}/admin/participants', {
      params: { path: { event_id: EVENT_ID }, query: { status: ['searching', 'solo'] } },
    });
  });

  it('fetchAdminBoard: пустые фильтры не передаются', async () => {
    api.GET.mockResolvedValue(ok({ counters: {}, trips: [] }));
    await fetchAdminBoard(EVENT_ID, { trip_status: [], arrival_location_id: undefined });
    expect(api.GET).toHaveBeenLastCalledWith('/events/{event_id}/admin/board', {
      params: { path: { event_id: EVENT_ID }, query: {} },
    });
    await fetchAdminBoard(EVENT_ID, {
      trip_status: ['delayed'],
      arrival_location_id: 'loc',
    });
    expect(api.GET).toHaveBeenLastCalledWith('/events/{event_id}/admin/board', {
      params: {
        path: { event_id: EVENT_ID },
        query: { trip_status: ['delayed'], arrival_location_id: 'loc' },
      },
    });
  });

  it('searchProviderTrips: маршрут и дата уходят в query, пустой номер не отправляется', async () => {
    api.GET.mockResolvedValue(ok([]));
    await searchProviderTrips(EVENT_ID, {
      mode: 'flight',
      departure_location_id: 'dep',
      arrival_location_id: 'arr',
      date: '2026-08-22',
    });
    expect(api.GET).toHaveBeenLastCalledWith('/events/{event_id}/trips/search', {
      params: {
        path: { event_id: EVENT_ID },
        query: {
          mode: 'flight',
          departure_location_id: 'dep',
          arrival_location_id: 'arr',
          date: '2026-08-22',
        },
      },
    });
    await searchProviderTrips(EVENT_ID, {
      mode: 'train',
      departure_location_id: 'dep',
      arrival_location_id: 'arr',
      date: '2026-08-22',
      number: ' 001А ',
    });
    expect(api.GET).toHaveBeenLastCalledWith('/events/{event_id}/trips/search', {
      params: {
        path: { event_id: EVENT_ID },
        query: {
          mode: 'train',
          departure_location_id: 'dep',
          arrival_location_id: 'arr',
          date: '2026-08-22',
          number: '001А',
        },
      },
    });
  });

  it('saveProviderTrip: тело ProviderTripInput с временами preview, путь с event_id', async () => {
    api.POST.mockResolvedValue(ok(makeTrip(), 201));
    const input = {
      mode: 'flight' as const,
      provider_ref: 'thread-1',
      number: 'SU1234',
      departure_location_id: 'dep',
      arrival_location_id: 'arr',
      scheduled_departure: '2026-08-22T08:40:00+03:00',
      scheduled_arrival: '2026-08-22T12:25:00+03:00',
    };
    const trip = await saveProviderTrip(EVENT_ID, input);
    expect(trip).toEqual(makeTrip());
    expect(api.POST).toHaveBeenCalledWith('/events/{event_id}/trips/provider', {
      params: { path: { event_id: EVENT_ID } },
      body: input,
    });
  });

  it('createAdminTransfer / setAdminTransferMembers / отметки отъезда', async () => {
    api.POST.mockResolvedValue(ok({ id: 't1' }, 201));
    api.PUT.mockResolvedValue(ok({ id: 't1' }));
    await createAdminTransfer(EVENT_ID, ['a', 'b']);
    expect(api.POST).toHaveBeenCalledWith('/events/{event_id}/admin/transfers', {
      params: { path: { event_id: EVENT_ID } },
      body: { application_ids: ['a', 'b'] },
    });
    await setAdminTransferMembers(EVENT_ID, 't1', ['a']);
    expect(api.PUT).toHaveBeenCalledWith(
      '/events/{event_id}/admin/transfers/{transfer_id}/members',
      {
        params: { path: { event_id: EVENT_ID, transfer_id: 't1' } },
        body: { application_ids: ['a'] },
      },
    );
    await markAdminApplicationDeparted(EVENT_ID, 'app');
    expect(api.POST).toHaveBeenLastCalledWith(
      '/events/{event_id}/admin/applications/{application_id}/departed',
      { params: { path: { event_id: EVENT_ID, application_id: 'app' } } },
    );
    await markAdminTransferDeparted(EVENT_ID, 't1');
    expect(api.POST).toHaveBeenLastCalledWith(
      '/events/{event_id}/admin/transfers/{transfer_id}/departed',
      { params: { path: { event_id: EVENT_ID, transfer_id: 't1' } } },
    );
  });

  it('fetchAdminHistory: limit и before_seq передаются только заданные', async () => {
    api.GET.mockResolvedValue(ok({ items: [], next_before_seq: null }));
    await fetchAdminHistory(EVENT_ID);
    expect(api.GET).toHaveBeenLastCalledWith('/events/{event_id}/admin/history', {
      params: { path: { event_id: EVENT_ID }, query: {} },
    });
    await fetchAdminHistory(EVENT_ID, { limit: 50, before_seq: 7 });
    expect(api.GET).toHaveBeenLastCalledWith('/events/{event_id}/admin/history', {
      params: { path: { event_id: EVENT_ID }, query: { limit: 50, before_seq: 7 } },
    });
  });
});

describe('хуки', () => {
  function setup() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    return { client, wrapper };
  }

  function invalidatedKeys(spy: { mock: { calls: unknown[][] } }) {
    return spy.mock.calls.map(([filters]) => (filters as { queryKey: unknown }).queryKey);
  }

  it('useUpsertApplication: заявка — из ответа, инвалидируются поездка, мои группы, админка', async () => {
    const { client, wrapper } = setup();
    const spy = vi.spyOn(client, 'invalidateQueries');
    api.PUT.mockResolvedValue(ok(application));
    const { result } = renderHook(() => useUpsertApplication(EVENT_ID), { wrapper });
    await act(() =>
      result.current.mutateAsync({
        trip_id: application.trip.id,
        with_companion: false,
        baggage_count: 0,
        max_wait_minutes: 15,
      }),
    );
    expect(invalidatedKeys(spy)).toEqual([
      queryKeys.myTrip(EVENT_ID),
      queryKeys.myEvents,
      queryKeys.admin(EVENT_ID),
    ]);
    expect(client.getQueryData(queryKeys.myApplication(EVENT_ID))).toEqual(application);
  });

  it('useDeleteTrip: рейсы, заявка, поездка, админка', async () => {
    const { client, wrapper } = setup();
    const spy = vi.spyOn(client, 'invalidateQueries');
    api.DELETE.mockResolvedValue({
      data: undefined,
      error: undefined,
      response: new Response(null, { status: 204 }),
    });
    const { result } = renderHook(() => useDeleteTrip(EVENT_ID), { wrapper });
    await act(() => result.current.mutateAsync('t1'));
    expect(invalidatedKeys(spy)).toEqual([
      queryKeys.trips(EVENT_ID),
      queryKeys.myApplication(EVENT_ID),
      queryKeys.myTrip(EVENT_ID),
      queryKeys.admin(EVENT_ID),
    ]);
  });

  it('useSearchProviderTrips: enabled false — запроса нет, затем маршрут и дата уходят в API', async () => {
    const { wrapper } = setup();
    api.GET.mockResolvedValue(ok([]));
    const params: ProviderTripSearchParams = {
      mode: 'flight',
      departure_location_id: 'dep',
      arrival_location_id: 'arr',
      date: '2026-08-22',
    };
    const { result, rerender } = renderHook(
      ({ enabled }) => useSearchProviderTrips(EVENT_ID, params, { enabled }),
      { wrapper, initialProps: { enabled: false } },
    );
    expect(result.current.fetchStatus).toBe('idle');
    expect(api.GET).not.toHaveBeenCalled();

    rerender({ enabled: true });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(api.GET).toHaveBeenCalledWith('/events/{event_id}/trips/search', {
      params: { path: { event_id: EVENT_ID }, query: params },
    });
  });

  it('useSaveProviderTrip: сохраняет рейс и инвалидирует рейсы, заявку, поездку, админку', async () => {
    const { client, wrapper } = setup();
    const spy = vi.spyOn(client, 'invalidateQueries');
    api.POST.mockResolvedValue(ok(makeTrip(), 201));
    const { result } = renderHook(() => useSaveProviderTrip(EVENT_ID), { wrapper });
    await act(() =>
      result.current.mutateAsync({
        mode: 'flight',
        provider_ref: 'thread-1',
        number: 'SU1234',
        departure_location_id: 'dep',
        arrival_location_id: 'arr',
        scheduled_departure: '2026-08-22T08:40:00+03:00',
        scheduled_arrival: '2026-08-22T12:25:00+03:00',
      }),
    );
    expect(invalidatedKeys(spy)).toEqual([
      queryKeys.trips(EVENT_ID),
      queryKeys.myApplication(EVENT_ID),
      queryKeys.myTrip(EVENT_ID),
      queryKeys.admin(EVENT_ID),
    ]);
  });

  it('useUpdateEvent: группа — из ответа, инвалидируются мои группы и поездка', async () => {
    const { client, wrapper } = setup();
    const spy = vi.spyOn(client, 'invalidateQueries');
    const event = { id: EVENT_ID, title: 'Конференция' };
    api.PATCH.mockResolvedValue(ok(event));
    const { result } = renderHook(() => useUpdateEvent(EVENT_ID), { wrapper });
    await act(() => result.current.mutateAsync({ title: 'Конференция' }));
    expect(invalidatedKeys(spy)).toEqual([queryKeys.myEvents, queryKeys.myTrip(EVENT_ID)]);
    expect(client.getQueryData(queryKeys.event(EVENT_ID))).toEqual(event);
  });

  it('useJoin: мои группы, поездка, админка (превью — нет)', async () => {
    const { client, wrapper } = setup();
    const spy = vi.spyOn(client, 'invalidateQueries');
    api.POST.mockResolvedValue(ok({ id: EVENT_ID, title: 'Конференция' }, 201));
    const { result } = renderHook(() => useJoin(), { wrapper });
    await act(() => result.current.mutateAsync('k7q2zp'));
    expect(invalidatedKeys(spy)).toEqual([
      queryKeys.myEvents,
      queryKeys.myTrip(EVENT_ID),
      queryKeys.admin(EVENT_ID),
    ]);
  });

  it('useLocations: короче 2 символов запрос не уходит, вид точки — в ключе и запросе', async () => {
    const { wrapper } = setup();
    api.GET.mockResolvedValue(ok([]));
    const { result, rerender } = renderHook(({ q }) => useLocations(q, 'airport'), {
      wrapper,
      initialProps: { q: 'S' },
    });
    expect(result.current.fetchStatus).toBe('idle');
    expect(api.GET).not.toHaveBeenCalled();
    rerender({ q: 'SV' });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(api.GET).toHaveBeenCalledWith('/locations', {
      params: { query: { q: 'SV', kind: 'airport' } },
    });
  });

  it('useLocations: для поезда ищет вокзалы', async () => {
    const { wrapper } = setup();
    api.GET.mockResolvedValue(ok([]));
    const { result } = renderHook(() => useLocations('Мос', 'station'), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(api.GET).toHaveBeenCalledWith('/locations', {
      params: { query: { q: 'Мос', kind: 'station' } },
    });
  });

  it('useCreateAdminTransfer: трансфер в кэш вкладки, инвалидация админки и поездки', async () => {
    const { client, wrapper } = setup();
    const spy = vi.spyOn(client, 'invalidateQueries');
    const transfer = {
      id: 't1',
      event_id: EVENT_ID,
      status: 'active',
      passengers_total: 2,
      baggage_total: 0,
      members: [],
      created_at: '2026-08-01T10:00:00+00:00',
    };
    api.POST.mockResolvedValue(ok(transfer, 201));
    const { result } = renderHook(() => useCreateAdminTransfer(EVENT_ID), { wrapper });
    await act(() => result.current.mutateAsync(['a', 'b']));
    expect(invalidatedKeys(spy)).toEqual([
      queryKeys.admin(EVENT_ID),
      queryKeys.myApplication(EVENT_ID),
      queryKeys.myTrip(EVENT_ID),
      queryKeys.myEvents,
    ]);
    expect(client.getQueryData(queryKeys.adminTransfers(EVENT_ID))).toEqual([transfer]);
  });

  it('useMarkAdminApplicationDeparted: инвалидирует админку и поездку', async () => {
    const { client, wrapper } = setup();
    const spy = vi.spyOn(client, 'invalidateQueries');
    api.POST.mockResolvedValue(ok(application));
    const { result } = renderHook(() => useMarkAdminApplicationDeparted(EVENT_ID), {
      wrapper,
    });
    await act(() => result.current.mutateAsync(application.id));
    expect(invalidatedKeys(spy)).toEqual([
      queryKeys.admin(EVENT_ID),
      queryKeys.myApplication(EVENT_ID),
      queryKeys.myTrip(EVENT_ID),
      queryKeys.myEvents,
    ]);
  });
});
