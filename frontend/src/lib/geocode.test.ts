import { afterEach, describe, expect, it, vi } from 'vitest';
import { geocodeAddress, reverseGeocode } from './geocode';

function geoObject(options: {
  pos?: unknown;
  text?: unknown;
  formatted?: unknown;
  geocoderMeta?: unknown;
}) {
  return {
    GeoObject: {
      metaDataProperty: {
        GeocoderMetaData: options.geocoderMeta ?? {
          text: options.text,
          Address: options.formatted === undefined ? undefined : { formatted: options.formatted },
        },
      },
      Point: { pos: options.pos ?? '37.617635 55.755814' },
    },
  };
}

function payload(featureMember: unknown) {
  return { response: { GeoObjectCollection: { featureMember } } };
}

function jsonResponse(body: unknown) {
  return new Response(JSON.stringify(body), {
    headers: { 'Content-Type': 'application/json; charset=utf-8' },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('geocodeAddress', () => {
  it('запрашивает прокси с закодированным адресом и разбирает координаты и текст', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse(
        payload([
          geoObject({
            text: ' Россия, Москва, Тверская улица, 1 ',
            formatted: 'Москва, Тверская улица, 1',
          }),
        ]),
      ),
    );
    vi.stubGlobal('fetch', fetchMock);
    const controller = new AbortController();

    const result = await geocodeAddress('  Москва, Тверская улица, 1  ', controller.signal);

    expect(result).toEqual({
      coordinates: { lat: 55.755814, lon: 37.617635 },
      address: 'Россия, Москва, Тверская улица, 1',
    });
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe(
      '/event-map-geocode?' +
        new URLSearchParams({ geocode: 'Москва, Тверская улица, 1' }).toString(),
    );
    expect(url).not.toContain('Москва');
    expect(init).toEqual({
      credentials: 'omit',
      referrerPolicy: 'origin',
      redirect: 'error',
      cache: 'no-store',
      signal: controller.signal,
    });
  });

  it('берёт из featureMember первый результат, в том числе когда это не массив', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(
        jsonResponse(
          payload([
            geoObject({ text: 'Первый', pos: '60.6 56.84' }),
            geoObject({ text: 'Второй', pos: '37.6 55.7' }),
          ]),
        ),
      );
    vi.stubGlobal('fetch', fetchMock);
    expect(await geocodeAddress('Город')).toEqual({
      coordinates: { lat: 56.84, lon: 60.6 },
      address: 'Первый',
    });

    fetchMock.mockResolvedValue(jsonResponse(payload(geoObject({ text: 'Один' }))));
    expect(await geocodeAddress('Город')).toEqual({
      coordinates: { lat: 55.755814, lon: 37.617635 },
      address: 'Один',
    });
  });

  it('использует Address.formatted, если текста нет или он пустой', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse(payload([geoObject({ formatted: ' Москва, Арбат ' })])));
    vi.stubGlobal('fetch', fetchMock);
    expect(await geocodeAddress('Арбат')).toEqual({
      coordinates: { lat: 55.755814, lon: 37.617635 },
      address: 'Москва, Арбат',
    });

    fetchMock.mockResolvedValue(
      jsonResponse(payload([geoObject({ text: '  ', formatted: 'Москва, Арбат' })])),
    );
    expect(await geocodeAddress('Арбат')).toEqual({
      coordinates: { lat: 55.755814, lon: 37.617635 },
      address: 'Москва, Арбат',
    });
  });

  it('возвращает null для пустого адреса без запроса', async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    expect(await geocodeAddress('   ')).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('возвращает null без адреса, если его не удалось извлечь', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(jsonResponse(payload([geoObject({ text: ' ', formatted: ' ' })]))),
    );
    expect(await geocodeAddress('Город')).toEqual({
      coordinates: { lat: 55.755814, lon: 37.617635 },
      address: null,
    });
  });

  it.each([
    ['не строка', 42],
    ['одно число', '37.617635'],
    ['три числа', '37.617635 55.755814 1'],
    ['нечисловые значения', 'abc def'],
    ['широта вне диапазона', '37.617635 91'],
    ['долгота вне диапазона', '181 55.755814'],
  ])('возвращает null при невалидных координатах: %s', async (_, pos) => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(jsonResponse(payload([geoObject({ pos, text: 'Город' })]))),
    );
    expect(await geocodeAddress('Город')).toBeNull();
  });

  it.each([
    ['ответ не JSON', new Response('<html></html>', { headers: { 'Content-Type': 'text/html' } })],
    [
      'ошибка HTTP',
      new Response('{}', { status: 403, headers: { 'Content-Type': 'application/json' } }),
    ],
    ['битый JSON', new Response('{', { headers: { 'Content-Type': 'application/json' } })],
    ['неожиданная структура', jsonResponse({ response: {} })],
  ])('возвращает null: %s', async (_, response) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response));
    expect(await geocodeAddress('Город')).toBeNull();
  });

  it('возвращает null при сетевой ошибке или отмене', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));
    expect(await geocodeAddress('Город')).toBeNull();
  });
});

describe('reverseGeocode', () => {
  it('передаёт координаты через запятую в порядке lon,lat', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse(payload([geoObject({ text: 'Москва, Тверская улица, 1' })])));
    vi.stubGlobal('fetch', fetchMock);

    const result = await reverseGeocode({ lat: 55.755814, lon: 37.617635 });

    expect(result).toEqual({
      coordinates: { lat: 55.755814, lon: 37.617635 },
      address: 'Москва, Тверская улица, 1',
    });
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/event-map-geocode?geocode=37.617635%2C55.755814');
    expect(init).toEqual(
      expect.objectContaining({
        credentials: 'omit',
        referrerPolicy: 'origin',
        redirect: 'error',
        cache: 'no-store',
      }),
    );
  });

  it('возвращает null при ошибке геокодера', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 502 })));
    expect(await reverseGeocode({ lat: 55.755814, lon: 37.617635 })).toBeNull();
  });
});
