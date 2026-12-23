import { expect, test } from '@playwright/test';
import { apiApply, apiCreateEventWithInvite, apiCreateTrip, apiJoin, apiPatchTrip } from './api';
import { queryDb, sqlLiteral } from './db';
import {
  DEV_USER_FULL_NAMES,
  DEV_USER_TELEGRAM_IDS,
  moscowDateTime,
  openAs,
  openMyTripFromHome,
  refreshMyTrip,
  uniqueTitle,
} from './helpers';

test('worker исключает несовместимого участника после задержки рейса', async ({ browser }) => {
  const title = uniqueTitle('Пересчёт worker');
  const departureAt = moscowDateTime(-240);
  const earlyArrival = moscowDateTime(-90);
  const lateArrival = moscowDateTime(-80);
  const delayedArrival = moscowDateTime(-60);

  // Подготовка: группа, два рейса, участники и тройка Мария + Антон + Иван через API.
  const { event, code } = await apiCreateEventWithInvite(title);
  const earlyTrip = await apiCreateTrip(event.id, {
    number: 'SU 100',
    departureAt,
    arrivalAt: earlyArrival,
  });
  const lateTrip = await apiCreateTrip(event.id, {
    number: 'SU 300',
    departureAt,
    arrivalAt: lateArrival,
  });
  await apiJoin(code, 'maria');
  await apiJoin(code, 'anton');
  await apiJoin(code, 'admin');
  await apiApply(event.id, 'maria', earlyTrip.id, { max_wait_minutes: 15 });
  await apiApply(event.id, 'anton', earlyTrip.id, { max_wait_minutes: 15 });
  const adminApplication = await apiApply(event.id, 'admin', lateTrip.id, {
    max_wait_minutes: 0,
  });

  // Проверка подготовки (БД): до задержки все трое assigned в одном трансфере.
  const before = queryDb<{
    user_telegram_id: number;
    status: string;
    transfer_id: string | null;
  }>(`
    SELECT u.telegram_id AS user_telegram_id, a.status, a.transfer_id
    FROM applications a
    JOIN users u ON u.id = a.user_id
    WHERE a.event_id = ${sqlLiteral(event.id)}
    ORDER BY u.telegram_id
  `);
  expect(before.map((row) => [row.user_telegram_id, row.status])).toEqual([
    [DEV_USER_TELEGRAM_IDS.admin, 'assigned'],
    [DEV_USER_TELEGRAM_IDS.maria, 'assigned'],
    [DEV_USER_TELEGRAM_IDS.anton, 'assigned'],
  ]);
  const transferId = adminApplication.transfer_id;
  expect(transferId).toBeTruthy();
  expect(before.every((row) => row.transfer_id === transferId)).toBe(true);

  // Действие (подготовка сценария): админ переносит расчётное время позднего рейса через API.
  await apiPatchTrip(lateTrip.id, { estimated_arrival: delayedArrival });

  const admin = await openAs(browser, 'admin');
  const maria = await openAs(browser, 'maria');
  try {
    // Действие: админ открывает «Мою поездку» и ждёт, пока worker пересчитает состав.
    await openMyTripFromHome(admin.page, title);
    const refreshButton = admin.page.getByRole('button', {
      name: 'Обновить данные',
      exact: true,
    });
    const emptyTitle = admin.page.getByRole('heading', { name: 'Пока никого не нашли' });

    // Действие: периодически обновляем «Мою поездку», пока worker не обновит статус Ивана.
    await expect(async () => {
      if ((await refreshButton.isVisible()) && (await refreshButton.isEnabled())) {
        await refreshButton.click();
        await expect(refreshButton).toBeEnabled({ timeout: 2_000 });
      }
      await expect(emptyTitle).toBeVisible({ timeout: 1_500 });
    }).toPass({ timeout: 15_000 });

    // Проверка UI: Иван (админ) после пересчёта видит «Пока никого не нашли».
    await expect(emptyTitle).toBeVisible();

    // Действие: Мария открывает «Мою поездку» и обновляет данные.
    await openMyTripFromHome(maria.page, title);
    await refreshMyTrip(maria.page);

    // Проверка UI: Мария осталась в паре с Антоном и не видит Ивана.
    const fellows = maria.page.getByRole('list', { name: 'Попутчики' });
    await expect(fellows).toContainText(DEV_USER_FULL_NAMES.anton);
    await expect(fellows).not.toContainText(DEV_USER_FULL_NAMES.admin);

    // Проверка БД: Иван вышел в searching, Мария и Антон остались assigned в том же трансфере.
    const after = queryDb<{
      user_telegram_id: number;
      status: string;
      transfer_id: string | null;
    }>(`
      SELECT u.telegram_id AS user_telegram_id, a.status, a.transfer_id
      FROM applications a
      JOIN users u ON u.id = a.user_id
      WHERE a.event_id = ${sqlLiteral(event.id)}
      ORDER BY u.telegram_id
    `);
    expect(after).toEqual([
      {
        user_telegram_id: DEV_USER_TELEGRAM_IDS.admin,
        status: 'searching',
        transfer_id: null,
      },
      {
        user_telegram_id: DEV_USER_TELEGRAM_IDS.maria,
        status: 'assigned',
        transfer_id: transferId,
      },
      {
        user_telegram_id: DEV_USER_TELEGRAM_IDS.anton,
        status: 'assigned',
        transfer_id: transferId,
      },
    ]);

    // Проверка БД: трансфер остался active/auto из двух заявок (Мария и Антон).
    const transfers = queryDb<{
      id: string;
      status: string;
      origin: string;
      members: number;
    }>(`
      SELECT t.id, t.status, t.origin, count(a.id)::int AS members
      FROM transfers t
      JOIN applications a ON a.transfer_id = t.id
      WHERE t.event_id = ${sqlLiteral(event.id)}
      GROUP BY t.id
    `);
    expect(transfers).toEqual([{ id: transferId, status: 'active', origin: 'auto', members: 2 }]);

    // Проверка БД: в audit_log записан выход Ивана transfer_left с причиной incompatible_after_change.
    const audit = queryDb<{
      action: string;
      reason: string;
      subject_telegram_id: number;
      trip_id: string;
    }>(`
      SELECT a.action, a.reason, u.telegram_id AS subject_telegram_id, a.trip_id
      FROM audit_log a
      JOIN users u ON u.id = a.subject_user_id
      WHERE a.event_id = ${sqlLiteral(event.id)} AND a.action = 'transfer_left'
    `);
    expect(audit).toEqual([
      {
        action: 'transfer_left',
        reason: 'incompatible_after_change',
        subject_telegram_id: DEV_USER_TELEGRAM_IDS.admin,
        trip_id: lateTrip.id,
      },
    ]);

    // Проверка БД: worker обработал задание — pending background_jobs по группе нет.
    const jobs = queryDb<{ id: string }>(`
      SELECT id FROM background_jobs
      WHERE event_id = ${sqlLiteral(event.id)} AND status = 'pending'
    `);
    expect(jobs).toEqual([]);
  } finally {
    await Promise.all([admin.context.close(), maria.context.close()]);
  }
});
