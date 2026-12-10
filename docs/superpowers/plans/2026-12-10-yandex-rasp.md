# Яндекс.Расписания: самолёты и поезда, поиск и обновление

Дата: 2026-12-10. Ветка: `feature/yandex-rasp` (ответвляется от `feature/trains`).

## Решение

Подключаем [API Яндекс.Расписаний](https://yandex.ru/dev/rasp/doc/ru/) как единственного
внешнего поставщика рейсов. AeroAPI убираем: он платный и не умеет поезда, а Яндекс отдаёт
оба вида транспорта. Яндекс отдаёт **только расписание** — фактических задержек, отмен и
расчётного времени прибытия у него нет. Поэтому:

- `estimated_arrival` у рейсов поставщика всегда `null`;
- `scheduled` / `departed` / `landed` выводятся из плановых времени отправления и прибытия;
- `delayed` и `cancelled` поставщик не отдаёт.

Поиск у Яндекса — только по маршруту (откуда/куда) и дате; поиска по номеру рейса нет.

## Контракт

Источник истины — `docs/contracts/openapi.yaml` (обновлён этим планом):

- Удалён `GET /flights/search`.
- `GET /events/{event_id}/trips/search` — поиск самолётов/поездов по маршруту.
  Параметры: `mode`, `departure_location_id`, `arrival_location_id`, `date`,
  необязательный `number`. Возвращает `ProviderTrip[]` — **не сохраняет** рейсы в группу.
- `POST /events/{event_id}/trips/provider` — сохранить выбранный рейс. Тело
  `ProviderTripInput`: `mode`, `provider_ref`, `number`, `departure_location_id`,
  `arrival_location_id`, `date`. Бэкенд повторно спрашивает поставщика, находит рейс по
  `provider_ref` (или по номеру и дате, если uid сменился) и сохраняет в группу.
  Ответ — `Trip`, повторное сохранение обновляет существующий рейс.
- Коды ошибок: `TRIP_PROVIDER_UNAVAILABLE` (503) вместо `FLIGHT_PROVIDER_UNAVAILABLE`,
  новый `TRIP_NOT_FOUND` (404) — поставщик больше не отдаёт выбранный рейс.
- Обе точки поиска должны соответствовать режиму: `flight` — аэропорты, `train` — вокзалы.

## Данные точек

`locations.provider_code` (nullable, String(16)): код точки у поставщика.

- Аэропорты: `provider_code` не заполняем, адаптер передаёт IATA-код (`code`) и `system=iata`.
- Вокзалы: `provider_code` — код Яндекса `s<цифры>`; в `data/stations.csv` добавляется
  колонка `provider_code`. Сиды проверяют формат `s\d{5,10}` и обязательность для вокзалов.

Коды вокзалов (проверены по `rasp.yandex.ru/station/...`):

| Код | Вокзал | provider_code |
| --- | --- | --- |
| MOW-LEN | Ленинградский | s2006004 |
| MOW-KAZ | Казанский | s2000003 |
| MOW-YAR | Ярославский | s2000002 |
| MOW-KUR | Курский | s2000001 |
| MOW-PAV | Павелецкий | s2000005 |
| MOW-KIE | Киевский | s2000007 |
| MOW-BEL | Белорусский | s2000006 |
| MOW-SAV | Савёловский | s2000009 |
| MOW-RIZ | Рижский | s2000008 |
| MOW-VOS | Восточный | s9879173 |
| SPB-MOS | Московский | s9602494 |
| SPB-LAD | Ладожский | s9602499 |
| SPB-VIT | Витебский | s9602496 |
| SPB-FIN | Финляндский | s9602497 |
| SPB-BAL | Балтийский | s9602498 |
| KZN-1 | Казань-Пассажирская | s9623141 |
| NNO-MOS | Нижний Новгород-Московский | s9612089 |
| KRD-1 | Краснодар-1 | s9613602 |
| SOC-1 | Сочи | s9613034 |
| AER-1 | Адлер | s9613054 |
| RND-GLA | Ростов-Главный | s9612913 |
| VRN-1 | Воронеж-1 | s2014001 |
| VLG-1 | Волгоград-1 | s2020500 |
| SAM-1 | Самара-Пассажирская | s9606096 |
| SRT-1 | Саратов-1 | s9623135 |
| ULY-1 | Ульяновск-Центральный | s9606620 |
| KUF-1 | Уфа-Пассажирская | s9606364 |
| PEE-2 | Пермь-2 | s9607774 |
| EKB-1 | Екатеринбург-Пассажирский | s9607404 |
| CSY-1 | Челябинск-Пассажирский | s9609235 |
| TYR-1 | Тюмень | s9607503 |
| OMS-1 | Омск-Пассажирский | s9610384 |
| NSK-GLA | Новосибирск-Главный | s9610189 |
| BRN-1 | Барнаул | s9610483 |
| KRY-1 | Красноярск-Пассажирский | s9608687 |
| IKT-1 | Иркутск-Пассажирский | s2054001 |
| VVO-1 | Владивосток | s9608404 |
| KGD-YUZ | Калининград-Южный | s9623137 |
| MUR-1 | Мурманск | s9602693 |
| ARH-1 | Архангельск-Город | s2010400 |
| TUL-1 | Тула-1-Курская | s9623131 |
| TVER-1 | Тверь | s9603093 |
| YAR-MOS | Ярославль-Московский | s9603935 |
| VLA-1 | Владимир | s2060340 |

## Бэкенд

### Пакет поставщика `app/providers/`

AeroAPI (`app/flights/`) удаляется. Новый пакет:

```python
@dataclass(frozen=True, slots=True)
class TripInfo:
    provider_ref: str          # uid нитки у Яндекса
    mode: TransportMode
    number: str                # уже нормализованный
    departure_code: str        # IATA или s-код
    arrival_code: str
    scheduled_departure: datetime  # aware UTC
    scheduled_arrival: datetime
    estimated_arrival: datetime | None
    status: TripStatus

@dataclass(frozen=True, slots=True)
class TripQuery:
    mode: TransportMode
    departure_code: str
    arrival_code: str
    on_date: date              # дата отправления в поясе точки отправления
    number: str | None = None

@dataclass(frozen=True, slots=True)
class ProviderTripRef:
    provider_ref: str
    mode: TransportMode
    number: str
    departure_code: str
    arrival_code: str
    on_date: date

class TripProvider(Protocol):
    async def search(self, query: TripQuery) -> list[TripInfo]: ...
    async def refresh(self, ref: ProviderTripRef) -> TripInfo | None: ...
```

`YandexRaspProvider`:

- `__init__(base_url, api_key, timeout=10.0)`, заголовок `Authorization: <key>`
  (документация допускает ключ в заголовке; в URL и логи он не попадает).
- `GET {base}/search/` с `format=json`, `lang=ru_RU`, `from`, `to`, `date`,
  `transport_types=plane|train`, `limit=100`, `show_systems=yandex`,
  `system=iata` для `flight`, `system=yandex` для `train`.
- Разбор только `segments`; `interval_segments` игнорируются. Время
  `departure`/`arrival` — ISO 8601 со смещением, в `TripInfo` переводится в UTC.
- Номер из `thread.number` нормализуется `normalize_trip_number` по режиму.
- `refresh` вызывает `search` по маршруту и дате и ищет рейс: сначала по `uid`,
  затем по номеру и точному `scheduled_departure`, затем по единственному рейсу с таким номером.
  Не найден — `None` (данные Яндекса не меняем: отмен он не отдаёт).
- HTTP >= 400, сеть, таймаут, `error` в JSON — `ProviderUnavailableError`.
  Текст ответа в исключение и логи не попадает.
- Пустой ключ → `get_provider()` возвращает `None`; поиск/сохранение отвечают 503,
  воркер не опрашивает.

### Сервисы

`app/services/trips_provider.py` (заменяет `services/flights.py`):

- `get_provider()` — `YandexRaspProvider`, если задан `YANDEX_RASP_API_KEY`, иначе `None`.
- `provider_unavailable()` — `AppError(TRIP_PROVIDER_UNAVAILABLE, ..., 503)`.
- `search_provider_trips(...)` — загрузить точки по id, проверить вид и `provider_code`,
  вызвать `provider.search`, вернуть `FoundTrip` (info + точки), не сохраняя.
- `save_provider_trip(...)` — повторный `search`, поиск по `provider_ref`/номеру,
  `lock_event`, upsert по `(event, mode, number, scheduled_departure)`, `commit`,
  вернуть `Trip` с локациями. Если рейс не найден — `AppError(TRIP_NOT_FOUND, ..., 404)`.
- `_save_trip` — общий upsert: `mode`, `number`, локации, времена, `status`, `source=provider`,
  `provider_ref`; при сдвиге `effective_arrival` — `enqueue_reconcile`. Без истории и
  уведомлений (как старый поиск): результат виден запросившему.
- `derive_status(now, scheduled_departure, scheduled_arrival)`:
  `now >= arrival → landed`, `now >= departure → departed`, иначе `scheduled`.
  Применяется только в опросе (там есть переданный `now`); превью и сохранение берут
  `info.status` (`scheduled`) — иначе рейс с датой в прошлом сразу стал бы `landed`.
- `poll_due_trips`:
  - выбирает рейсы с `provider_ref IS NOT NULL` (в том числе ручные правки provider-рейсов:
    следующий опрос снова делает их данными поставщика) с join на `events`;
  - сортирует дью по `scheduled_departure` (сначала ближайшие);
  - по одному рейсу в своей транзакции под `lock_event`, перечитывает с обеими локациями;
  - `ProviderTripRef.on_date` — дата `scheduled_departure` в таймзоне точки отправления;
  - `provider.refresh`; `None` → `NO_DATA`, двигаем `updated_at`;
  - изменённые поля (`scheduled_departure`, `scheduled_arrival`, `estimated_arrival`, `status`)
    → история `provider_update`, при сдвиге `effective_arrival` — пересчёт, при любом
    изменении — уведомление `trip_changed`; без изменений — только `updated_at`;
  - бэкофф при `ProviderUnavailableError` — как сейчас (5 мин … 1 час в памяти процесса);
  - бюджет запросов: `YANDEX_RASP_POLL_BUDGET` (по умолчанию 400) на календарные сутки UTC.
    Счётчик в памяти воркера; исчерпан — скан пропускается до следующих суток.
    Ручной поиск из API в бюджет воркера не входит; суммарный бесплатный лимит Яндекса
    ~480 запросов в сутки, поэтому бюджет оставляет запас на поиск.
- `poll_after` не меняется; `LANDED`/`CANCELLED` и +2 часа после прибытия — стоп.
- Метрики: `FlightPollOutcome` → `TripPollOutcome`, `ft_flight_polls_total` →
  `ft_trip_polls_total`. Обновить тесты и `docs`.

### API

`app/api/v1/trips.py` (или отдельный `trip_search.py`):

- `GET /events/{event_id}/trips/search` — `get_event_for_member`, параметры
  `mode`, `departure_location_id`, `arrival_location_id`, `date`, `number`.
  Валидация номера по режиму (`trip_number_re`), нормализация.
  Ответ — `ProviderTrip.build(found)`.
- `POST /events/{event_id}/trips/provider` — `get_event_for_member`,
  `ProviderTripInput` (`extra="forbid"`), сохранение, ответ 201 `Trip.build`.
- `Flights`-роутер и `app/flights/` удалить, `main.py` обновить.
- `schemas/trip.py`: `ProviderTrip`, `ProviderTripInput`, `ProviderTrip.build`;
  `ProviderTrip` отдаёт `effective_arrival = estimated_arrival or scheduled_arrival`,
  `source=provider`, `updated_at=now`; время со смещением своей точки.

### Конфигурация и деплой

- `config.py`: удалить `flight_provider_token`, `flight_provider_base_url`; добавить
  `yandex_rasp_api_key: SecretStr = SecretStr("")`,
  `yandex_rasp_base_url: str = "https://api.rasp.yandex-net.ru/v3.0"`,
  `yandex_rasp_poll_budget: int = 400` (>= 0).
- `.env.example`, root `docker-compose.yml`, `deploy/docker-compose.prod.yml`:
  заменить `FLIGHT_PROVIDER_TOKEN` на `YANDEX_RASP_API_KEY`; прод читает ключ из
  `/run/secrets/yandex_rasp_api_key` (api и worker монтируют один каталог `api`).
- `deploy/install-secrets.py`, `.github/scripts/upload-runtime-secrets.py`,
  `.github/workflows/deploy.yml`: добавить `YANDEX_RASP_API_KEY`; пустое значение
  допустимо (поиск и опрос выключены).
- `docs/deploy.md`: секрет `YANDEX_RASP_API_KEY` в таблице GitHub Secrets.

### Миграция 0008

- `locations.provider_code` (`String(16)`, nullable).
- Очистить старые provider-ссылки: `UPDATE trips SET source='manual', provider_ref=NULL
  WHERE source='provider'` — после удаления AeroAPI их нельзя обновлять; данные рейсов
  остаются, админ может пересоздать их через поиск.
- Проверить downgrade: удалить колонку; данные рейсов не восстанавливаются.

## Фронтенд

1. Перегенерировать `src/api/schema.d.ts` (`npm run gen:api`).
2. `src/api/flights.ts` заменить на `src/api/tripSearch.ts`:
   - `searchProviderTrips(eventId, params)` → `ProviderTrip[]`;
   - `saveProviderTrip(eventId, input)` → `Trip`.
3. Хуки: `useSearchProviderTrips` (query, ключ включает event/mode/точки/дату/номер) и
   `useSaveProviderTrip`.
4. Мастер заявки, шаг «Рейс»:
   - вместо «Найти по номеру» — экран поиска по маршруту: переключатель «Самолёт / Поезд»,
     `LocationPicker` для точки отправления и прибытия (kind по режиму), дата, необязательный
     номер; кнопка «Найти».
   - результаты — `ProviderTrip` в существующих карточках (`TripInfo`/`TripOption`
     принимают `Omit<Trip,'id'|'event_id'>`); при выборе вызвать `saveProviderTrip`,
     затем продолжить мастер с полученным `Trip`.
   - `503 TRIP_PROVIDER_UNAVAILABLE` показывается как «Сервис поиска недоступен…»;
     `404 TRIP_NOT_FOUND` — «Рейс больше не доступен, поищите снова».
   - убрать особый случай «поездной номер не ищем у поставщика»: поезда теперь тоже ищутся.
5. Тесты: поиск по маршруту для обоих режимов, сохранение выбранного, недоступность
   поставщика, отсутствие рейса, отсутствие регрессий у ручных рейсов.

## Порядок работ (параллельно)

1. **Контракт и план** — сделано.
2. **A. Данные и конфигурация** (независимо): модель, миграция 0008, сиды, CSV,
   config, .env.example, docker-compose, deploy-скрипты, тесты конфигурации/сидов.
3. **B. Пакет поставщика** (независимо): `app/providers/`, чистый разбор и HTTP,
   unit-тесты на фикстурах ответа (без сети).
4. **D. Фронтенд** (независимо, по контракту): API-клиент, экран поиска, сохранение,
   тесты, `gen:api`, линтеры.
5. **C. Сервисы/API/воркер** (после A и B): удаление AeroAPI, `services/trips_provider.py`,
   роутер, схемы, метрики, тесты API/опроса/воркера.
6. **Ревью**: `ruff check .`, `ruff format --check .`, `mypy`, `pytest -q -W error`
   (своя TEST_DATABASE_URL), фронт — `npm run lint`, `format:check`, `typecheck`, `test`,
   `build`, `check:api`.

## Критерии готовности

- Участник ищет самолёт или поезд по маршруту и дате (номер необязателен), видит рейсы
  Яндекса и сохраняет выбранный в группу.
- Ручные рейсы и старые данные не ломаются; рейс поставщика можно править админом,
  следующий опрос возвращает данные поставщика.
- Воркер периодически обновляет рейсы поставщика по расписанию, не превышая бюджет;
  изменения пишут историю, ставят пересчёт и уведомление; без изменений — тишина.
- Без `YANDEX_RASP_API_KEY` поиск отвечает 503, ручное ведение работает, воркер не опрашивает.
- Контракт, README контрактов, `docs/backend-plan.md`, `docs/frontend-plan.md` обновлены;
  все проверки зелёные.
