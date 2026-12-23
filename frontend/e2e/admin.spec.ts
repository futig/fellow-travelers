import { expect, test } from '@playwright/test';
import { apiApply, apiCreateEventWithInvite, apiCreateTrip, apiJoin, apiMark } from './api';
import { pauseWorker, queryDb, resumeWorker, sqlLiteral } from './db';
import {
  DEV_USER_FULL_NAMES,
  DEV_USER_TELEGRAM_IDS,
  moscowDateTime,
  openAdminHubFromHome,
  openAs,
  openTripsFromAdminHub,
  uniqueTitle,
} from './helpers';

test('админ видит сводку, карточки участников и трансферы', async ({ browser }) => {
  const title = uniqueTitle('Сводка админа');

  // Подготовка: группа, рейс, участники, собранный трансфер и отметка Марии через API.
  const { event, code } = await apiCreateEventWithInvite(title);
  const trip = await apiCreateTrip(event.id, {
    number: 'SU 130',
    departureAt: moscowDateTime(-180),
    arrivalAt: moscowDateTime(-30),
  });
  await apiJoin(code, 'maria');
  await apiJoin(code, 'anton');
  await apiApply(event.id, 'maria', trip.id, { max_wait_minutes: 15 });
  await apiApply(event.id, 'anton', trip.id, { max_wait_minutes: 15 });
  await apiMark(event.id, 'maria', { at_meeting_point: true });

  const admin = await openAs(browser, 'admin');
  try {
    // Действие: админ открывает управление группой из «Моих групп».
    await openAdminHubFromHome(admin.page, title);

    // Проверка UI: сводка ожидает двух человек, карточка Марии с отметкой «На месте».
    await expect(admin.page.getByRole('region', { name: 'Сводка' })).toContainText(
      'Ожидается 2 человека',
    );
    await expect(
      admin.page.getByRole('article', { name: DEV_USER_FULL_NAMES.maria }),
    ).toContainText('На месте');

    // Проверка UI: карточка Антона показывает статус заявки и номер трансфера.
    const antonCard = admin.page.getByRole('article', { name: DEV_USER_FULL_NAMES.anton });
    await expect(antonCard).toContainText('Попутчики найдены');
    await expect(antonCard).toContainText('Трансфер 1');

    // Действие: переключаемся на вкладку «Трансферы».
    await admin.page.getByRole('tab', { name: 'Трансферы', exact: true }).click();

    // Проверка UI: в списке один трансфер на двух человек с Марией и Антоном.
    const transfers = admin.page.getByRole('list', { name: 'Трансферы' });
    await expect(transfers).toContainText('Трансфер 1 · 2 человека');
    await expect(transfers).toContainText('Мария');
    await expect(transfers).toContainText('Антон');

    // Проверка БД: один active/auto трансфер, обе заявки assigned в нём, Мария на месте.
    const transferRows = queryDb<{ id: string; status: string; origin: string }>(`
      SELECT id, status, origin FROM transfers
      WHERE event_id = ${sqlLiteral(event.id)}
    `);
    expect(transferRows).toHaveLength(1);
    expect(transferRows[0]!.status).toBe('active');
    expect(transferRows[0]!.origin).toBe('auto');

    const applications = queryDb<{
      user_telegram_id: number;
      status: string;
      transfer_id: string | null;
      at_meeting_point: boolean;
    }>(`
      SELECT u.telegram_id AS user_telegram_id, a.status, a.transfer_id, a.at_meeting_point
      FROM applications a
      JOIN users u ON u.id = a.user_id
      WHERE a.event_id = ${sqlLiteral(event.id)}
      ORDER BY u.telegram_id
    `);
    expect(applications).toEqual([
      {
        user_telegram_id: DEV_USER_TELEGRAM_IDS.maria,
        status: 'assigned',
        transfer_id: transferRows[0]!.id,
        at_meeting_point: true,
      },
      {
        user_telegram_id: DEV_USER_TELEGRAM_IDS.anton,
        status: 'assigned',
        transfer_id: transferRows[0]!.id,
        at_meeting_point: false,
      },
    ]);
  } finally {
    await admin.context.close();
  }
});

test('админ переносит расчётное время рейса через UI и ставит задание пересчёта', async ({
  browser,
}) => {
  const title = uniqueTitle('Перенос рейса');
  const departureAt = moscowDateTime(-240);
  const arrivalAt = moscowDateTime(-80);
  const delayedArrival = moscowDateTime(-60);

  // Подготовка: группа и ручной рейс через API.
  const { event } = await apiCreateEventWithInvite(title);
  const trip = await apiCreateTrip(event.id, { number: 'SU 140', departureAt, arrivalAt });

  const admin = await openAs(browser, 'admin');
  try {
    // Действие: открываем «Рейсы и табло» и форму правки рейса SU 140.
    await openAdminHubFromHome(admin.page, title);
    await openTripsFromAdminHub(admin.page);
    const card = admin.page.getByRole('article', { name: 'Рейс SU140' });
    await expect(card).toBeVisible();
    await card.getByRole('button', { name: 'Изменить рейс', exact: true }).click();
    await expect(
      admin.page.getByRole('heading', { name: 'Рейс SU 140', exact: true }),
    ).toBeVisible();

    // Подготовка: ставим воркер на паузу, чтобы задание пересчёта осталось pending в БД.
    pauseWorker();
    try {
      // Действие: вводим расчётное время прилёта и сохраняем рейс.
      await admin.page
        .getByLabel('Расчётное время прилёта (если рейс задерживается)', { exact: true })
        .fill(delayedArrival);
      await admin.page.getByRole('button', { name: 'Сохранить', exact: true }).click();

      // Проверка UI: вернулись на «Рейсы и табло», карточка показывает задержку.
      await expect(
        admin.page.getByRole('heading', { name: 'Рейсы и табло', exact: true }),
      ).toBeVisible();
      const updatedCard = admin.page.getByRole('article', { name: 'Рейс SU140' });
      await expect(updatedCard).toBeVisible();
      await expect(updatedCard).toContainText('Задержан');

      // Проверка БД: estimated_arrival и effective_arrival обновлены, расписание сохранено.
      const [tripRow] = queryDb<{
        estimated_arrival: string | null;
        effective_arrival: string;
        scheduled_arrival: string;
      }>(`
        SELECT estimated_arrival,
               coalesce(estimated_arrival, scheduled_arrival) AS effective_arrival,
               scheduled_arrival
        FROM trips
        WHERE id = ${sqlLiteral(trip.id)}
      `);
      expect(tripRow).toBeDefined();
      expect(tripRow!.estimated_arrival).not.toBeNull();
      expect(new Date(tripRow!.estimated_arrival!).getTime()).toBe(
        new Date(`${delayedArrival}:00+03:00`).getTime(),
      );
      expect(new Date(tripRow!.effective_arrival).getTime()).toBe(
        new Date(`${delayedArrival}:00+03:00`).getTime(),
      );
      expect(new Date(tripRow!.scheduled_arrival).getTime()).toBe(
        new Date(`${arrivalAt}:00+03:00`).getTime(),
      );

      // Проверка БД: поставлено pending-задание reconcile_trip на этот рейс.
      const jobs = queryDb<{ kind: string; status: string; trip_id: string }>(`
        SELECT kind, status, trip_id FROM background_jobs
        WHERE event_id = ${sqlLiteral(event.id)} AND kind = 'reconcile_trip'
      `);
      expect(jobs).toEqual([{ kind: 'reconcile_trip', status: 'pending', trip_id: trip.id }]);

      // Проверка БД: в истории отмечена правка админа с changed_fields.
      const audit = queryDb<{ reason: string; changed_fields: string[] }>(`
        SELECT reason, details->'changed_fields' AS changed_fields
        FROM audit_log
        WHERE event_id = ${sqlLiteral(event.id)} AND action = 'trip_updated'
      `);
      expect(audit).toHaveLength(1);
      expect(audit[0]!.reason).toBe('admin_edit');
      expect(audit[0]!.changed_fields).toContain('estimated_arrival');
    } finally {
      // Возвращаем воркер в работу даже при падении проверок.
      resumeWorker();
    }
  } finally {
    await admin.context.close();
  }
});
