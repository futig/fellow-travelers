import os
import re
from functools import lru_cache
from typing import Self

from pydantic import Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_BOT_USERNAME = re.compile(r"[A-Za-z0-9_]{5,32}")

_AEROAPI_BASE_URL = "https://aeroapi.flightaware.com/aeroapi"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    bot_token: SecretStr
    bot_username: str
    telegram_relay_url: HttpUrl | None = None
    telegram_relay_secret: SecretStr = SecretStr("")
    init_data_max_age_seconds: int = 86400
    debug: bool = False
    log_level: str = "INFO"
    # порт, на котором воркер отдаёт метрики Prometheus (только внутри сети compose)
    worker_metrics_port: int = Field(default=9100, ge=1, le=65535)
    web_app_url: str | None = None
    # без токена поиск рейсов недоступен: поиск отвечает 503, воркер не опрашивает рейсы
    flight_provider_token: SecretStr = SecretStr("")
    flight_provider_base_url: str = _AEROAPI_BASE_URL
    # ключ для ссылки перехода в Яндекс Go (`appmetrica_tracking_id`), без него ссылка не строится
    yandex_go_tracking_id: str | None = None

    @field_validator("bot_username")
    @classmethod
    def _check_bot_username(cls, value: str) -> str:
        """Имя бота идёт в ссылки t.me: снимаем ведущий «@» и падаем на старте при мусоре."""
        name = value.removeprefix("@")
        if not _BOT_USERNAME.fullmatch(name):
            raise ValueError("BOT_USERNAME: ожидается имя бота из 5–32 символов [A-Za-z0-9_]")
        return name

    @field_validator("web_app_url")
    @classmethod
    def _check_web_app_url(cls, value: str | None) -> str | None:
        """Адрес мини-приложения для кнопки меню: пусто → None, голый домен → https://."""
        if value is None:
            return None
        url = value.strip()
        if not url:
            return None
        if "://" not in url:
            url = f"https://{url}"
        if not url.startswith("https://"):
            raise ValueError("WEB_APP_URL: ожидается адрес с https://")
        return url.rstrip("/")

    @field_validator("flight_provider_token", mode="before")
    @classmethod
    def _keep_empty_flight_token(cls, value: object) -> object:
        """Пустая строка окружения — легитимное «токен не задан»: отдаём pydantic как есть."""
        return value

    @field_validator("flight_provider_base_url")
    @classmethod
    def _check_flight_provider_base_url(cls, value: str) -> str:
        """Пустое значение — публичный адрес по умолчанию; иначе адрес обязан начинаться с http."""
        url = value.strip()
        if not url:
            return _AEROAPI_BASE_URL
        if not url.startswith("http"):
            raise ValueError("FLIGHT_PROVIDER_BASE_URL: ожидается адрес, начинающийся с http")
        return url

    @field_validator("telegram_relay_url", mode="before")
    @classmethod
    def empty_relay_url(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("yandex_go_tracking_id", mode="before")
    @classmethod
    def _strip_yandex_go_tracking_id(cls, value: object) -> object:
        """Ключ нужен для ссылки перехода в Яндекс Go (`appmetrica_tracking_id`):
        пустое окружение — «не задано» → None, иначе снимаем пробелы."""
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return None
        return value

    @model_validator(mode="after")
    def validate_relay(self) -> Self:
        url = self.telegram_relay_url
        if bool(url) != bool(self.telegram_relay_secret.get_secret_value()):
            raise ValueError("TELEGRAM_RELAY_URL и TELEGRAM_RELAY_SECRET задаются вместе")
        if url and (
            url.scheme != "https"
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.path not in (None, "/")
        ):
            raise ValueError("TELEGRAM_RELAY_URL должен быть HTTPS-адресом без пути и параметров")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings(_secrets_dir=os.environ.get("APP_SECRETS_DIR"))
