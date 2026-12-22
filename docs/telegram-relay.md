# Telegram через relay

## Webhook через Vercel

Vercel-релей лежит в [`deploy/telegram-relay`](../deploy/telegram-relay).
Исходной точкой послужила сохранённая JS-версия Cloudflare Worker. Вариант для Vercel
сохраняет `/botrelay/{method}` и `/file/botrelay/{path}`, добавляя `POST /webhook`.

Входящие события: `Telegram → Vercel /webhook → сайт /api/telegram/webhook → bot:8080`.
Исходящие сообщения: `bot → Vercel /botrelay/sendMessage → Telegram`.
Публичный HTTPS остаётся у существующего Caddy; nginx проксирует webhook ровно в один
контейнер бота, а не в две реплики API.

### Хранение только в памяти

Бот подтверждает событие после помещения в RAM-очередь на 1000 элементов. Обрабатывает
события последовательно, чтобы `/start` и следующий контакт не меняли FSM одновременно.
ID принятых событий защищают от повторов во время обработки; последние 10 000 успешно
обработанных ID остаются в памяти. Схема БД не меняется, Redis не требуется.

При заполненной очереди или остановке бот возвращает 503, а Vercel не подтверждает доставку
Telegram. Нормальная остановка даёт очереди до 45 секунд на завершение. При аварии,
перезапуске или превышении этого времени подтверждённые необработанные события теряются;
после перезапуска также возможны повторы и потеря FSM с кодом приглашения.
Ошибка либо превышение 60 секунд обработки одного события логируется без содержимого события;
такое событие теряется и не блокирует обработку следующих.

### Настройка

В Vercel использовать `deploy/telegram-relay` как **Root Directory**, Framework Preset —
**Other**, без собственного Build Command. Код использует Node.js 24 и не имеет внешних
зависимостей. Настройки production deployment:

| Переменная Vercel | Значение |
| --- | --- |
| `BOT_TOKEN` | Текущий токен бота |
| `RELAY_SHARED_SECRET` | Существующий секрет исходящего relay |
| `TELEGRAM_WEBHOOK_SECRET` | Новый отдельный секрет `[A-Za-z0-9_-]`, 1–256 символов |
| `WEBHOOK_UPSTREAM_URL` | `https://fellowtravelers.ddns.net/api/telegram/webhook` |

Сгенерировать новый секрет можно локально: `openssl rand -hex 32`. Не помещать его в URL,
код, логи или argv команд. `TELEGRAM_WEBHOOK_SECRET` проверяется Vercel и контейнером бота;
секрет исходящего relay не передаётся Telegram. Webhook должен быть доступен Telegram
без Vercel Deployment Protection; подлинность запроса проверяет секретный заголовок.

GitHub Actions:

- Secret `TELEGRAM_WEBHOOK_SECRET` — то же значение, что в Vercel.
- Variable `BOT_UPDATE_MODE=webhook`.
- Variable `TELEGRAM_WEBHOOK_URL=https://<production-домен-релея>/webhook`.
- Существующие Secrets `TELEGRAM_RELAY_URL` и `TELEGRAM_RELAY_SECRET` сохраняются;
  первый — production origin Vercel без пути, второй соответствует `RELAY_SHARED_SECRET`.

Секрет попадает в `/run/secrets/telegram_webhook_secret` только контейнера бота.
По умолчанию `BOT_UPDATE_MODE=polling`: обычный деплой не переключает доставку сам.

### Переход и проверка

1. Развернуть код Vercel с прежними `BOT_TOKEN` и `RELAY_SHARED_SECRET`, новым секретом
   и адресом YC. До переключения он поддерживает прежний long polling на 30 секунд.
   Если проект Vercel приостановлен по квоте, сначала восстановить его доступность.
2. Задать настройки GitHub выше и развернуть приложение. Бот прекратит polling и начнёт
   слушать HTTP. CI проверяет healthcheck и отказ в доступе к webhook без секрета.
3. После успешного деплоя на ВМ один раз зарегистрировать webhook:

   ```bash
   BOT_CONTAINER=$(sudo docker ps -q --filter label=com.docker.swarm.service.name=fellow_bot)
   sudo docker exec "$BOT_CONTAINER" python -m app.bot.webhook_config set
   sudo docker exec "$BOT_CONTAINER" python -m app.bot.webhook_config info
   ```

   Команда использует токен и секрет из настроек контейнера, не печатает их и не сбрасывает
   ожидающие обновления. `info` выводит только наличие webhook и число ожидающих событий.
   Регистрация задаёт один канал доставки и тип `message`, который обрабатывает текущий бот.
4. Проверить `/start`, приглашение `join_…`, передачу контакта, кнопку мини-приложения
   и исходящие уведомления. В Vercel запросы `/webhook` должны быстро завершаться,
   а вызовы `getUpdates` — прекратиться.

Для отката сначала выполнить `python -m app.bot.webhook_config delete` внутри
работающего webhook-контейнера, затем поменять `BOT_UPDATE_MODE` на `polling` и развернуть
приложение. Webhook не удаляется автоматически при остановке контейнера: иначе очередной
rolling update прервал бы доставку. Откат Docker-образа сам по себе не удаляет webhook Telegram.

Проверки: `npm test --prefix deploy/telegram-relay` и тесты `backend/tests/bot/test_webhook*.py`.

## Прежний вариант: Cloudflare Worker

Worker пересылает запросы Bot API из YC в `api.telegram.org`. Адрес проекта:
`https://fellow-telegram-relay.maxsk-09.workers.dev`.

## Секреты

В Cloudflare → Worker → Settings → Variables and Secrets добавить два значения типа Secret:

- `BOT_TOKEN` — текущий токен продового Telegram-бота, такой же, как в YC.
- `RELAY_SHARED_SECRET` — отдельный случайный секрет; сгенерировать локально:
  `openssl rand -hex 32`.

В GitHub → Settings → Secrets and variables → Actions добавить:

- `TELEGRAM_RELAY_URL` — адрес Worker без пути, например адрес выше.
- `TELEGRAM_RELAY_SECRET` — то же значение, что `RELAY_SHARED_SECRET` в Cloudflare.

Оба параметра relay необязательны, но задаются вместе. Если они отсутствуют, бот обращается
к Telegram напрямую. Настройки передаются только контейнеру `bot`. `BOT_TOKEN` приложения
остаётся настоящим: API использует его для проверки Telegram initData.

Сессия отправляет заголовок `X-Transfer-Bot-Relay-Secret`. В URL используются заглушки
`/botrelay/{method}` и `/file/botrelay/{path}`: Worker подставляет токен из своего секрета.
Long polling ждёт 30 секунд; таймаут сессии — 65 секунд. Если Worker ограничивает ожидание
upstream, его таймаут должен быть больше времени long polling, например 75 секунд.

## Проверка и деплой

После добавления секретов проверить `getMe` с ВМ в YC. Без заголовка Worker должен возвращать 401.
Для проверки с заголовком сохранить секрет в переменной окружения `RELAY_SHARED_SECRET`:

```bash
curl --connect-timeout 10 --max-time 20 \
  -H "X-Transfer-Bot-Relay-Secret: ${RELAY_SHARED_SECRET}" \
  https://fellow-telegram-relay.maxsk-09.workers.dev/botrelay/getMe
```

Ожидается `ok: true` с данными нужного бота. Тестовый вызов `getUpdates` параллельно работающему
боту не запускать: он конкурирует с основным polling.

После попадания изменений в `main` запустить Deploy и проверить ответы бота в Telegram.
В конце деплоя workflow необязательно проверит `getMe` через Worker: он должен вернуть данные
бота, соответствующего `BOT_TOKEN` проекта. Ошибка проверки не отменяет деплой, а выводится
предупреждением и в сводке Deploy — по ней видно, будет ли бот работать через relay.
Проверка передаёт `User-Agent: fellow-travelers-relay-check/1.0`: стандартный
`Python-urllib` блокируется Cloudflare на `workers.dev` с HTTP 403 и кодом 1010.
Простое добавление GitHub Secrets без нового деплоя конфигурацию работающей ВМ не меняет.
Для отключения relay удалить оба GitHub Secrets и повторить деплой.

Значения секретов и URL с настоящим токеном не сохранять в коде, документации или логах.
