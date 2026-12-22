from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from app.bot import webhook_config


@pytest.mark.parametrize("action", ["set", "delete", "info"])
async def test_webhook_configuration_preserves_pending_updates(
    action: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = SimpleNamespace(
        telegram_webhook_url="https://relay.example/webhook",
        telegram_webhook_secret=SecretStr("webhook-test-secret"),
    )
    bot = AsyncMock()
    bot.__aenter__.return_value = bot
    bot.get_webhook_info.return_value = SimpleNamespace(
        url="https://secret.example/webhook", pending_update_count=4
    )
    monkeypatch.setattr(webhook_config, "get_settings", lambda: settings)
    monkeypatch.setattr(webhook_config, "build_bot", lambda: bot)
    await webhook_config.configure(action)
    if action == "set":
        bot.set_webhook.assert_awaited_once_with(
            url=settings.telegram_webhook_url,
            secret_token="webhook-test-secret",
            allowed_updates=["message"],
            max_connections=1,
            drop_pending_updates=False,
        )
    elif action == "delete":
        bot.delete_webhook.assert_awaited_once_with(drop_pending_updates=False)
    else:
        assert capsys.readouterr().out == '{"enabled": true, "pending": 4}\n'
