from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import uvicorn
from aiogram import Bot, Dispatcher, Router
from pydantic import SecretStr

from app.bot import __main__ as entrypoint
from tests.helpers.telegram import BOT_TOKEN


@pytest.mark.parametrize("mode", ["polling", "webhook"])
async def test_delivery_mode_selects_one_transport(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot, dispatcher = Bot(BOT_TOKEN), Dispatcher()
    menu = AsyncMock()
    polling = AsyncMock()
    server = Mock(serve=AsyncMock())
    serve = Mock(return_value=server)
    monkeypatch.setattr(bot, "set_chat_menu_button", menu)
    monkeypatch.setattr(dispatcher, "start_polling", polling)
    monkeypatch.setattr(entrypoint, "build_bot", lambda: bot)
    monkeypatch.setattr(entrypoint, "Dispatcher", lambda **kwargs: dispatcher)
    monkeypatch.setattr(entrypoint, "router", Router())
    monkeypatch.setattr(entrypoint, "dispose_engine", AsyncMock())
    monkeypatch.setattr(uvicorn, "Server", serve)
    monkeypatch.setattr(
        entrypoint,
        "get_settings",
        lambda: SimpleNamespace(
            bot_update_mode=mode, telegram_webhook_secret=SecretStr("webhook-test-secret")
        ),
    )
    try:
        await entrypoint.main()
        if mode == "webhook":
            polling.assert_not_awaited()
            server.serve.assert_awaited_once()
            config = serve.call_args.args[0]
            assert config.host == "0.0.0.0"
            assert config.port == 8080
            assert config.access_log is False
        else:
            polling.assert_awaited_once()
            serve.assert_not_called()
    finally:
        await dispatcher.storage.close()
        await bot.session.close()
