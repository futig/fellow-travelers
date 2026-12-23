import { expect, test, type Page } from '@playwright/test';
import { apiApply, apiCreateEventWithInvite, apiCreateTrip, apiJoin } from './api';
import { queryDb, sqlLiteral } from './db';
import {
  createEvent,
  externalLink,
  moscowDateTime,
  openAdminHubFromHome,
  openAs,
  openMyTripFromHome,
  openSettingsFromAdminHub,
  taxiLink,
  uniqueTitle,
} from './helpers';

// Подменяются только внешний SDK и HTTP-геокодер. Настоящий iframe, адаптер и обмен сообщениями сохраняются.
function geocodeJson(address: string, lon: number, lat: number) {
  return JSON.stringify({
    response: {
      GeoObjectCollection: {
        featureMember: [
          {
            GeoObject: {
              metaDataProperty: {
                GeocoderMetaData: { text: address, Address: { formatted: address } },
              },
              Point: { pos: `${lon} ${lat}` },
            },
          },
        ],
      },
    },
  });
}

const sdk = `
  window.ymaps3 = {
    ready: Promise.resolve(),
    YMap: class {
      constructor(el, {location}) {
        el.dataset.center = location.center.join(',');
        try {
          void window.parent.document;
        } catch (error) {
          el.dataset.parentAccess = error.name;
        }
        try {
          void window.sessionStorage;
        } catch (error) {
          el.dataset.storageAccess = error.name;
        }
        this.el = el;
      }
      addChild(child) {
        if (child.onClick) this.el.onclick = () => child.onClick(null, {coordinates: [37.64,55.82]});
        if (child.pin) this.el.append(child.pin);
      }
    },
    YMapDefaultSchemeLayer: class {},
    YMapDefaultFeaturesLayer: class {},
    YMapMarker: class {constructor(_, pin) {this.pin = pin} update() {}},
    YMapListener: class {constructor({onClick}) {this.onClick = onClick}}
  };
`;

/** Подмена /event-map-sdk: отдаёт управляемый SDK и копит заголовки запросов. */
async function routeMapSdk(page: Page, requests: Record<string, string>[]) {
  await page.route('**/event-map-sdk', async (route) => {
    requests.push(await route.request().allHeaders());
    await route.fulfill({ contentType: 'application/javascript', body: sdk });
  });
}

/** Подмена /event-map-geocode: прямой запрос — «Отель Космос», обратный — Тверская, 1. */
async function routeGeocode(page: Page, geocodeRequests: string[]) {
  await page.route('**/event-map-geocode**', async (route) => {
    const query = new URL(route.request().url()).searchParams.get('geocode') ?? '';
    geocodeRequests.push(query);
    const reverse = /^-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?$/.test(query);
    await route.fulfill({
      contentType: 'application/json',
      body: reverse
        ? geocodeJson('Москва, Тверская улица, 1', 37.64, 55.82)
        : geocodeJson('Отель «Космос»', 37.62, 55.75),
    });
  });
}

test('отказ SDK карты: ошибка, внешний поиск, отмена и адрес без метки', async ({ browser }) => {
  const title = uniqueTitle('Карта недоступна');

  const admin = await openAs(browser, 'admin');
  try {
    let requests = 0;

    // Подготовка: подменяем SDK и геокодер ответом 403.
    await admin.page.route('**/event-map-sdk', async (route) => {
      requests++;
      await route.fulfill({ status: 403, contentType: 'application/json', body: '{}' });
    });
    await admin.page.route('**/event-map-geocode**', async (route) => {
      await route.fulfill({ status: 403, contentType: 'application/json', body: '{}' });
    });

    // Действие: создаём группу через UI; открываем выбор точки, пока карта отвечает 403.
    await createEvent(admin.page, title, async () => {
      expect(requests).toBe(0);
      await admin.page.getByRole('button', { name: 'Указать на карте' }).click();

      // Проверка UI: показано предупреждение «карта недоступна».
      await expect(admin.page.getByRole('alert')).toContainText('карта недоступна');
      expect(requests).toBe(1);

      // Действие: проверяем внешнюю ссылку «Открыть в Яндекс Картах».
      const url = await externalLink(admin.page, 'Открыть в Яндекс Картах');
      expect(url.origin + url.pathname).toBe('https://yandex.ru/maps/');
      expect(url.searchParams.get('text')).toBe('Отель «Космос»');

      // Действие: закрываем диалог кнопкой «Отмена».
      await admin.page.getByRole('button', { name: 'Отмена', exact: true }).click();
      await expect(admin.page.getByRole('dialog')).toHaveCount(0);
    });

    // Действие: открываем настройки созданной группы.
    await openSettingsFromAdminHub(admin.page);

    // Проверка UI: сохранён введённый адрес, метка не указана, повторных запросов SDK нет.
    await expect(admin.page.getByLabel('Адрес', { exact: true })).toHaveValue('Отель «Космос»');
    await expect(admin.page.getByText('Точка указана')).toHaveCount(0);
    expect(requests).toBe(1);

    // Проверка БД: группа создана с адресом и без координат.
    const rows = queryDb<{
      title: string;
      destination: { address: string; lat: number | null; lon: number | null };
    }>(`
      SELECT title, destination FROM events WHERE title = ${sqlLiteral(title)}
    `);
    expect(rows).toEqual([
      {
        title,
        destination: { address: 'Отель «Космос»', lat: null, lon: null },
      },
    ]);
  } finally {
    await admin.context.close();
  }
});

test('выбор метки на карте сохраняет координаты и адрес в БД', async ({ browser }) => {
  const title = uniqueTitle('Метка на карте');

  // Подготовка: группа с адресом без координат через API.
  const { event } = await apiCreateEventWithInvite(title, {
    destination: { address: 'Отель «Космос»' },
  });

  const admin = await openAs(browser, 'admin');
  try {
    await admin.page.setViewportSize({ width: 390, height: 844 });
    const requests: Record<string, string>[] = [];
    const geocodeRequests: string[] = [];

    // Подготовка: подменяем SDK и геокодер, оставляя настоящий iframe карты.
    await routeMapSdk(admin.page, requests);
    await routeGeocode(admin.page, geocodeRequests);
    const map = admin.page.frameLocator('iframe[title="Яндекс Карты"]').locator('#map');

    // Действие: открываем настройки группы из хаба.
    await openAdminHubFromHome(admin.page, title);
    await openSettingsFromAdminHub(admin.page);

    // Действие: открываем карту кнопкой «Указать на карте».
    await admin.page.getByRole('button', { name: 'Указать на карте' }).click();

    // Проверка UI: iframe на /event-map.html, центр — геокодированный адрес.
    await expect(map).toHaveAttribute('data-center', '37.62,55.75');
    const src = await admin.page.getByTitle('Яндекс Карты').getAttribute('src');
    expect(src).toBe('/event-map.html');

    // Проверка UI/запроса SDK: Referer origin, без ключа, авторизации и cookie.
    expect(requests).toHaveLength(1);
    expect(requests[0]!.referer).toBe(new URL(admin.page.url()).origin + '/');
    expect(requests[0]!['x-maps-key']).toBeUndefined();
    expect(requests[0]!.authorization).toBeUndefined();
    expect(requests[0]!.cookie).toBeUndefined();

    // Проверка UI: iframe изолирован от parent и storage.
    await expect(map).toHaveAttribute('data-parent-access', 'SecurityError');
    await expect(map).toHaveAttribute('data-storage-access', 'SecurityError');

    // Действие: кликаем по карте, выбирая точку.
    await map.click();

    // Проверка UI: диалог показывает адрес обратного геокодирования.
    await expect(admin.page.getByRole('dialog')).toContainText('Москва, Тверская улица, 1');

    // Действие: подтверждаем выбранную точку.
    await admin.page.getByRole('button', { name: 'Подтвердить' }).click();
    await expect(admin.page.getByRole('dialog')).toHaveCount(0);

    // Проверка UI: адрес перенесён в поле, отмечено «Точка указана».
    await expect(admin.page.getByLabel('Адрес', { exact: true })).toHaveValue(
      'Москва, Тверская улица, 1',
    );
    await expect(admin.page.getByText('Точка указана')).toBeVisible();
    expect(geocodeRequests).toEqual(['Отель «Космос»', '37.64,55.82']);

    // Действие: сохраняем настройки группы.
    await admin.page.getByRole('button', { name: 'Сохранить', exact: true }).click();

    // Проверка UI: форма закрылась, вернулись в хаб управления.
    await expect(admin.page.getByRole('heading', { name: title, exact: true })).toBeVisible();

    // Проверка БД: destination сохранил адрес и координаты выбранной точки.
    const rows = queryDb<{
      destination: { address: string; lat: number; lon: number };
    }>(`
      SELECT destination FROM events WHERE id = ${sqlLiteral(event.id)}
    `);
    expect(rows).toEqual([
      {
        destination: {
          address: 'Москва, Тверская улица, 1',
          lat: 55.82,
          lon: 37.64,
        },
      },
    ]);
  } finally {
    await admin.context.close();
  }
});

test('повторное открытие карты в настройках: центр по метке и BackButton без изменения', async ({
  browser,
}) => {
  const title = uniqueTitle('Открыть метку');
  const destination = {
    address: 'Москва, Тверская улица, 1',
    lat: 55.82,
    lon: 37.64,
  };

  // Подготовка: группа с уже сохранённой меткой через API.
  const { event } = await apiCreateEventWithInvite(title, { destination });

  const admin = await openAs(browser, 'admin');
  try {
    const requests: Record<string, string>[] = [];
    const geocodeRequests: string[] = [];

    // Подготовка: подменяем SDK и геокодер.
    await routeMapSdk(admin.page, requests);
    await routeGeocode(admin.page, geocodeRequests);
    const map = admin.page.frameLocator('iframe[title="Яндекс Карты"]').locator('#map');

    // Действие: открываем настройки группы.
    await openAdminHubFromHome(admin.page, title);
    await openSettingsFromAdminHub(admin.page);

    // Проверка UI: в настройках сохранённый адрес и отметка метки.
    await expect(admin.page.getByLabel('Адрес', { exact: true })).toHaveValue(destination.address);
    await expect(admin.page.getByText('Точка указана')).toBeVisible();

    // Действие: открываем карту повторно кнопкой «Изменить на карте».
    await admin.page.getByRole('button', { name: 'Изменить на карте' }).click();

    // Проверка UI: центр карты — сохранённая точка; геокодер по адресу не вызывается.
    await expect(map).toHaveAttribute('data-center', '37.64,55.82');
    expect(requests).toHaveLength(1);
    expect(geocodeRequests).toEqual([]);

    // Действие: нажимаем Telegram BackButton.
    await admin.page.evaluate(() => {
      const bridge = globalThis as unknown as {
        Telegram: { WebView: { receiveEvent(name: string): void } };
      };
      bridge.Telegram.WebView.receiveEvent('back_button_pressed');
    });

    // Проверка UI: карта закрылась, адрес и метка не изменились.
    await expect(admin.page.getByRole('dialog')).toHaveCount(0);
    await expect(admin.page.getByLabel('Адрес', { exact: true })).toHaveValue(destination.address);
    await expect(admin.page.getByText('Точка указана')).toBeVisible();

    // Действие: сохраняем настройки без изменений.
    await admin.page.getByRole('button', { name: 'Сохранить', exact: true }).click();

    // Проверка UI: вернулись в хаб группы.
    await expect(admin.page.getByRole('heading', { name: title, exact: true })).toBeVisible();

    // Проверка БД: destination остался прежним.
    const rows = queryDb<{ destination: typeof destination }>(`
      SELECT destination FROM events WHERE id = ${sqlLiteral(event.id)}
    `);
    expect(rows).toEqual([{ destination }]);
  } finally {
    await admin.context.close();
  }
});

test('ссылка такси с сохранённой меткой содержит tracking id и координаты', async ({ browser }) => {
  const title = uniqueTitle('Такси с меткой');
  const destination = {
    address: 'Москва, Тверская улица, 1',
    lat: 55.82,
    lon: 37.64,
  };

  // Подготовка: группа с меткой, рейс с прибытием в прошлом и заявка Марии через API.
  const { event, code } = await apiCreateEventWithInvite(title, { destination });
  const trip = await apiCreateTrip(event.id, {
    number: 'SU 150',
    departureAt: moscowDateTime(-180),
    arrivalAt: moscowDateTime(-30),
  });
  await apiJoin(code, 'maria');
  await apiApply(event.id, 'maria', trip.id, { max_wait_minutes: 15 });

  const maria = await openAs(browser, 'maria');
  try {
    // Действие: открываем «Мою поездку» и нажимаем «Заказать такси».
    await openMyTripFromHome(maria.page, title);
    const url = await taxiLink(maria.page);

    // Проверка UI: ссылка Яндекс Go с пунктом назначения и tracking id, без start.
    expect(url.origin).toBe('https://3.redirect.appmetrica.yandex.com');
    expect(Object.fromEntries(url.searchParams)).toEqual({
      'end-lat': '55.82',
      'end-lon': '37.64',
      ref: 'fellowtravelers',
      appmetrica_tracking_id: 'e2e-tracking-id',
    });
    expect(url.searchParams.has('start')).toBe(false);

    // Проверка БД: координаты и адрес мероприятия сохранены.
    const rows = queryDb<{ destination: typeof destination }>(`
      SELECT destination FROM events WHERE id = ${sqlLiteral(event.id)}
    `);
    expect(rows).toEqual([{ destination }]);
  } finally {
    await maria.context.close();
  }
});
