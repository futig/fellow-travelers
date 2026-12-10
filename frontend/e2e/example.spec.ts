import { expect, test } from '@playwright/test';

test('заготовка: приложение открывается с настоящим API', async ({ page }) => {
  const eventsResponse = page.waitForResponse(
    (response) => new URL(response.url()).pathname === '/api/v1/me/events',
  );
  await page.goto('/');

  expect((await eventsResponse).status()).toBe(200);
  await expect(page.getByRole('heading', { name: 'Мои группы', exact: true })).toBeVisible();

  // TODO: добавить действия и проверки своего E2E-сценария.
});
