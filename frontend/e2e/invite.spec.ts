import { expect, test } from '@playwright/test';
import { apiCreateEventWithInvite } from './api';
import { queryDb, sqlLiteral } from './db';
import {
  DEV_USER_TELEGRAM_IDS,
  openAdminHubFromHome,
  openAs,
  openInviteFromAdminHub,
  uniqueTitle,
} from './helpers';

test('экран приглашения показывает код, совпадающий с БД', async ({ browser }) => {
  const title = uniqueTitle('Приглашение');

  // Подготовка: группа и её код приглашения созданы через API.
  const { event, code: expectedCode } = await apiCreateEventWithInvite(title);

  const admin = await openAs(browser, 'admin');
  try {
    // Действие: открываем группу и экран «Приглашение».
    await openAdminHubFromHome(admin.page, title);
    const code = await openInviteFromAdminHub(admin.page);

    // Проверка UI: код шестизначный, ссылка приглашения содержит этот же код.
    expect(code).toMatch(/^[A-Z0-9]{6}$/);
    await expect(admin.page.getByRole('region', { name: 'Код приглашения' })).toContainText(
      `start=join_${code}`,
    );

    // Проверка БД: invite_code события совпадает с показанным на экране кодом.
    const rows = queryDb<{ invite_code: string }>(`
      SELECT invite_code FROM events WHERE id = ${sqlLiteral(event.id)}
    `);
    expect(rows).toEqual([{ invite_code: code }]);
    expect(code).toBe(expectedCode);
  } finally {
    await admin.context.close();
  }
});

test('вступление по коду через UI создаёт членство в БД', async ({ browser }) => {
  const title = uniqueTitle('Вступление по коду');

  // Подготовка: группа с кодом приглашения создана через API.
  const { event, code } = await apiCreateEventWithInvite(title);

  const maria = await openAs(browser, 'maria');
  try {
    // Подготовка: Мария на «Моих группах», членства ещё нет.
    expect(
      queryDb<{ user_id: string }>(`
        SELECT m.user_id FROM memberships m
        JOIN users u ON u.id = m.user_id
        WHERE m.event_id = ${sqlLiteral(event.id)}
          AND u.telegram_id = ${DEV_USER_TELEGRAM_IDS.maria}
      `),
    ).toEqual([]);

    // Действие: вводим код приглашения на экране «Вступить в группу».
    await maria.page.getByRole('button', { name: 'Ввести код приглашения', exact: true }).click();
    await expect(
      maria.page.getByRole('heading', { name: 'Вступить в группу', exact: true }),
    ).toBeVisible();
    await maria.page.getByLabel('Код приглашения', { exact: true }).fill(code);
    await maria.page.getByRole('button', { name: 'Далее', exact: true }).click();

    // Проверка UI: показано превью группы с кнопкой «Вступить».
    await expect(maria.page.getByRole('heading', { name: title, exact: true })).toBeVisible();
    await expect(maria.page.getByRole('button', { name: 'Вступить', exact: true })).toBeVisible();

    // Действие: нажимаем «Вступить» на превью приглашения.
    await maria.page.getByRole('button', { name: 'Вступить', exact: true }).click();

    // Проверка UI: открылась «Моя поездка» с предложением заполнить заявку.
    await expect(
      maria.page.getByRole('button', { name: 'Заполнить заявку', exact: true }),
    ).toBeVisible();
    await expect(maria.page.getByText('Заполните заявку — мы подберём попутчиков')).toBeVisible();

    // Проверка БД: в memberships появилась запись Марии в этой группе.
    const rows = queryDb<{ event_id: string; user_telegram_id: number; joined_at: string }>(`
      SELECT m.event_id, u.telegram_id AS user_telegram_id, m.joined_at
      FROM memberships m
      JOIN users u ON u.id = m.user_id
      WHERE m.event_id = ${sqlLiteral(event.id)}
    `);
    expect(rows).toHaveLength(1);
    expect(rows[0]!.event_id).toBe(event.id);
    expect(rows[0]!.user_telegram_id).toBe(DEV_USER_TELEGRAM_IDS.maria);
    expect(rows[0]!.joined_at).toBeTruthy();
  } finally {
    await maria.context.close();
  }
});
