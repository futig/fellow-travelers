"""Явное переключение доставки: python -m app.bot.webhook_config set|info|delete."""

import argparse
import asyncio
import json
import logging
import sys

from app.bot.sender import build_bot
from app.config import get_settings
from app.observability.logging import configure_logging


async def configure(action: str) -> None:
    settings = get_settings()
    async with build_bot() as bot:
        if action == "set":
            if not settings.telegram_webhook_url or not settings.telegram_webhook_secret:
                raise ValueError("TELEGRAM_WEBHOOK_URL и TELEGRAM_WEBHOOK_SECRET обязательны")
            await bot.set_webhook(
                url=str(settings.telegram_webhook_url),
                secret_token=settings.telegram_webhook_secret.get_secret_value(),
                allowed_updates=["message"],
                max_connections=1,
                drop_pending_updates=False,
            )
        elif action == "delete":
            await bot.delete_webhook(drop_pending_updates=False)
        else:
            info = await bot.get_webhook_info()
            # URL и last_error_message могут содержать чувствительные данные.
            print(json.dumps({"enabled": bool(info.url), "pending": info.pending_update_count}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("set", "info", "delete"))
    args = parser.parse_args()
    configure_logging(get_settings().log_level)
    try:
        asyncio.run(configure(args.action))
    except Exception:
        logging.exception("Не удалось изменить или проверить webhook Telegram")
        sys.exit(1)
