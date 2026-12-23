import { expect, test } from '@playwright/test';
import { apiApply, apiCreateEventWithInvite, apiCreateTrip, apiJoin } from './api';
import { queryDb, sqlLiteral } from './db';
import {
  DEV_USER_FULL_NAMES,
  DEV_USER_PHONES,
  DEV_USER_TELEGRAM_IDS,
  applyForFlight,
  moscowDateTime,
  openAs,
  openMyTripFromHome,
  refreshMyTrip,
  taxiLink,
  uniqueTitle,
} from './helpers';

test('подача заявки через мастер сохраняет заявку в БД', async ({ browser }) => {
  const title = uniqueTitle('Мастер заявки');
  const departureAt = moscowDateTime(-180);
  const arrivalAt = moscowDateTime(-30);

  // Подготовка: группа, ручной рейс и участница Мария через API.
  const { event, code } = await apiCreateEventWithInvite(title);
  const trip = await apiCreateTrip(event.id, { number: 'SU 100', departureAt, arrivalAt });
  await apiJoin(code, 'maria');

  const maria = await openAs(browser, 'maria');
  try {
    // Действие: открываем «Мою поездку» Марии из «Моих групп».
    await openMyTripFromHome(maria.page, title);
    await expect(
      maria.page.getByRole('button', { name: 'Заполнить заявку', exact: true }),
    ).toBeVisible();

    // Действие: проходим мастер заявки (рейс SU 100, один, ручная кладь, 15 минут) и подтверждаем.
    await applyForFlight(maria.page, 'SU 100');

    // Проверка UI: заявка отправлена, открылся блок подбора попутчиков.
    await expect(
      maria.page.getByRole('heading', { name: 'С кем поедете на такси', exact: true }),
    ).toBeVisible();
    await expect(maria.page.getByText('Пока никого не нашли')).toBeVisible();

    // Проверка БД: заявка сохранена с рейсом, параметрами мастера и статусом searching.
    const rows = queryDb<{
      trip_id: string;
      status: string;
      with_companion: boolean;
      baggage_count: number;
      max_wait_minutes: number;
      transfer_id: string | null;
      user_telegram_id: number;
    }>(`
      SELECT a.trip_id, a.status, a.with_companion, a.baggage_count, a.max_wait_minutes,
             a.transfer_id, u.telegram_id AS user_telegram_id
      FROM applications a
      JOIN users u ON u.id = a.user_id
      WHERE a.event_id = ${sqlLiteral(event.id)}
    `);
    expect(rows).toEqual([
      {
        trip_id: trip.id,
        status: 'searching',
        with_companion: false,
        baggage_count: 0,
        max_wait_minutes: 15,
        transfer_id: null,
        user_telegram_id: DEV_USER_TELEGRAM_IDS.maria,
      },
    ]);

    const audit = queryDb<{ action: string; actor_kind: string }>(`
      SELECT action, actor_kind FROM audit_log
      WHERE event_id = ${sqlLiteral(event.id)} AND action = 'application_submitted'
    `);
    expect(audit).toEqual([{ action: 'application_submitted', actor_kind: 'participant' }]);
  } finally {
    await maria.context.close();
  }
});

test('совместимая заявка Антона показывает Марию с контактами и собирает трансфер', async ({
  browser,
}) => {
  const title = uniqueTitle('Совместимая заявка');
  const departureAt = moscowDateTime(-180);
  const arrivalAt = moscowDateTime(-30);

  // Подготовка: группа, рейс, участники и заявка Марии в поиске через API.
  const { event, code } = await apiCreateEventWithInvite(title);
  const trip = await apiCreateTrip(event.id, { number: 'SU 100', departureAt, arrivalAt });
  await apiJoin(code, 'maria');
  await apiJoin(code, 'anton');
  await apiApply(event.id, 'maria', trip.id, { max_wait_minutes: 15 });

  const anton = await openAs(browser, 'anton');
  try {
    // Действие: Антон открывает «Мою поездку» и подаёт совместимую заявку через мастер.
    await openMyTripFromHome(anton.page, title);
    await applyForFlight(anton.page, 'SU 100');

    // Проверка UI: Антон видит Марию и её телефон в списке попутчиков.
    const fellows = anton.page.getByRole('list', { name: 'Попутчики' });
    await expect(fellows).toContainText(DEV_USER_FULL_NAMES.maria);
    await expect(fellows).toContainText(DEV_USER_PHONES.maria);

    // Проверка БД: обе заявки assigned в одном активном auto-трансфере из двух заявок.
    const applications = queryDb<{
      status: string;
      transfer_id: string | null;
      user_telegram_id: number;
    }>(`
      SELECT a.status, a.transfer_id, u.telegram_id AS user_telegram_id
      FROM applications a
      JOIN users u ON u.id = a.user_id
      WHERE a.event_id = ${sqlLiteral(event.id)}
      ORDER BY u.telegram_id
    `);
    expect(applications).toHaveLength(2);
    expect(applications.map((row) => [row.user_telegram_id, row.status])).toEqual([
      [DEV_USER_TELEGRAM_IDS.maria, 'assigned'],
      [DEV_USER_TELEGRAM_IDS.anton, 'assigned'],
    ]);
    const transferId = applications[0]!.transfer_id;
    expect(transferId).toBeTruthy();
    expect(applications[1]!.transfer_id).toBe(transferId);

    const transfers = queryDb<{
      id: string;
      status: string;
      origin: string;
      members: number;
    }>(`
      SELECT t.id, t.status, t.origin, count(a.id)::int AS members
      FROM transfers t
      LEFT JOIN applications a ON a.transfer_id = t.id
      WHERE t.event_id = ${sqlLiteral(event.id)}
      GROUP BY t.id
    `);
    expect(transfers).toEqual([{ id: transferId, status: 'active', origin: 'auto', members: 2 }]);
  } finally {
    await anton.context.close();
  }
});

test('обновление «Моей поездки» Марией показывает Антона и состав трансфера', async ({
  browser,
}) => {
  const title = uniqueTitle('Обновление поездки');
  const departureAt = moscowDateTime(-180);
  const arrivalAt = moscowDateTime(-30);

  // Подготовка: группа, рейс и собранный трансфер Мария + Антон через API.
  const { event, code } = await apiCreateEventWithInvite(title);
  const trip = await apiCreateTrip(event.id, { number: 'SU 100', departureAt, arrivalAt });
  await apiJoin(code, 'maria');
  await apiJoin(code, 'anton');
  await apiApply(event.id, 'maria', trip.id, { max_wait_minutes: 15 });
  await apiApply(event.id, 'anton', trip.id, { max_wait_minutes: 15 });

  const maria = await openAs(browser, 'maria');
  try {
    // Действие: Мария открывает «Мою поездку» и нажимает «Обновить данные».
    await openMyTripFromHome(maria.page, title);
    await refreshMyTrip(maria.page);

    // Проверка UI: Мария видит Антона с телефоном.
    const fellows = maria.page.getByRole('list', { name: 'Попутчики' });
    await expect(fellows).toContainText(DEV_USER_FULL_NAMES.anton);
    await expect(fellows).toContainText(DEV_USER_PHONES.anton);

    // Проверка БД: в трансфере ровно две заявки — Мария и Антон, обе assigned.
    const applications = queryDb<{
      status: string;
      transfer_id: string | null;
      user_telegram_id: number;
      first_name: string;
    }>(`
      SELECT a.status, a.transfer_id, u.telegram_id AS user_telegram_id, u.first_name
      FROM applications a
      JOIN users u ON u.id = a.user_id
      WHERE a.event_id = ${sqlLiteral(event.id)}
      ORDER BY u.telegram_id
    `);
    expect(applications.map((row) => [row.user_telegram_id, row.status, row.first_name])).toEqual([
      [DEV_USER_TELEGRAM_IDS.maria, 'assigned', 'Мария'],
      [DEV_USER_TELEGRAM_IDS.anton, 'assigned', 'Антон'],
    ]);
    const transferId = applications[0]!.transfer_id;
    expect(transferId).toBeTruthy();
    expect(applications[1]!.transfer_id).toBe(transferId);

    const [transfer] = queryDb<{
      status: string;
      origin: string;
      members: number;
      applications: string[];
    }>(`
      SELECT t.status, t.origin,
             count(a.id)::int AS members,
             array_agg(a.id::text ORDER BY a.id) AS applications
      FROM transfers t
      JOIN applications a ON a.transfer_id = t.id
      WHERE t.id = ${sqlLiteral(transferId!)}
      GROUP BY t.id
    `);
    expect(transfer).toEqual({
      status: 'active',
      origin: 'auto',
      members: 2,
      applications: expect.any(Array),
    });
    expect(transfer!.applications).toHaveLength(2);
  } finally {
    await maria.context.close();
  }
});

test('«Заказать такси» без координат открывает Яндекс Карты с адресом', async ({ browser }) => {
  const title = uniqueTitle('Такси по адресу');

  // Подготовка: группа без координат, рейс с прибытием в прошлом и заявка Марии через API.
  const { event, code } = await apiCreateEventWithInvite(title, {
    destination: { address: 'Отель «Космос»' },
  });
  const trip = await apiCreateTrip(event.id, {
    number: 'SU 110',
    departureAt: moscowDateTime(-180),
    arrivalAt: moscowDateTime(-30),
  });
  await apiJoin(code, 'maria');
  await apiApply(event.id, 'maria', trip.id, { max_wait_minutes: 15 });

  const maria = await openAs(browser, 'maria');
  try {
    // Действие: открываем «Мою поездку» и нажимаем «Заказать такси».
    await openMyTripFromHome(maria.page, title);
    await expect(maria.page.getByRole('region', { name: 'Такси' })).toContainText('Отель «Космос»');
    const url = await taxiLink(maria.page);

    // Проверка UI: ссылка ведёт на поиск Яндекс Карт по тексту адреса, без координат.
    expect(url.origin + url.pathname).toBe('https://yandex.ru/maps/');
    expect(url.searchParams.get('text')).toBe('Отель «Космос»');
    expect(url.searchParams.has('end-lat')).toBe(false);
    expect(url.searchParams.has('end-lon')).toBe(false);

    // Проверка БД: адрес сохранён, координаты отсутствуют.
    const rows = queryDb<{
      destination: { address: string; lat: number | null; lon: number | null };
    }>(`
      SELECT destination FROM events WHERE id = ${sqlLiteral(event.id)}
    `);
    expect(rows).toEqual([{ destination: { address: 'Отель «Космос»', lat: null, lon: null } }]);
  } finally {
    await maria.context.close();
  }
});

test('отметка «Я на месте» через UI видна Антону и сохраняется в БД', async ({ browser }) => {
  const title = uniqueTitle('Я на месте');

  // Подготовка: группа, рейс и трансфер Мария + Антон через API.
  const { event, code } = await apiCreateEventWithInvite(title);
  const trip = await apiCreateTrip(event.id, {
    number: 'SU 120',
    departureAt: moscowDateTime(-180),
    arrivalAt: moscowDateTime(-30),
  });
  await apiJoin(code, 'maria');
  await apiJoin(code, 'anton');
  await apiApply(event.id, 'maria', trip.id, { max_wait_minutes: 15 });
  await apiApply(event.id, 'anton', trip.id, { max_wait_minutes: 15 });

  const maria = await openAs(browser, 'maria');
  const anton = await openAs(browser, 'anton');
  try {
    // Действие: Мария открывает «Мою поездку» и нажимает «Я на месте».
    await openMyTripFromHome(maria.page, title);
    await maria.page.getByRole('button', { name: 'Я на месте', exact: true }).click();

    // Проверка UI: Мария видит подтверждение «Вы на месте».
    await expect(maria.page.getByText('Вы на месте')).toBeVisible();

    // Проверка БД: отметка Марии сохранена, Антон ещё не отмечен, есть marks_changed в истории.
    const applications = queryDb<{ user_telegram_id: number; at_meeting_point: boolean }>(`
      SELECT u.telegram_id AS user_telegram_id, a.at_meeting_point
      FROM applications a
      JOIN users u ON u.id = a.user_id
      WHERE a.event_id = ${sqlLiteral(event.id)}
      ORDER BY u.telegram_id
    `);
    expect(applications).toEqual([
      { user_telegram_id: DEV_USER_TELEGRAM_IDS.maria, at_meeting_point: true },
      { user_telegram_id: DEV_USER_TELEGRAM_IDS.anton, at_meeting_point: false },
    ]);

    const audit = queryDb<{
      action: string;
      subject_telegram_id: number;
      at_meeting: boolean;
    }>(`
      SELECT a.action, u.telegram_id AS subject_telegram_id,
             (a.details->>'at_meeting_point')::boolean AS at_meeting
      FROM audit_log a
      JOIN users u ON u.id = a.subject_user_id
      WHERE a.event_id = ${sqlLiteral(event.id)} AND a.action = 'marks_changed'
    `);
    expect(audit).toEqual([
      {
        action: 'marks_changed',
        subject_telegram_id: DEV_USER_TELEGRAM_IDS.maria,
        at_meeting: true,
      },
    ]);

    // Действие: Антон открывает «Мою поездку» и обновляет данные.
    await openMyTripFromHome(anton.page, title);
    await refreshMyTrip(anton.page);

    // Проверка UI: Антон видит Марию с отметкой «На месте».
    const fellows = anton.page.getByRole('list', { name: 'Попутчики' });
    await expect(fellows).toContainText(DEV_USER_FULL_NAMES.maria);
    await expect(fellows).toContainText('На месте');
  } finally {
    await Promise.all([maria.context.close(), anton.context.close()]);
  }
});
