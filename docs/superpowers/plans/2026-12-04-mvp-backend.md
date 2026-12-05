# MVP бэкенда — план реализации (M-01…M-06)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to
> implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Доделать MVP бэкенда по `docs/backend-plan.md` (M-01…M-06): поставщик рейсов с опросом,
правка назначенных заявок и исправление «Уехал», ручные составы/табло/отметки админа, уведомления
через бота, ссылка Яндекс Go, удаление данных через неделю.

**Architecture:** Существующие слои без изменений: тонкие роутеры `app/api/v1/*`, сценарии
`app/services/*` (commit за функцией-сценарием), чистый подбор `app/matching/*`. Очередь
`background_jobs` остаётся для пересчёта трансферов; для уведомлений — отдельная таблица-аутбокс
`notifications` (нужен свой ключ дедупликации с `trip_id`, которого нет у общего уникального
индекса заданий). Воркер получает три новых цикла: уведомления, опрос рейсов, удаление по
хранению. Опрос рейсов и поиск идут через `FlightProvider` (AeroAPI v4, HTTP на aiohttp —
транзитивная зависимость aiogram, pyproject не меняется).

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2 async, Alembic, aiogram 3, aiohttp, pytest.

**Spec:** `docs/backend-plan.md` (разделы «Подбор», «MVP»), `docs/contracts/openapi.yaml`
(все MVP-эндпоинты уже описаны, `x-stage: mvp`), `docs/contracts/README.md`,
`docs/Capabilities_Poputchiki.md` → `docs/capabilities.md` (CAP-01…12).

## Global Constraints

- **Ничего не коммитить** (прямое указание пользователя): все шаги «Commit» из обычного цикла
  пропущены, результат остаётся незакономмленным в рабочем дереве.
- Контракт первичен: сначала `docs/contracts/openapi.yaml` (сделано в задаче T0), потом код.
  Ответы API обязаны ему соответствовать; тесты API проверяют каждый ответ хелпером
  `tests/helpers/contract.py::assert_contract`.
- Ошибки только `AppError(ErrorCode.X, "русский текст", status)`; не член группы и не админ → 404.
- Время в UTC с таймзоной; в ответах API — смещение аэропорта (`to_local`).
- В логах нет телефонов, имён, username, telegram_id, initData, invite-кодов. `hide_parameters`
  уже включён; новые логи следуют тому же правилу (имена классов исключений — да, тексты — нет).
- Лейблы метрик — только из закрытых множеств (см. шапку `app/observability/metrics.py`).
- `pyproject.toml` НЕ меняется (uv на машине нет, lock не перегенерировать). aiohttp можно
  импортировать напрямую: он приходит с aiogram (комментарий в коде обязателен).
- Проверки после каждой задачи: `cd backend && .venv/Scripts/ruff check . && .venv/Scripts/ruff
  format --check . && .venv/Scripts/mypy && .venv/Scripts/pytest -q -W error` (БД:
  `docker compose -f ../docker-compose.yml up -d --wait db`, тестовая БД по умолчанию
  `fellow_travelers_test`; параллельным исполнителям — свой `TEST_DATABASE_URL=
  postgresql+asyncpg://fellow:fellow@localhost:5434/fellow_<задача>_test`).
- Windows: python из `.venv/Scripts/`, alembic-миграции тестируются существующими тестами
  `tests/models/test_migrations.py` автоматически.
- Стиль кода: докстринги на русском с «почту/для чего», аннотации `Mapped[...]`, `from __future__`
  не используется (как в существующем коде).

## Допущения по открытым вопросам (закрепляем до ответа заказчика)

| Вопрос | Допущение | Где |
| --- | --- | --- |
| Интервал опроса < 6 ч | 15 минут | `services/flights.poll_after` |
| Конец обновлений рейса | `landed`/`cancelled` либо через 2 ч после расчётного прибытия | `poll_after` |
| Адресаты уведомлений | Все участники группы; админу — копия со ссылкой `admin_<id>` | `services/notifications` |
| О чём сообщаем | Изменение состава трансфера, изменение рейса, смена точек; отъезды и вход/выход из группы — нет | те же |
| Исправление «Уехал» | `departed=false`: в свой трансфер, если он active и состав совместим, иначе в поиск; solo остаётся solo; уехавший трансфер не возвращается | `services/applications.set_my_marks` |
| PUT назначенной заявки | Совместима с оставшимися → остаётся assigned; иначе выходит из трансфера и идёт в подбор | `services/applications.upsert_my_application` |
| Ручные составы | Заявки из поиска/solo/этого же трансфера (не уехавшие, не отменённые); состав не дополняется автоматически (`origin=admin`); уехавшие члены остаются в составе и в проверках не участвуют | `services/admin` |
| Изменение точек админом | Составы трансферов не пересчитываются; участникам уходит уведомление | `services/events` |
| Удаление данных | Группа целиком через 7 дней после последнего отъезда (max `departed_at`); нет отъездов — через 7 дней после `ends_on`. Профили и телефоны пользователей сохраняются; старые коды дают `INVITE_NOT_FOUND` | `services/retention` |
| Ссылка Яндекс Go | Нужны координаты обеих точек и `YANDEX_GO_TRACKING_ID`; иначе `null` | `services/taxi` |
| Дата в поиске рейса | Дата вылета; окно запроса ±1 сутки вокруг неё (UTC) | `flights/aeroapi` |
| Неизвестный аэропорт у поставщика | Рейс пропускается (справочник `locations` только из сидов) | `services/flights` |
| Ручные рейсы и поставщик | Поиск/опрос может обновить и `source=manual` запись (разрешено CAP-05), `source` меняется на `provider` | `services/flights` |

## Review Focus

1. **Ночные/соседние сутки в датах рейсов** — окно поиска ±1 сутки и отображение локального
   времени не должны терять рейсы или смешивать даты. Тест: в T2 (кейс с вылетом за сутки до
   запрошенной даты не попадает, в пределах — попадает).
2. **Дедупликация уведомлений** — серия изменений в одной транзакции даёт одну рассылку, а
   `trip_changed` двух разных рейсов не склеивается (NULLS NOT DISTINCT). Тест: в T1.
3. **Инварианты подбора при ручных составах** — после админ-правок составы по-прежнему
   проходят `is_compatible`, заявка не в двух трансферах, история восстанавливает составы
   (`tests/helpers/audit_replay.assert_history_matches_transfers`). Тест: в T5, T10.
4. **Обновление без изменений** — опрос рейса без изменений не пишет аудит, не ставит
   задание пересчёта, не создаёт уведомление, но двигает время последнего опроса. Тест: в T3.
5. **Поведение старых ссылок после удаления группы** — код приглашения и эндпоинты удалённой
   группы отвечают 404/`INVITE_NOT_FOUND`, участие в других группах и профиль живы. Тест: в T8.

---

### Task T1: Очередь уведомлений и рассылка через бота (M-04, инфраструктура)

**Files:**
- Create: `backend/app/models/notification.py`, `backend/migrations/versions/0005_notifications.py`,
  `backend/app/services/notifications.py`, `backend/app/bot/sender.py`,
  `backend/tests/services/test_notifications.py`
- Modify: `backend/app/models/enums.py` (+`NotifyKind`), `backend/app/models/__init__.py`,
  `backend/app/observability/metrics.py`, `backend/app/bot/texts.py`, `backend/app/worker/__init__.py`,
  `backend/app/services/matching.py`, `backend/app/services/trips.py`, `backend/tests/factories.py`

**Interfaces (Produces):**
- `app.models.NotifyKind(StrEnum)`: `TRIP_CHANGED="trip_changed"`, `TRANSFERS_CHANGED="transfers_changed"`,
  `EVENT_POINTS_CHANGED="event_points_changed"`. Статус — существующий `JobStatus` (pending/failed).
- Модель `Notification` (`app/models/notification.py`, таблица `notifications`): `id` UUID pk,
  `event_id` UUID FK `events.id` ondelete CASCADE, `kind` `str_enum(NotifyKind, name="notify_kind",
  length=32)`, `trip_id: UUID | None` (без FK, как у jobs), `status` `str_enum(JobStatus,
  name="job_status")` (переиспользуем существующий тип БД), `attempts: int` default 0,
  `run_after` timestamptz default now(), `last_error: str | None` String(128), `created_at`
  timestamptz default now(). Индексы: `ix_notifications_event_id`; частичный уникальный
  `uq_notifications_pending (event_id, kind, trip_id) WHERE status='pending'` с
  `postgresql_nulls_not_distinct=True` (PG16; иначе NULL-trip_id ломает дедупликацию);
  частичный `ix_notifications_pending_run_after (run_after) WHERE status='pending'`.
- `enqueue_notification(session, *, event_id: UUID, kind: NotifyKind, trip_id: UUID | None = None)
  -> None` — `INSERT ... ON CONFLICT DO NOTHING` по частичному уникальному индексу (литерал
  `index_where`, как в `services/jobs.enqueue_reconcile`); без flush и commit. Повторный вызов в
  той же транзакции не создаёт дубль; `trip_changed` разных рейсов одной группы — разные строки.
- `async def process_next_notification(session_factory, bot) -> bool` — берёт одно `pending` c
  `run_after <= now()` по `FOR UPDATE SKIP LOCKED`; False, если нет. Шлёт сообщения всем адресатам,
  удаляет строку и commit — успех аналогичен `process_next` в `services/jobs.py`; при исключении —
  `attempts += 1`, `run_after = now() + retry_delay(attempts)` (переиспользовать
  `services.jobs.retry_delay`), после 8 попыток `failed`; запись ошибки — отдельной короткой
  транзакцией по образцу `_register_failure`, в `last_error` только имя класса исключения.
- `build_bot() -> Bot` в `app/bot/sender.py` — aiogram `Bot` с токеном из настроек, с
  `RelaySession`, если задан `telegram_relay_url` (как в `app/bot/__main__.py`).
- Цикл воркера: `run(stop, *, poll_interval=2.0, notify_bot: Bot | None = None)` — после дрейна
  заданий дренит уведомления тем же `process_next_notification` (каждый опрос, чтобы уходили
  «сразу»); `notify_bot=None` → ленивый `build_bot()` при первой необходимости (не строить, если
  очередь пуста — тесты и стенды без токена не должны падать).
- Метрики (`observability/metrics.py`): `ft_notifications_total{kind, outcome}` (outcome из
  `JobOutcome`), `ft_notifications_sent_total{kind}` — доставленные сообщения, обе — счётчики;
  инкремент после commit (прямой, цикл воркера коммитит сам, `defer` не нужен).
- Тексты (`bot/texts.py`): `NOTIFY_TRIP_CHANGED = "Изменились данные рейса {number}. Новое
  расчётное время прибытия: {arrival}."`, `NOTIFY_TRANSFERS_CHANGED = "Изменился состав трансфера
  — откройте поездку, чтобы увидеть актуальных попутчиков."`, `NOTIFY_EVENT_POINTS_CHANGED =
  "Администратор изменил точки поездки. Проверьте место сбора и маршрут."`,
  `NOTIFY_OPEN_TRIP_BUTTON = "Открыть поездку →"`, `NOTIFY_OPEN_ADMIN_BUTTON = "Открыть
  управление →"`. Формат сообщения: `{название группы}\n{текст}` + одна inline-кнопка:
  участникам `keyboards.mini_app_link(f"event_{event_id}")`, админу
  `mini_app_link(f"admin_{event_id}")`. Время прибытия — `to_local(trip.effective_arrival,
  trip.arrival_location.timezone).strftime("%d.%m %H:%M")`; рейс удалён к моменту отправки —
  строка уведомления просто удаляется без отправки.

**Хуки событий (в этой же задаче — все источники):**
- `services/matching.py`: в `_place` после записи `transfer_joined`/`transfer_created` и в
  `leave_transfer` после записи `transfer_left`, и в `mark_transfer_departed` —
  `enqueue_notification(..., kind=TRANSFERS_CHANGED)`. Дедупликация индексом гарантирует одну
  строку на транзакцию.
- `services/trips.py::update_trip`: в ветке, где уже вызывается `enqueue_reconcile`, добавить
  `enqueue_notification(..., kind=TRIP_CHANGED, trip_id=trip.id)`.

**Шаги:**
- [x] Шаг 1: тесты на модель и миграцию: миграция 0005 накатывается/откатывается (идёт в общем
  прогоне `tests/models/test_migrations.py`); дедупликация: два `enqueue_notification` одной
  транзакции → 1 строка; `trip_changed` с разными `trip_id` (и NULL) → 2–3 строки.
- [x] Шаг 2: тесты `process_next_notification` с фейковым ботом (`AsyncMock` c `send_message`):
  рассылка всем членам + админу (админ не-участник получает ссылку `admin_`), текст содержит
  название группы и `event_<id>` в кнопке; «Уехавший»/заблокировавший (`TelegramForbiddenError`)
  не ломает рассылку остальным; `trip_changed` при удалённом рейсе — строка удалена, сообщений нет;
  повторный вызов без очереди → False; ошибка отправки (DB-level) → attempts=1, run_after сдвинут.
- [x] Шаг 3: реализация (модель, миграция, сервис, sender, worker, метрики, хуки).
- [x] Шаг 4: тесты зелёные, ruff/mypy чистые, полный `pytest -q -W error`.
- [x] ~~Шаг 5: commit~~ — пропущен по указанию пользователя.

### Task T2: Поставщик рейсов и `GET /flights/search` (M-01a)

**Files:**
- Create: `backend/app/flights/__init__.py`, `backend/app/flights/aeroapi.py`,
  `backend/app/services/flights.py`, `backend/app/api/v1/flights.py`,
  `backend/tests/flights/__init__.py`, `backend/tests/flights/test_aeroapi_parse.py`,
  `backend/tests/api/test_flights_search.py`
- Modify: `backend/app/config.py`, `backend/app/api/v1/__init__.py`, `backend/app/services/trips.py`
  (переиспользование загрузки), `backend/tests/factories.py`

**Interfaces:**
- `app/flights/__init__.py`:
  - `@dataclass(frozen=True, slots=True) FlightInfo`: `provider_ref: str`, `departure_code: str`,
    `arrival_code: str`, `scheduled_departure: datetime`, `scheduled_arrival: datetime`,
    `estimated_arrival: datetime | None`, `status: TripStatus` — все datetime aware UTC.
  - `class ProviderUnavailableError(Exception)` — любая недоступность: нет токена, сеть, 4xx/5xx.
  - `class FlightProvider(Protocol)`: `async def search(self, number: str, on_date: date)
    -> list[FlightInfo]`; `async def fetch(self, provider_ref: str) -> FlightInfo | None`.
- `app/flights/aeroapi.py`: `parse_flight(payload: dict) -> FlightInfo | None` (чистая) и
  `class AeroApiProvider` (конструктор `base_url: str, token: str`; HTTP через `aiohttp.ClientSession`,
  комментарий, что aiohttp — зависимость aiogram, pyproject не расширяли). Endpoint поиска
  `GET {base}/flights/{ident}?start=...&end=...` с окном `[on_date − 1 день; on_date + 2 дня)`
  в UTC (ISO 8601, `%2B00:00`), ответ `{"flights": [...]}`; `fetch` — `GET {base}/flights/{ref}`,
  берёт первый элемент. Маппинг статуса (чистая функция `map_status(payload) -> TripStatus`):
  `cancelled=true` → CANCELLED; есть `actual_in` → LANDED; есть `actual_off` или статус en-route
  ("En Route", "Airborne", "In Air") → DEPARTED; `arrival_delay` > 0 или статус "Delayed" →
  DELAYED; иначе SCHEDULED. `estimated_arrival = actual_in ?? estimated_in`. Поля отсутствуют или
  коды аэропортов пусты → `None` (рейс пропускается). Любой `TimeoutError`/`ClientError`/HTTP ≥ 400
  → `ProviderUnavailableError`. Таймаут 10 с.
- `app/config.py`: `flight_provider_token: SecretStr = SecretStr("")`,
  `flight_provider_base_url: str = "https://aeroapi.flightaware.com/aeroapi"` (валидатор: пустой
  токен → пустая строка; base_url без схемы → ошибка валидации).
- `app/services/flights.py`:
  - `get_provider() -> FlightProvider | None` — None, если токен не задан (тесты подменяют
    monkeypatch'ем `services.flights.get_provider`).
  - `async def search_flights(session, event, user, *, number: str, on_date: date) -> list[Trip]`
    — сценарий `GET /flights/search`: провайдер недоступен → `AppError(FLIGHT_PROVIDER_UNAVAILABLE,
    "Сервис поиска рейсов недоступен, попробуйте позже", 503)`; найденные рейсы сохраняются в
    группу: аэропорты ищутся в `locations` по IATA (kind=airport), неизвестный код → рейс
    пропускается; совпадение по `uq_trips_event_mode_number_departure` (number нормализован,
    `scheduled_departure` совпал) → существующий рейс обновляется данными поставщика
    (время, статус, `estimated_arrival`, `source=provider`, `provider_ref`), иначе создаётся новый
    с `source=provider`; если у обновлённого рейса сдвинулось `effective_arrival` — в той же
    транзакции `enqueue_reconcile` (изменение аэропорта прилёта поставщиком не бывает, но
    проверка та же, что в `update_trip`). Изменения без отличий не пишут ничего, кроме ответа.
    Ответ — все затронутые рейсы через `Trip.build` (локации загружены). Commit за сценарием.
- Роутер `app/api/v1/flights.py`: `GET /flights/search`, параметры `event_id`, `number`, `date`
  (формат date), доступ `get_event_for_member` (посторонний → 404). 422 для невалидного номера —
  по схеме `TripInput.number` (тот же паттерн, отдельная мини-модель `FlightSearchQuery` в
  `schemas/trips.py` не нужна — валидация Query-параметров паттерном прямо в роутере).
- Фабрика тестов: `make_trip` уже есть; добавить в `tests/factories.py` хелпер
  `async def make_provider_trip(session, **kw)` = `make_trip` c `source=TripSource.PROVIDER`,
  `provider_ref=...`.

**Шаги:**
- [x] Шаг 1: тесты парсера `tests/flights/test_aeroapi_parse.py` на canned-JSON: полный полёт
  (расписание → SCHEDULED, estimated_in подхватывается), задержанный (arrival_delay>0 → DELAYED),
  в пути (actual_off → DEPARTED, estimated_in), приземлился (actual_in → LANDED),
  отменён (cancelled → CANCELLED), без кодов аэропортов → None; окно дат: полёт с вылетом за
  сутки до запрошенной даты отбрасывается в `search` (проверка окна — на уровне метода с
  подменённой сессией aiohttp или через выделенную чистую функцию фильтра окна).
- [x] Шаг 2: API-тесты `tests/api/test_flights_search.py`: без токена → 503 с кодом
  FLIGHT_PROVIDER_UNAVAILABLE; с подменённым `get_provider` → 200, список Trip по контракту,
  рейсы появились в `GET /events/{id}/trips`; повторный поиск того же рейса — не создаёт дубль,
  а обновляет (стало `source=provider`); ручной рейс с тем же (number, departure) обновился и
  получил `source=provider`; unknown airport пропущен; посторонний → 404; невалидный number → 422;
  сдвиг `effective_arrival` ставит задание `reconcile_trip`.
- [x] Шаг 3: реализация.
- [x] Шаг 4: проверки (см. Global Constraints).
- [x] ~~Шаг 5: commit~~ — пропущен.

### Task T3: Опрос рейсов воркером (M-01b)

**Files:**
- Modify: `backend/app/services/flights.py`, `backend/app/worker/__init__.py`,
  `backend/app/observability/metrics.py`, `backend/tests/factories.py`
- Create: `backend/tests/services/test_flight_polling.py`

**Interfaces:**
- Чистая функция `poll_after(status: TripStatus, scheduled_departure: datetime,
  effective_arrival: datetime, updated_at: datetime, now: datetime) -> bool`:
  `landed`/`cancelled` → False; `now > effective_arrival + 2 ч` → False; статус `departed` →
  только когда `now >= effective_arrival − 30 мин` (и `now >= updated_at + 15 мин`); до вылета:
  интервал по `scheduled_departure − now`: ≥ 24 ч → 1 ч, ≥ 6 ч → 30 мин, < 6 ч → 15 мин;
  итог: `now >= updated_at + интервал`.
- `async def poll_due_trips(session_factory, provider, *, now: datetime | None = None) -> int` —
  один SELECT живых provider-рейсов (`source='provider'`, event не удалён), фильтр `poll_after` в
  Python, затем по каждому: отдельная транзакция → `lock_event(event_id)` → перечитать рейс →
  `provider.fetch(provider_ref)` → нет данных или изменений нет → `updated_at = now()` (двигает
  время последнего опроса), commit; изменилось `status`/`estimated_arrival` → запись значений +
  `record(..., action=TRIP_UPDATED, actor=SYSTEM, reason=AuditReason.PROVIDER_UPDATE,
  details={changed_fields, effective_arrival_before/after})` + `enqueue_reconcile` при сдвиге
  `effective_arrival` + `enqueue_notification(TRIP_CHANGED, trip_id)`, commit.
  `ProviderUnavailableError` на рейсе — внутрипроцессный бэкофф (dict `trip_id → monotonic`,
  +5 мин, удвоение до 1 ч) и счётчик ошибок; рейс в этот проход пропускается.
- `AuditReason.PROVIDER_UPDATE = "provider_update"` (добавить в `models/enums.py`; значение уже
  внесено в контракт в T0).
- Воркер: скан рейсов раз в `FLIGHTS_SCAN_INTERVAL_SECONDS = 30.0` (timestamp в памяти процесса);
  параметр `provider` в `run(...)` — по умолчанию `get_provider()`; None → цикл не запускается.
- Метрика `ft_flight_polls_total{outcome}` — outcome ∈ `ok`, `no_change`, `error`, `unavailable`.

**Шаги:**
- [x] Шаг 1: тесты `poll_after`: таблица кейсов (границы 24 ч/6 ч, departed до и после
  `arrival − 30 мин`, landed → False, «+2 ч после прибытия» → False, no-change-опрос сдвигает
  `updated_at`).
- [x] Шаг 2: тесты `poll_due_trips` с фейковым провайдером: изменение `estimated_arrival` →
  рейс обновлён, история `trip_updated` с reason `provider_update`, задание пересчёта и
  уведомление `trip_changed` поставлены; без изменений → ни записи, ни задания, ни уведомления,
  но `updated_at` свежее; повторный вызов сразу → 0 опрошенных; отмена рейса поставщиком →
  статус cancelled, уведомление есть, пересчёт ставится; недоступность → бэкофф, метрика error;
  состав трансфера не меняется синхронно (только задание) — воркер `process_next` доезжает и
  исключает несовместимого (интеграционный кейс из двух вызовов).
- [x] Шаг 3: реализация.
- [x] Шаг 4: проверки.
- [x] ~~Шаг 5: commit~~ — пропущен.

### Task T4: Правка назначенной заявки и исправление «Уехал» (M-02)

**Files:**
- Modify: `backend/app/services/applications.py`
- Create: `backend/tests/api/test_application_edits.py`

**Interfaces (поведение):**
- `upsert_my_application` при статусе `assigned` (и `departed_at is None`) больше не бросает
  `APPLICATION_LOCKED`:
  - новый кандидат строится из входных данных и нового рейса (`_check_trip` уже загружает факт
    существования; загрузить сам `Trip`);
  - соучастники — неуехавшие члены текущего трансфера, кроме самой заявки;
  - если `seek_companions is False` → `leave_transfer(SOLO, actor, reason=GO_SOLO)` + применить
    поля + `application_updated` + `fill_event(LEAVE)` (как go_solo);
  - иначе если соучастники пусты или `is_compatible(соучастники + новый кандидат)` → применить
    поля, статус остаётся `assigned`, `application_updated`, уведомление `transfers_changed`
    (попутчики видят новый рейс/время);
  - иначе → `leave_transfer(SEARCHING, actor, reason=INCOMPATIBLE_AFTER_CHANGE)` + применить поля
    + `application_updated` + `fill_event(LEAVE)` (заявка снова ищет; посадку делает fill);
  - `APPLICATION_LOCKED` остаётся только для `cancelled` в marks и после отъезда (путём
    `ALREADY_DEPARTED`).
- `set_my_marks`: `departed=false` при наличии `departed_at` — исправление ошибочной отметки:
  - `departed_at = None`; audit `marks_changed` с `departed: false`;
  - если `transfer_id` есть и трансфер active: соучастники (неуехавшие, кроме себя); совместим
    (`is_compatible`) → остаётся `assigned` (статус не менялся);
  - если совместим нет или трансфер `departed` → `leave_transfer(SEARCHING, actor,
    reason=INCOMPATIBLE_AFTER_CHANGE)` + `fill_event(LEAVE)`;
  - если `transfer_id is None` и статус `solo` → остаётся solo (сам выбрал «самостоятельно»);
  - `at_meeting_point` не трогается; повтор `departed=true` по-прежнему идемпотентен; прочие
    изменения после отъезда → `ALREADY_DEPARTED` как раньше.
- Открытый вопрос «неявка» не решаем кодом: правила не меняются.

**Шаги:**
- [x] Шаг 1: тесты `tests/api/test_application_edits.py`: совместимая правка (смена рейса в тот
  же аэропорт с совместимым временем) → 200, осталась `assigned`, соучастники видят новый
  `trip_number` в `GET my-trip`; несовместимая правка (рейс на 3 часа позже) → заявка `searching`,
  остальные двое остались вместе, задание пересчёта НЕ ставится (изменение синхронное), история
  содержит `application_updated` + `transfer_left(incompatible_after_change)`; `seek_companions=
  false` на назначенной → `solo` и выход; правка после «Уехал» → `ALREADY_DEPARTED`;
  `departed=false` возвращает в тот же трансфер (active, совместим) → `assigned`,
  `departed_at=null`; `departed=false` когда трансфер распался пока участник «уехал» →
  `searching`; `departed=false` у solo → остаётся `solo`; инварианты
  `assert_invariants` из e2e-хелперов (скопировать локально или вынести в `tests/helpers`) на
  каждом шаге.
- [x] Шаг 2: реализация.
- [x] Шаг 3: проверки; прогон `tests/api/test_applications.py` и `test_trip_jobs.py` — старое
  поведение (409 на assigned) теперь не тестируется, обновить существующие тесты, где они
  полагались на `APPLICATION_LOCKED` при assigned (это разрешённая правка в рамках задачи).
- [x] ~~Шаг 4: commit~~ — пропущен.

### Task T5: Ручные составы и отметки отъезда админом (M-03a)

**Files:**
- Modify: `backend/app/services/admin.py`, `backend/app/api/v1/admin.py`
- Create: `backend/tests/api/test_admin_transfers.py`

**Interfaces:**
- Схемы уже в контракте: `TransferMembersInput` (`schemas/transfer.py`, добавить, `extra="forbid"`,
  `application_ids: list[uuid.UUID]`).
- `create_transfer_manual(session, event, data, actor) -> Transfer` (POST `/admin/transfers`):
  под `lock_event`; < 2 заявок или дубликаты → 422 VALIDATION_ERROR
  (`fields.application_ids="Нужно минимум две заявки"`); заявка не из группы / уехавшая /
  отменённая / уже в другом трансфере → 409 INCOMPATIBLE_TRANSFER с понятным текстом; превышение
  3 пассажиров или 2 багажа → 409 CAPACITY_EXCEEDED; несовместимость по ожиданию/аэропорту
  (`is_compatible`) → 409 INCOMPATIBLE_TRANSFER; новый `Transfer(origin=ADMIN)`, все →
  `assigned`; audit `transfer_created` (actor=admin, reason=admin_edit, `application_ids`);
  уведомление `transfers_changed`; commit; ответ — свежий `load_transfer`.
- `set_transfer_members(session, event, transfer_id, data, actor) -> Transfer`
  (PUT `/admin/transfers/{tid}/members`): под `lock_event`; трансфер не найден в группе → 404;
  `status=departed` → 409 APPLICATION_LOCKED «Трансфер уже уехал»; пустой список → расформирование:
  неуехавшие → `searching` (audit `transfer_left`, actor=admin, reason=admin_edit), уехавшие →
  `solo`, трансфер удаляется, audit `transfer_dissolved`, уведомление; непустой список:
  добавляемые — те же правила допуска, что выше (409/422), состав `origin=admin` допускает и
  `solo`, и `searching` заявки; уехавшие члены трансфера остаются в составе автоматически (их в
  списке указывать не нужно, а если указаны — 409); финальный неуехавший состав < 2 → 422;
  проверки вместимости/совместимости по неуехавшему составу; удалённые из состава → `searching`
  (audit `transfer_left` admin_edit), добавленные → `assigned` (audit `transfer_joined`
  admin_edit); уведомление `transfers_changed` при фактическом изменении; commit.
- `admin_mark_application_departed(session, event, application_id, actor) -> Application`
  (POST `/admin/applications/{aid}/departed`): под `lock_event`; не найдена в группе → 404;
  уже уехала → идемпотентно 200; `cancelled` → 409 APPLICATION_LOCKED «Участие отменено»;
  `departed_at = now()`, audit `marks_changed` (actor=admin, `departed: true`); если в трансфере
  все уехали → `mark_transfer_departed(..., actor=admin)`; commit; ответ — заявка с загруженным
  рейсом (`WITH_TRIP`).
- `admin_mark_transfer_departed(session, event, transfer_id, actor) -> Transfer`
  (POST `/admin/transfers/{tid}/departed`): под `lock_event`; 404 если не в группе; уже
  `departed` → идемпотентно 200; каждой неуехавшей заявке `departed_at=now()` + audit
  `marks_changed`; `mark_transfer_departed(..., actor=admin)` (он пишет `transfer_departed`);
  commit; ответ — свежий трансфер.
- Роутер: четыре новых эндпоинта с доступом `get_event_for_admin`; ответы через
  `Transfer.build(t, viewer_id=None)` / `Application.build(...)`, каждый тест — через
  `assert_contract`.

**Шаги:**
- [x] Шаг 1: тесты: создание пары из двух searching → 201, состав и origin; из одной заявки →
  422; три пассажира ок, четыре → CAPACITY_EXCEEDED; багаж 3 → CAPACITY_EXCEEDED; разный
  аэропорт или несовместимое ожидание → INCOMPATIBLE_TRANSFER; чужая заявка другого трансфера →
  INCOMPATIBLE_TRANSFER; PUT members: добавить третьего, убрать одного (вернулся в searching),
  пустой список → расформирование (неуехавшие searching, история transfer_dissolved); уехавший
  трансфер → APPLICATION_LOCKED; departed-член остаётся в составе после PUT; отметки отъезда:
  админ отметил заявку — `departed_at` виден всем, все уехали → статус трансфера `departed` в
  `GET /admin/transfers`; отметка всего трансфера → всем `departed_at`, идемпотентный повтор → 200;
  отмена заявления админом на `cancelled` → APPLICATION_LOCKED; посторонний → 404, участник → 403;
  инварианты `assert_invariants` и восстановление составов по истории
  (`assert_history_matches_transfers`) после каждого мутационного шага.
- [x] Шаг 2: реализация.
- [x] Шаг 3: проверки.
- [x] ~~Шаг 4: commit~~ — пропущен.

### Task T6: Табло администратора (M-03b)

**Files:**
- Modify: `backend/app/services/admin.py`, `backend/app/api/v1/admin.py`, `backend/app/schemas/admin.py`
- Create: `backend/tests/api/test_admin_board.py`

**Interfaces:**
- Схемы (`schemas/admin.py`): `BoardTrip(trip: TripSchema, people: int, application_ids:
  list[uuid.UUID])`, `Board(counters: Counters, trips: list[BoardTrip])` — строго по контракту
  (`#/components/schemas/Board`).
- `get_board(session, event_id, *, statuses: Sequence[TripStatus] | None) -> Board`: counters из
  `get_counters`; по каждому рейсу группы: `people` = сумма пассажиров заявок рейса со статусом
  != `cancelled` (включая searching/solo/assigned — «ожидаемые люди», спутник = 2),
  `application_ids` — их id; сортировка по `effective_arrival`, `number`, `id`; фильтр
  `trip_status` (мультивыбор, как `status` в participants); локации рейсов загружены для
  `Trip.build`.
- Роутер: `GET /events/{event_id}/admin/board` c `get_event_for_admin`.

**Шаги:**
- [x] Шаг 1: тесты: рейсы с заявками в разных статусах — people с учётом спутников, cancelled не
  в счёте; рейс без заявок → people 0, пустой список id; фильтр `trip_status=delayed` оставляет
  только delayed; порядок по прибытию; доступ: админ 200, участник 403, посторонний 404; контракт
  на каждый ответ.
- [x] Шаг 2: реализация.
- [x] Шаг 3: проверки.
- [x] ~~Шаг 4: commit~~ — пропущен.

### Task T7: Ссылка Яндекс Go (M-05)

**Files:**
- Modify: `backend/app/config.py`, `backend/app/schemas/my_trip.py`
- Create: `backend/app/services/taxi.py`, `backend/tests/services/test_taxi_url.py`
- Modify: `backend/tests/api/test_my_trip.py` (или отдельный файл, если правки чужих тестов
  нежелательны — тогда `tests/api/test_taxi_link.py`)

**Interfaces:**
- `config.py`: `yandex_go_tracking_id: str | None = None` — валидатор: strip, пустое → None.
- `services/taxi.py`: `def yandex_go_url(pickup: dict[str, Any], destination: dict[str, Any]) ->
  str | None` — обе точки с числовыми `lat`/`lon` и настроенный tracking id, иначе None; URL:
  `https://3.redirect.appmetrica.yandex.com/route?start-lat={lat}&start-lon={lon}&end-lat={lat}&
  end-lon={lon}&appmetrica_tracking_id={id}` (числа через `str(float)`).
- `MyTrip.build`: `yandex_go_url=yandex_go_url(event.pickup_dict, event.destination_dict)` —
  attention: `event_out.pickup_point` уже с подстановкой места сбора; брать сырые dict'и модели
  `Event` (pickup_point может быть None → использовать meeting_point), как это делает
  `Event.build`.
- Контракт менять не нужно (null допустим); описание поля уже дополнено в T0.

**Шаги:**
- [x] Шаг 1: юнит-тесты: есть всё → URL с точными координатами и tracking id; нет координат →
  None; нет tracking id → None; точка без `lat` (только адрес) → None.
- [x] Шаг 2: API-тест: группа с координатами + `YANDEX_GO_TRACKING_ID` в окружении
  (monkeypatch до фикстуры `app`) → `GET /my-trip` содержит непустой `yandex_go_url`; без id →
  `null`; контракт.
- [x] Шаг 3: реализация.
- [x] Шаг 4: проверки.
- [x] ~~Шаг 5: commit~~ — пропущен.

### Task T8: Удаление данных через неделю (M-06)

**Files:**
- Create: `backend/app/services/retention.py`, `backend/tests/services/test_retention.py`
- Modify: `backend/app/worker/__init__.py`, `backend/app/observability/metrics.py`

**Interfaces:**
- `services/retention.py`: `RETENTION_AFTER = timedelta(days=7)`;
  `async def delete_expired_events(session, *, now: datetime | None = None) -> int` — один
  DELETE по критерию из раздела «Допущения» (есть отъезды → по max(departed_at); нет отъездов →
  по `ends_on < current_date - 7`), RETURNING для счётчика; commit за вызывающим (воркер).
- Воркер: цикл обслуживания раз в `RETENTION_SCAN_INTERVAL_SECONDS = 3600.0` (первый скан — на
  первом проходе; timestamp в памяти): `delete_expired_events` в своей транзакции, лог
  «Удалено групп по правилу хранения: N», метрика `ft_events_deleted_total`.
- Каскады уже настроены: memberships, applications, transfers, trips, audit_log, background_jobs,
  notifications уходит вместе с группой; `users` не трогается.

**Шаги:**
- [x] Шаг 1: тесты: отъезд 8 дней назад → группа удалена (404 на `GET /events/{id}` от админа,
  `INVITE_NOT_FOUND` на код, история ушла), вторая группа того же админа и профиль живы;
  отъезд вчера → группа на месте; нет отъездов, `ends_on` 8 дней назад → удалена; нет отъездов,
  событие продолжается → на месте; отмена всех участников (нет departed_at) → правило ends_on;
  счётчик метрик увеличился.
- [x] Шаг 2: реализация.
- [x] Шаг 3: проверки.
- [x] ~~Шаг 4: commit~~ — пропущен.

### Task T9: Уведомление о смене точек + окружение деплоя и документация

**Files:**
- Modify: `backend/app/services/events.py`, `backend/tests/api/test_events.py` (или новый
  `tests/api/test_event_notifications.py`)
- Modify: `docker-compose.yml`, `deploy/docker-compose.prod.yml`, `backend/.env.example`,
  `backend/README.md`

**Interfaces:**
- `update_event`: если среди переданных полей есть `meeting_point`/`pickup_point`/`destination`/
  `meeting_instruction` и значение реально изменилось (сравнение dict/строки) →
  `enqueue_notification(EVENT_POINTS_CHANGED)` перед commit. Изменение `title`/дат/`join_open`/
  `chat_url` уведомления не даёт.
- Compose (root) `x-backend-env`: `FLIGHT_PROVIDER_TOKEN: ${FLIGHT_PROVIDER_TOKEN:-}`,
  `YANDEX_GO_TRACKING_ID: ${YANDEX_GO_TRACKING_ID:-}`. Prod-compose: те же переменные в `api` и
  `worker` (api — поиск и ссылка такси, worker — опрос и уведомления; бот-токен у worker уже есть).
- `.env.example`: два новых параметра с комментариями (токен AeroAPI: без него поиск отдаёт 503;
  tracking id Яндекс Go: без него ссылка не строится).
- `backend/README.md`: короткий раздел «MVP-настройки» с теми же двумя переменными и note, что
  aiohttp приходит с aiogram.

**Шаги:**
- [x] Шаг 1: тесты: PATCH точек → pending-уведомление; PATCH только title → нет; два PATCH
  подряд → одна строка; контракт на ответы.
- [x] Шаг 2: реализация правок.
- [x] Шаг 3: проверки.
- [x] ~~Шаг 4: commit~~ — пропущен.

### Task T10: Сквозной сценарий MVP + финальная сверка

**Files:**
- Create: `backend/tests/e2e/test_mvp.py`

**Interfaces:** стиль `tests/e2e/test_pre_mvp.py` (хелперы `call`, `share_phone`, `join`, `apply`,
`assert_invariants` — переиспользовать через импорт из `test_pre_mvp`, они там модульного уровня).

**Шаги:**
- [x] Шаг 1: сценарий одной группой: админ создаёт группу с координатами; поиск рейса через
  подменённого провайдера (monkeypatch `services.flights.get_provider` внутри теста, провайдер
  возвращает 2 рейса) → оба в `GET /events/{id}/trips`; трое участников подают заявки → пара +
  третий в неё же; админ собирает ручной трансфер из solo-участника и нового searching
  (или проверяет отказ по вместимости); PATCH точек админом → уведомление; участник правит
  назначенную заявку на несовместимый рейс → выходит, двое остаются; админ отмечает отъезд
  трансфера; табло показывает counters и людей по рейсам; `my-trip` отдаёт `yandex_go_url`;
  «Уехал» → исправление `departed=false` → вернулся в состав; опрос рейса фейковым провайдером
  (прямой вызов `poll_due_trips`) задерживает рейс → воркер `process_next` пересчитывает состав;
  `process_next_notification` с фейковым ботом доставляет накопленные уведомления участникам и
  админу; `delete_expired_events` после сдвига `departed_at` в прошлое удаляет группу, старый
  код приглашения → `INVITE_NOT_FOUND`.
- [x] Шаг 2: полный прогон: `pytest -q -W error`, `ruff check .`, `ruff format --check .`,
  `mypy` — все зелёные.
- [x] Шаг 3 (оркестратор): обновить `docs/backend-plan.md` (статус MVP, допущения) и сообщить
  пользователю сводку; коммиты НЕ создавать.
