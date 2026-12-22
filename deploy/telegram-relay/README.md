# Telegram relay для Vercel

Root Directory проекта Vercel: `deploy/telegram-relay`, Framework Preset: Other.
Общий Node.js handler поддерживает `POST /webhook`, `/botrelay/{method}` и
`/file/botrelay/{path}`. Секреты берутся только из environment; внешних зависимостей нет.

Переменные, порядок перехода с polling и допустимые потери RAM-очереди описаны в
[`docs/telegram-relay.md`](../../docs/telegram-relay.md#webhook-через-vercel).

Проверки: `npm test`.
