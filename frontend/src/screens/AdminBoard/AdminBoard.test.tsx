import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/errors';
import type { Board, Counters } from '../../api/types';
import { EVENT_ID, makeEvent } from '../../test/events';
import { makeContact, makeTrip } from '../../test/fixtures';
import { makeApplication } from '../../test/myTrip';
import { renderRoute } from '../../test/render';
import { AdminBoard } from './AdminBoard';

const api = vi.hoisted(() => ({
  fetchEvent: vi.fn(),
  fetchEventTrips: vi.fn(),
  fetchAdminBoard: vi.fn(),
  fetchAdminParticipants: vi.fn(),
}));

vi.mock('../../api/events', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/events')>()),
  fetchEvent: api.fetchEvent,
}));
vi.mock('../../api/trips', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/trips')>()),
  fetchEventTrips: api.fetchEventTrips,
}));
vi.mock('../../api/admin', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/admin')>()),
  fetchAdminBoard: api.fetchAdminBoard,
  fetchAdminParticipants: api.fetchAdminParticipants,
}));

const COUNTERS: Counters = {
  expected: 2,
  searching: 0,
  assigned: 2,
  solo: 0,
  at_meeting_point: 1,
  departed: 0,
};

const TRIP = makeTrip({ id: 'trip-1', number: 'SU1148' });
const TRIP_2 = makeTrip({
  id: 'trip-2',
  number: 'U6219',
  arrival_location: {
    ...makeTrip().arrival_location,
    id: 'loc-2',
    city: 'Сочи',
    code: 'AER',
  },
});

const BOARD: Board = {
  counters: COUNTERS,
  trips: [{ trip: TRIP, people: 2, application_ids: ['app-1'] }],
};

function renderBoard(search = '') {
  return renderRoute(
    '/events/:id/admin/board',
    <AdminBoard />,
    `/events/${EVENT_ID}/admin/board${search}`,
    ['/events/' + EVENT_ID + '/admin'],
  );
}

describe('AdminBoard', () => {
  beforeEach(() => {
    Object.values(api).forEach((fn) => fn.mockReset());
    api.fetchEvent.mockResolvedValue(makeEvent());
    api.fetchEventTrips.mockResolvedValue([TRIP, TRIP_2]);
    api.fetchAdminBoard.mockResolvedValue(BOARD);
    api.fetchAdminParticipants.mockResolvedValue({
      counters: COUNTERS,
      participants: [
        {
          contact: makeContact(),
          application: makeApplication({ id: 'app-1', trip: TRIP }),
        },
      ],
    });
  });

  it('сводка и рейс с людьми и именами', async () => {
    renderBoard();
    expect(await screen.findByRole('region', { name: 'Сводка' })).toBeInTheDocument();
    const list = await screen.findByRole('list', { name: 'Рейсы табло' });
    const card = within(list).getByRole('article', { name: 'Рейс SU1148' });
    expect(within(card).getByText('Ожидается 2 человека')).toBeInTheDocument();
    expect(within(card).getByText('Луна Сокол')).toBeInTheDocument();
    expect(
      within(card).getByText(/Данные поставщика|Расписание внесено организатором/),
    ).toBeInTheDocument();
  });

  it('фильтр статуса уходит в API и URL', async () => {
    const { router } = renderBoard();
    await screen.findByRole('region', { name: 'Сводка' });
    await userEvent.click(screen.getByRole('button', { name: 'Задержаны' }));
    await vi.waitFor(() =>
      expect(api.fetchAdminBoard).toHaveBeenLastCalledWith(EVENT_ID, {
        trip_status: ['delayed'],
      }),
    );
    expect(router.state.location.search).toBe('?status=delayed');
    expect(screen.getByRole('button', { name: 'Задержаны' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
  });

  it('фильтр аэропорта уходит в API; фильтры из URL переживают ремоунт', async () => {
    const first = renderBoard('?airport=loc-2');
    await screen.findByRole('region', { name: 'Сводка' });
    expect(api.fetchAdminBoard).toHaveBeenLastCalledWith(EVENT_ID, {
      arrival_location_id: 'loc-2',
    });
    expect(screen.getByRole('combobox', { name: 'Аэропорт прилёта' })).toHaveValue('loc-2');
    first.unmount();

    renderBoard('?status=delayed&airport=loc-2');
    await screen.findByRole('region', { name: 'Сводка' });
    expect(api.fetchAdminBoard).toHaveBeenLastCalledWith(EVENT_ID, {
      arrival_location_id: 'loc-2',
      trip_status: ['delayed'],
    });
  });

  it('фильтр конкретного рейса — на клиенте', async () => {
    api.fetchAdminBoard.mockResolvedValue({
      counters: COUNTERS,
      trips: [
        { trip: TRIP, people: 2, application_ids: ['app-1'] },
        { trip: TRIP_2, people: 0, application_ids: [] },
      ],
    });
    const { router } = renderBoard();
    await screen.findByRole('region', { name: 'Сводка' });
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Рейс' }), 'trip-2');
    expect(router.state.location.search).toBe('?trip=trip-2');
    expect(await screen.findByRole('article', { name: 'Рейс U6219' })).toBeInTheDocument();
    expect(screen.queryByRole('article', { name: 'Рейс SU1148' })).not.toBeInTheDocument();
  });

  it('«К управлению группой» возвращает назад', async () => {
    renderBoard();
    await screen.findByRole('region', { name: 'Сводка' });
    await userEvent.click(screen.getByRole('button', { name: /К управлению группой/ }));
    expect(screen.getByTestId('location')).toHaveTextContent(`/events/${EVENT_ID}/admin`);
  });

  it('«Участники рейса» ведёт на фильтр по рейсу', async () => {
    renderBoard();
    await userEvent.click(await screen.findByRole('button', { name: 'Участники рейса' }));
    expect(screen.getByTestId('location')).toHaveTextContent(
      `/events/${EVENT_ID}/admin?tab=participants&trip=trip-1`,
    );
  });

  it('пусто с фильтром — «Рейсов не нашли»', async () => {
    api.fetchAdminBoard.mockResolvedValue({ counters: COUNTERS, trips: [] });
    renderBoard('?status=cancelled');
    expect(await screen.findByText('Рейсов не нашли')).toBeInTheDocument();
  });

  it('ошибка — экран с повтором', async () => {
    api.fetchAdminBoard.mockRejectedValueOnce(
      new ApiError(500, 'INTERNAL_ERROR', 'Сервер недоступен'),
    );
    renderBoard();
    expect(await screen.findByText('Сервер недоступен')).toBeInTheDocument();
  });

  it('не админ — табло не грузится', async () => {
    api.fetchEvent.mockResolvedValue(makeEvent({ is_admin: false, is_participant: true }));
    renderBoard();
    expect(
      await screen.findByText('Управлять группой может только организатор'),
    ).toBeInTheDocument();
    expect(api.fetchAdminBoard).not.toHaveBeenCalled();
  });
});
