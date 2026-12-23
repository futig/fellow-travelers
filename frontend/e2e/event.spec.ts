import { expect, test } from '@playwright/test';
import { apiCreateEventWithInvite } from './api';
import { queryDb, sqlLiteral } from './db';
import {
  DEV_USER_TELEGRAM_IDS,
  addFlight,
  moscowDate,
  moscowDateTime,
  openAdminHubFromHome,
  openAs,
  openTripsFromAdminHub,
  uniqueTitle,
} from './helpers';

test('создание группы через UI сохраняет событие и админа в БД', async ({ browser }) => {
  const title = uniqueTitle('Создание группы');
  const admin = await openAs(browser, 'admin');

  try {
    // Подготовка: администратор уже открыт на «Моих группах» (см. openAs).

    // Действие: открываем форму создания группы.
    await admin.page.getByRole('button', { name: 'Создать группу', exact: true }).click();
    await expect(
      admin.page.getByRole('heading', { name: 'Создать группу', exact: true }),
    ).toBeVisible();

    // Действие: заполняем название, даты, адрес и инструкцию.
    await admin.page.getByLabel('Название', { exact: true }).fill(title);
    await admin.page.getByLabel('Начало', { exact: true }).fill(moscowDate(-1));
    await admin.page.getByLabel('Окончание', { exact: true }).fill(moscowDate(1));
    await admin.page.getByLabel('Адрес', { exact: true }).fill('Отель «Космос»');
    await admin.page
      .getByLabel('Инструкция для участников', { exact: true })
      .fill('Встречаемся у стойки информации');

    // Действие: отправляем форму создания группы.
    await admin.page.getByRole('button', { name: 'Создать группу', exact: true }).click();

    // Проверка UI: открылся хаб управления группой; админ пока не записан в участники.
    await expect(admin.page.getByRole('heading', { name: title, exact: true })).toBeVisible();
    await expect(admin.page.getByRole('button', { name: /Приглашение/ }).first()).toBeVisible();
    await expect(
      admin.page.getByRole('button', { name: 'Вступить как участник', exact: true }),
    ).toBeVisible();

    // Проверка БД: событие создано, админ — Иван Петров, членства создателя нет.
    const [eventRow] = queryDb<{
      id: string;
      title: string;
      admin_telegram_id: number;
      destination: { address: string; lat: number | null; lon: number | null };
      invite_code: string;
      join_open: boolean;
    }>(`
      SELECT e.id, e.title, u.telegram_id AS admin_telegram_id, e.destination,
             e.invite_code, e.join_open
      FROM events e
      JOIN users u ON u.id = e.admin_id
      WHERE e.title = ${sqlLiteral(title)}
    `);
    expect(eventRow).toBeDefined();
    expect(eventRow!.title).toBe(title);
    expect(eventRow!.admin_telegram_id).toBe(DEV_USER_TELEGRAM_IDS.admin);
    expect(eventRow!.destination).toEqual({ address: 'Отель «Космос»', lat: null, lon: null });
    expect(eventRow!.invite_code).toMatch(/^[A-Z0-9]{6}$/);
    expect(eventRow!.join_open).toBe(true);

    const memberships = queryDb<{ user_id: string }>(`
      SELECT user_id FROM memberships WHERE event_id = ${sqlLiteral(eventRow!.id)}
    `);
    expect(memberships).toEqual([]);
  } finally {
    await admin.context.close();
  }
});

test('добавление ручного рейса через UI сохраняет рейс в БД', async ({ browser }) => {
  const title = uniqueTitle('Ручной рейс');
  const departureAt = moscowDateTime(-150);
  const arrivalAt = moscowDateTime(-15);

  // Подготовка: группа создана через API, рейсов в ней ещё нет.
  const { event } = await apiCreateEventWithInvite(title);

  const admin = await openAs(browser, 'admin');
  try {
    // Действие: открываем группу из «Моих групп» и переходим в «Рейсы и табло».
    await openAdminHubFromHome(admin.page, title);
    await openTripsFromAdminHub(admin.page);

    // Действие: добавляем ручной рейс LED → SVO через форму табло.
    await addFlight(admin.page, { number: 'SU 101', departureAt, arrivalAt });

    // Проверка UI: карточка нового рейса видна на табло.
    await expect(admin.page.getByRole('article', { name: 'Рейс SU101' })).toBeVisible();

    // Проверка БД: рейс сохранён как ручной, с правильными точками и местным временем.
    const rows = queryDb<{
      id: string;
      mode: string;
      number: string;
      source: string;
      departure_code: string;
      arrival_code: string;
      scheduled_departure: string;
      scheduled_arrival: string;
      estimated_arrival: string | null;
    }>(`
      SELECT t.id, t.mode, t.number, t.source,
             dep.code AS departure_code, arr.code AS arrival_code,
             t.scheduled_departure, t.scheduled_arrival, t.estimated_arrival
      FROM trips t
      JOIN locations dep ON dep.id = t.departure_location_id
      JOIN locations arr ON arr.id = t.arrival_location_id
      WHERE t.event_id = ${sqlLiteral(event.id)}
    `);
    expect(rows).toHaveLength(1);
    const trip = rows[0]!;
    expect(trip.mode).toBe('flight');
    expect(trip.number).toBe('SU101');
    expect(trip.source).toBe('manual');
    expect(trip.departure_code).toBe('LED');
    expect(trip.arrival_code).toBe('SVO');
    expect(trip.estimated_arrival).toBeNull();
    expect(new Date(trip.scheduled_departure).getTime()).toBe(
      new Date(`${departureAt}:00+03:00`).getTime(),
    );
    expect(new Date(trip.scheduled_arrival).getTime()).toBe(
      new Date(`${arrivalAt}:00+03:00`).getTime(),
    );
  } finally {
    await admin.context.close();
  }
});
