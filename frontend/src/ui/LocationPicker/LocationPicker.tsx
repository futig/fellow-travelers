import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { coordinates, type Coordinates } from '../../lib/coordinates';
import { geocodeAddress, reverseGeocode } from '../../lib/geocode';
import { openExternal } from '../../lib/links';
import { yandexMapsUrl } from '../../lib/maps';
import { Button, ButtonGroup } from '../Button/Button';
import styles from './LocationPicker.module.css';

export type LocationPickerPoint = Coordinates & { address?: string };

interface Props {
  address: string;
  initial: Coordinates | null;
  onConfirm: (point: LocationPickerPoint) => void;
  onCancel: () => void;
}

type AddressResolution =
  | { kind: 'idle' }
  | { kind: 'loading' }
  | { kind: 'resolved'; address: string }
  | { kind: 'error' };

const REVERSE_TIMEOUT_MS = 10000;

async function loadMapSdk(signal: AbortSignal): Promise<Blob> {
  const request = () =>
    fetch('/event-map-sdk', {
      credentials: 'omit',
      referrerPolicy: 'origin',
      redirect: 'error',
      cache: 'no-store',
      signal,
    });
  // Один повтор при кратковременном сбое шлюза. Для отказа в ключе повтора нет.
  let response = await request();
  if ([502, 503, 504].includes(response.status)) response = await request();
  if (!response.ok || !response.headers.get('content-type')?.includes('javascript')) {
    throw new Error('SDK карты недоступен');
  }
  return response.blob();
}

export function LocationPicker({ address, initial, onConfirm, onCancel }: Props) {
  const enabled = Boolean(import.meta.env.VITE_YANDEX_MAPS_API_KEY);
  const dialog = useRef<HTMLDialogElement>(null);
  const frame = useRef<HTMLIFrameElement>(null);
  const startPoint = useRef(initial);
  const initialAddress = useRef(address);
  const reverseController = useRef<AbortController | null>(null);
  const reverseTimeout = useRef<number | null>(null);
  const [selected, setSelected] = useState(initial);
  const [status, setStatus] = useState(enabled ? 'loading' : 'unavailable');
  const [loaded, setLoaded] = useState(false);
  const [resolution, setResolution] = useState<AddressResolution>({ kind: 'idle' });

  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const timeout = window.setTimeout(() => {
      controller.abort();
      setStatus('unavailable');
    }, 15000);
    function selectPoint(point: Coordinates) {
      setSelected(point);
      if (reverseTimeout.current !== null) {
        window.clearTimeout(reverseTimeout.current);
        reverseTimeout.current = null;
      }
      reverseController.current?.abort();
      const reverse = new AbortController();
      reverseController.current = reverse;
      setResolution({ kind: 'loading' });
      const reverseTimer = window.setTimeout(() => {
        if (reverseController.current !== reverse) return;
        reverseController.current = null;
        reverseTimeout.current = null;
        reverse.abort();
        setResolution({ kind: 'error' });
      }, REVERSE_TIMEOUT_MS);
      reverseTimeout.current = reverseTimer;
      reverseGeocode(point, reverse.signal)
        .catch(() => null)
        .then((result) => {
          if (reverseController.current !== reverse) return;
          reverseController.current = null;
          window.clearTimeout(reverseTimer);
          reverseTimeout.current = null;
          setResolution(
            result?.address ? { kind: 'resolved', address: result.address } : { kind: 'error' },
          );
        });
    }
    function receive(event: MessageEvent) {
      const source = frame.current?.contentWindow;
      if (!source || event.source !== source || event.origin !== 'null') return;
      if (event.data?.type === 'map-ready') {
        window.clearTimeout(timeout);
        setStatus('ready');
      } else if (event.data?.type === 'map-error') {
        window.clearTimeout(timeout);
        setStatus('unavailable');
      } else if (event.data?.type === 'map-select') {
        const point = coordinates(event.data);
        if (point) selectPoint(point);
      }
    }
    window.addEventListener('message', receive);
    if (loaded) {
      // В sandbox Chromium не отправляет Referer. Запрашиваем SDK без cookie и данных Telegram.
      const source = frame.current?.contentWindow;
      const geocoded = startPoint.current
        ? Promise.resolve(null)
        : geocodeAddress(initialAddress.current, controller.signal).catch(() => null);
      Promise.all([loadMapSdk(controller.signal), geocoded])
        .then(([sdk, geocodedResult]) => {
          // У sandbox нет адресуемого origin. Передаём данные только текущему iframe.
          if (!controller.signal.aborted && source && source === frame.current?.contentWindow) {
            const found = startPoint.current ? null : (geocodedResult?.coordinates ?? null);
            const start = startPoint.current ?? found;
            if (found) setSelected(found);
            source.postMessage({ type: 'init-map', sdk, initial: start }, '*');
          }
        })
        .catch(() => {
          if (!controller.signal.aborted) setStatus('unavailable');
        });
    }
    return () => {
      controller.abort();
      window.clearTimeout(timeout);
      window.removeEventListener('message', receive);
      reverseController.current?.abort();
      reverseController.current = null;
      if (reverseTimeout.current !== null) {
        window.clearTimeout(reverseTimeout.current);
        reverseTimeout.current = null;
      }
    };
  }, [enabled, loaded]);

  const displayAddress = resolution.kind === 'resolved' ? resolution.address : address;

  return createPortal(
    <dialog
      ref={dialog}
      aria-label="Адрес мероприятия на карте"
      className={styles.picker}
      onCancel={(event) => {
        event.preventDefault();
        onCancel();
      }}
    >
      <h2>Укажите точку на карте</h2>
      <p className={styles.address}>{displayAddress}</p>
      {status === 'unavailable' ? (
        <>
          <p role="alert">
            Встроенная карта недоступна.{' '}
            {initial ? 'Метка сохранена.' : 'Адрес можно сохранить без метки.'}
          </p>
          <Button onClick={() => openExternal(yandexMapsUrl({ address, ...initial }))}>
            Открыть в Яндекс Картах
          </Button>
        </>
      ) : (
        <>
          <p role="status">
            {status === 'loading'
              ? 'Загрузка карты…'
              : resolution.kind === 'loading'
                ? 'Уточняем адрес…'
                : resolution.kind === 'error'
                  ? 'Не удалось определить адрес. Сохранится введённый адрес.'
                  : selected
                    ? 'Точка указана'
                    : 'Нажмите на место проведения мероприятия'}
          </p>
          <iframe
            ref={frame}
            title="Яндекс Карты"
            sandbox="allow-scripts"
            referrerPolicy="no-referrer"
            src="/event-map.html"
            onLoad={() => setLoaded(true)}
            onError={() => setStatus('unavailable')}
          />
        </>
      )}
      <ButtonGroup>
        <Button variant="secondary" onClick={onCancel}>
          Отмена
        </Button>
        {status !== 'unavailable' && (
          <Button
            disabled={!selected || status !== 'ready' || resolution.kind === 'loading'}
            onClick={() => {
              if (!selected) return;
              onConfirm(
                resolution.kind === 'resolved'
                  ? { ...selected, address: resolution.address }
                  : selected,
              );
            }}
          >
            Подтвердить
          </Button>
        )}
      </ButtonGroup>
    </dialog>,
    document.body,
  );
}
