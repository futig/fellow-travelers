import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LocationPicker } from './LocationPicker';

const address = 'Город, дом 1';
const SDK = new Blob(['/* SDK */'], { type: 'application/javascript' });

function picker(initial: { lat: number; lon: number } | null = null) {
  const confirm = vi.fn();
  const cancel = vi.fn();
  const rendered = render(
    <LocationPicker address={address} initial={initial} onConfirm={confirm} onCancel={cancel} />,
  );
  function send(data: unknown, origin?: string, source?: Window) {
    const frame = screen.getByTitle('Яндекс Карты') as HTMLIFrameElement;
    fireEvent(
      window,
      new MessageEvent('message', {
        source: source ?? frame.contentWindow,
        origin: origin ?? 'null',
        data,
      }),
    );
  }
  return { confirm, cancel, send, ...rendered };
}

function sdkResponse(sdk: Blob = SDK) {
  return {
    ok: true,
    status: 200,
    headers: new Headers({ 'Content-Type': sdk.type }),
    blob: async () => sdk,
  } as Response;
}

function geocodeJson(address: string, lon: number, lat: number) {
  return {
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
  };
}

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

type FetchHandler = (url: string, init?: RequestInit) => Response | Promise<Response>;

interface FetchRoutes {
  sdk?: FetchHandler;
  geocode?: FetchHandler;
}

function mockFetch(routes: FetchRoutes = {}) {
  const calls: { url: string; init?: RequestInit }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, init });
    if (url === '/event-map-sdk') {
      return routes.sdk ? routes.sdk(url, init) : sdkResponse();
    }
    if (url.startsWith('/event-map-geocode')) {
      return routes.geocode ? routes.geocode(url, init) : new Response(null, { status: 403 });
    }
    return new Response(null, { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);
  const sdkCalls = () => calls.filter((call) => call.url === '/event-map-sdk');
  const geocodeCalls = () => calls.filter((call) => call.url.startsWith('/event-map-geocode'));
  return { fetchMock, calls, sdkCalls, geocodeCalls };
}

describe('LocationPicker', () => {
  beforeEach(() => {
    vi.stubEnv('VITE_YANDEX_MAPS_API_KEY', 'test');
    // jsdom не во всех версиях поддерживает модальные окна.
    HTMLDialogElement.prototype.showModal ??= function () {
      this.open = true;
    };
    HTMLDialogElement.prototype.close ??= function () {
      this.open = false;
    };
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('без ключа оставляет адрес и предлагает внешний поиск без загрузки SDK', async () => {
    vi.stubEnv('VITE_YANDEX_MAPS_API_KEY', '');
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const { cancel } = picker();
    expect(screen.queryByTitle('Яндекс Карты')).not.toBeInTheDocument();
    await userEvent.click(screen.getByText('Открыть в Яндекс Картах'));
    expect(open).toHaveBeenCalledWith(
      'https://yandex.ru/maps/?text=' + encodeURIComponent(address),
      '_blank',
      'noopener',
    );
    await userEvent.click(screen.getByText('Отмена'));
    expect(cancel).toHaveBeenCalledOnce();
  });

  it('загружает SDK без данных сессии и передаёт в sandbox только скрипт и метку', async () => {
    const { sdkCalls, geocodeCalls } = mockFetch();
    const initial = { lat: 56.84, lon: 60.6 };
    picker(initial);
    const frame = screen.getByTitle('Яндекс Карты') as HTMLIFrameElement;
    expect(frame).toHaveAttribute('sandbox', 'allow-scripts');
    expect(frame).toHaveAttribute('src', '/event-map.html');
    const post = vi.spyOn(frame.contentWindow!, 'postMessage').mockImplementation(() => {});
    await act(async () => {
      fireEvent.load(frame);
    });
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith({ type: 'init-map', sdk: SDK, initial }, '*'),
    );
    expect(sdkCalls()).toHaveLength(1);
    expect(sdkCalls()[0]?.url).toBe('/event-map-sdk');
    expect(sdkCalls()[0]?.init).toEqual(
      expect.objectContaining({
        cache: 'no-store',
        credentials: 'omit',
        referrerPolicy: 'origin',
        redirect: 'error',
      }),
    );
    expect(geocodeCalls()).toHaveLength(0);
  });

  it('после 502 запрашивает загрузчик ещё раз и останавливается после второго сбоя', async () => {
    const { sdkCalls, geocodeCalls } = mockFetch({
      sdk: () => new Response(null, { status: 502 }),
    });
    picker();
    fireEvent.load(screen.getByTitle('Яндекс Карты'));
    expect(await screen.findByRole('alert')).toHaveTextContent('недоступна');
    expect(sdkCalls()).toHaveLength(2);
    expect(geocodeCalls()).toHaveLength(1);
  });

  it('не исполняет HTML вместо SDK при ошибке маршрутизации', async () => {
    mockFetch({
      sdk: () => new Response('<html></html>', { headers: { 'Content-Type': 'text/html' } }),
    });
    picker();
    fireEvent.load(screen.getByTitle('Яндекс Карты'));
    expect(await screen.findByRole('alert')).toHaveTextContent('недоступна');
  });

  it('ошибка SDK не блокирует ввод адреса', () => {
    const { send } = picker();
    send({ type: 'map-error' });
    expect(screen.getByRole('alert')).toHaveTextContent('без метки');
    expect(screen.queryByText('Подтвердить')).not.toBeInTheDocument();
  });

  it('при зависании карты сохраняет старую точку и открывает её во внешних Картах', () => {
    vi.useFakeTimers();
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const { confirm, cancel } = picker({ lat: 56.84, lon: 60.6 });
    expect(screen.getByRole('button', { name: 'Подтвердить' })).toBeDisabled();
    act(() => vi.advanceTimersByTime(15000));
    expect(screen.queryByTitle('Яндекс Карты')).not.toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Метка сохранена');
    fireEvent.click(screen.getByText('Открыть в Яндекс Картах'));
    expect(new URL(String(open.mock.calls[0]?.[0])).searchParams.get('pt')).toBe('60.6,56.84');
    fireEvent.click(screen.getByText('Отмена'));
    expect(confirm).not.toHaveBeenCalled();
    expect(cancel).toHaveBeenCalledOnce();
  });

  it('геокодирует введённый адрес и инициализирует карту найденной точкой', async () => {
    const geocode = vi.fn((url: string) => {
      expect(new URL(url, 'https://example.test').searchParams.get('geocode')).toBe(address);
      return jsonResponse(geocodeJson('Санкт-Петербург, Невский проспект, 1', 30.31, 59.93));
    });
    mockFetch({ geocode });
    const { send, confirm } = picker();
    const frame = screen.getByTitle('Яндекс Карты') as HTMLIFrameElement;
    const post = vi.spyOn(frame.contentWindow!, 'postMessage').mockImplementation(() => {});
    await act(async () => {
      fireEvent.load(frame);
    });
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        { type: 'init-map', sdk: SDK, initial: { lat: 59.93, lon: 30.31 } },
        '*',
      ),
    );
    expect(geocode).toHaveBeenCalledOnce();
    expect(screen.getByRole('button', { name: 'Подтвердить' })).toBeDisabled();
    send({ type: 'map-ready' });
    const confirmButton = screen.getByRole('button', { name: 'Подтвердить' });
    expect(confirmButton).toBeEnabled();
    await userEvent.click(confirmButton);
    expect(confirm).toHaveBeenCalledWith({ lat: 59.93, lon: 30.31 });
  });

  it('при отказе геокодера открывает карту без начальной точки', async () => {
    const { geocodeCalls } = mockFetch({
      geocode: () => new Response(null, { status: 403 }),
    });
    picker();
    const frame = screen.getByTitle('Яндекс Карты') as HTMLIFrameElement;
    const post = vi.spyOn(frame.contentWindow!, 'postMessage').mockImplementation(() => {});
    await act(async () => {
      fireEvent.load(frame);
    });
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith({ type: 'init-map', sdk: SDK, initial: null }, '*'),
    );
    expect(geocodeCalls()).toHaveLength(1);
    expect(
      new URL(geocodeCalls()[0]?.url ?? '', 'https://example.test').searchParams.get('geocode'),
    ).toBe(address);
  });

  it('передаёт только подтверждённые координаты своего iframe', async () => {
    const { geocodeCalls } = mockFetch();
    const { send, confirm } = picker();
    send({ type: 'map-ready' });
    send({ type: 'map-select', lat: 91, lon: 30 });
    send({ type: 'map-select', lat: 55, lon: 37 }, 'https://unknown.example');
    send({ type: 'map-select', lat: 55, lon: 30 }, window.location.origin);
    send({ type: 'map-select', lat: 55, lon: 30 }, undefined, window);
    expect(screen.getByRole('button', { name: 'Подтвердить' })).toBeDisabled();
    send({ type: 'map-select', lat: 55, lon: 30 });
    send({ type: 'map-select', lat: 57, lon: 60 });
    expect(confirm).not.toHaveBeenCalled();
    expect(geocodeCalls()).toHaveLength(2);
    expect(await screen.findByText(/Не удалось определить адрес/)).toBeInTheDocument();
    await userEvent.click(screen.getByText('Подтвердить'));
    expect(confirm).toHaveBeenCalledWith({ lat: 57, lon: 60 });
    expect(confirm.mock.calls[0]?.[0]).not.toHaveProperty('address');
  });

  it('отмена правки не изменяет ранее выбранную точку', async () => {
    mockFetch();
    const { send, confirm, cancel } = picker({ lat: 55, lon: 30 });
    send({ type: 'map-ready' });
    send({ type: 'map-select', lat: 57, lon: 60 });
    await userEvent.click(screen.getByText('Отмена'));
    expect(cancel).toHaveBeenCalledOnce();
    expect(confirm).not.toHaveBeenCalled();
  });

  it('уточняет адрес выбранной точки и передаёт его при подтверждении', async () => {
    let resolveGeocode!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      resolveGeocode = resolve;
    });
    const { geocodeCalls } = mockFetch({ geocode: () => pending });
    const { send, confirm } = picker({ lat: 55.75, lon: 37.61 });
    send({ type: 'map-ready' });
    send({ type: 'map-select', lat: 55.82, lon: 37.64 });

    expect(screen.getByRole('status')).toHaveTextContent('Уточняем адрес…');
    expect(screen.getByRole('button', { name: 'Подтвердить' })).toBeDisabled();
    expect(geocodeCalls()).toHaveLength(1);
    const geocodeUrl = geocodeCalls()[0]?.url ?? '';
    expect(geocodeUrl).toBe('/event-map-geocode?geocode=37.64%2C55.82');
    expect(new URL(geocodeUrl, 'https://example.test').searchParams.get('geocode')).toBe(
      '37.64,55.82',
    );

    await act(async () => {
      resolveGeocode(jsonResponse(geocodeJson('Москва, Тверская улица, 1', 37.64, 55.82)));
    });
    expect(screen.getByText('Москва, Тверская улица, 1')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Точка указана');
    const confirmButton = screen.getByRole('button', { name: 'Подтвердить' });
    expect(confirmButton).toBeEnabled();
    await userEvent.click(confirmButton);
    expect(confirm).toHaveBeenCalledWith({
      lat: 55.82,
      lon: 37.64,
      address: 'Москва, Тверская улица, 1',
    });
  });

  it('при ошибке геокодера оставляет введённый адрес и подтверждает только координаты', async () => {
    const { geocodeCalls } = mockFetch({
      geocode: () => jsonResponse({ message: 'forbidden' }, 403),
    });
    const { send, confirm } = picker({ lat: 55.75, lon: 37.61 });
    send({ type: 'map-ready' });
    send({ type: 'map-select', lat: 55.82, lon: 37.64 });

    expect(await screen.findByText(/Не удалось определить адрес/)).toBeInTheDocument();
    expect(screen.getByText(address)).toBeInTheDocument();
    expect(geocodeCalls()).toHaveLength(1);
    const confirmButton = screen.getByRole('button', { name: 'Подтвердить' });
    expect(confirmButton).toBeEnabled();
    await userEvent.click(confirmButton);
    expect(confirm).toHaveBeenCalledWith({ lat: 55.82, lon: 37.64 });
  });

  it('игнорирует ответ предыдущего обратного геокодера и использует последний', async () => {
    const resolvers: Array<(response: Response) => void> = [];
    const signals: Array<AbortSignal | null | undefined> = [];
    mockFetch({
      geocode: (url, init) => {
        expect(url).toContain('/event-map-geocode?geocode=');
        signals.push(init?.signal);
        return new Promise<Response>((resolve) => resolvers.push(resolve));
      },
    });
    const { send, confirm } = picker({ lat: 55.75, lon: 37.61 });
    send({ type: 'map-ready' });
    send({ type: 'map-select', lat: 55.8, lon: 37.6 });
    send({ type: 'map-select', lat: 55.82, lon: 37.64 });

    expect(signals).toHaveLength(2);
    expect(signals[0]?.aborted).toBe(true);
    expect(signals[1]?.aborted).toBe(false);

    await act(async () => {
      resolvers[1]?.(jsonResponse(geocodeJson('Последний адрес', 37.64, 55.82)));
    });
    expect(screen.getByText('Последний адрес')).toBeInTheDocument();
    await act(async () => {
      resolvers[0]?.(jsonResponse(geocodeJson('Первый адрес', 37.6, 55.8)));
    });
    expect(screen.queryByText('Первый адрес')).not.toBeInTheDocument();
    expect(screen.getByText('Последний адрес')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Подтвердить' }));
    expect(confirm).toHaveBeenCalledWith({
      lat: 55.82,
      lon: 37.64,
      address: 'Последний адрес',
    });
  });

  it('при зависании обратного геокодера через 10 секунд разрешает подтвердить координаты', () => {
    vi.useFakeTimers();
    let signal: AbortSignal | null | undefined;
    mockFetch({
      geocode: (_url, init) => {
        signal = init?.signal;
        return new Promise<Response>((_, reject) => {
          init?.signal?.addEventListener('abort', () =>
            reject(new DOMException('Aborted', 'AbortError')),
          );
        });
      },
    });
    const { send, confirm } = picker({ lat: 55.75, lon: 37.61 });
    send({ type: 'map-ready' });
    send({ type: 'map-select', lat: 55.82, lon: 37.64 });
    expect(screen.getByRole('status')).toHaveTextContent('Уточняем адрес…');
    act(() => vi.advanceTimersByTime(10000));
    expect(screen.getByRole('status')).toHaveTextContent('Не удалось определить адрес');
    expect(signal?.aborted).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Подтвердить' }));
    expect(confirm).toHaveBeenCalledWith({ lat: 55.82, lon: 37.64 });
  });

  it('при размонтировании прерывает обратный геокодер и очищает таймеры', async () => {
    vi.useFakeTimers();
    let signal: AbortSignal | null | undefined;
    mockFetch({
      geocode: (_url, init) => {
        signal = init?.signal;
        return new Promise<Response>((_, reject) => {
          init?.signal?.addEventListener('abort', () =>
            reject(new DOMException('Aborted', 'AbortError')),
          );
        });
      },
    });
    const { send, unmount } = picker({ lat: 55.75, lon: 37.61 });
    send({ type: 'map-ready' });
    send({ type: 'map-select', lat: 55.82, lon: 37.64 });
    expect(signal?.aborted).toBe(false);
    expect(vi.getTimerCount()).toBeGreaterThan(0);
    unmount();
    expect(signal?.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
    await act(async () => {});
  });
});
