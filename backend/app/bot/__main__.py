import asyncio
import logging

import uvicorn
from aiogram import Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import MenuButtonDefault

from app.bot.handlers import router
from app.bot.sender import build_bot
from app.bot.webhook import create_webhook_app
from app.config import get_settings
from app.db import dispose_engine
from app.observability.logging import configure_logging


async def main() -> None:
    settings = get_settings()
    bot = build_bot()
    # MemoryStorage: запомненный join_-код теряется при перезапуске бота (допустимо для pre-MVP)
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(router)
    try:
        # Глобально сбрасываем кнопку меню из @BotFather: она появится только после контакта
        async with asyncio.timeout(10):
            await bot.set_chat_menu_button(menu_button=MenuButtonDefault())
    except (TelegramAPIError, TimeoutError):
        logging.warning("Не удалось сбросить кнопку меню бота", exc_info=True)
    try:
        if settings.bot_update_mode == "webhook":
            app = create_webhook_app(
                bot, dispatcher, settings.telegram_webhook_secret.get_secret_value()
            )
            server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    host="0.0.0.0",
                    port=8080,
                    access_log=False,
                    log_config=None,
                    timeout_graceful_shutdown=5,
                )
            )
            await server.serve()
        else:
            # Webhook удаляется отдельно при явном откате; не меняем доставку на старте.
            await dispatcher.start_polling(bot, polling_timeout=30, close_bot_session=False)
    finally:
        await bot.session.close()
        await dispose_engine()


if __name__ == "__main__":
    configure_logging(get_settings().log_level)
    asyncio.run(main())
