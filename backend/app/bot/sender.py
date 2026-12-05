"""Сборка aiogram-Bot для рассылки уведомлений воркером (`app.services.notifications`).

Отдельно от `app.bot.__main__`: бот опроса и бот рассылки живут в разных процессах, но
настройки транспорта у них общие — тот же токен и тот же relay, если он задан.
"""

from aiogram import Bot

from app.bot.session import RelaySession
from app.config import get_settings


def build_bot() -> Bot:
    """Bot с токеном из настроек; через relay, если он настроен (как в `app.bot.__main__`)."""
    settings = get_settings()
    session = (
        RelaySession(
            str(settings.telegram_relay_url), settings.telegram_relay_secret.get_secret_value()
        )
        if settings.telegram_relay_url
        else None
    )
    return Bot(token=settings.bot_token.get_secret_value(), session=session)
