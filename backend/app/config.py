import os
import re
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_BOT_USERNAME = re.compile(r"[A-Za-z0-9_]{5,32}")

_YANDEX_RASP_BASE_URL = "https://api.rasp.yandex-net.ru/v3.0"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    bot_token: SecretStr
    bot_username: str
    telegram_relay_url: HttpUrl | None = None
    telegram_relay_secret: SecretStr = SecretStr("")
    bot_update_mode: Literal["polling", "webhook"] = "polling"
    telegram_webhook_url: HttpUrl | None = None
    telegram_webhook_secret: SecretStr = SecretStr("")
    init_data_max_age_seconds: int = 86400
    debug: bool = False
    log_level: str = "INFO"
    # порт, на котором воркер отдаёт метрики Prometheus (только внутри сети compose)
    worker_metrics_port: int = Field(default=9100, ge=1, le=65535)
    web_app_url: str | None = None
    # без ключа поиск рейсов недоступен: поиск отвечает 503, воркер не опрашивает рейсы
    yandex_rasp_api_key: SecretStr = SecretStr("")
    yandex_rasp_base_url: str = _YANDEX_RASP_BASE_URL
    # суточный бюджет запросов воркера к API; 0 — опрос выключен
    yandex_rasp_poll_budget: int = Field(default=400, ge=0)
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

    @field_validator("yandex_rasp_base_url")
    @classmethod
    def _check_yandex_rasp_base_url(cls, value: str) -> str:
        """Пустое значение — публичный адрес по умолчанию; иначе адрес без завершающего слэша."""
        url = value.strip()
        if not url:
            return _YANDEX_RASP_BASE_URL
        if not url.startswith("http"):
            raise ValueError("YANDEX_RASP_BASE_URL: ожидается адрес, начинающийся с http")
        return url.rstrip("/")

    @field_validator("telegram_relay_url", "telegram_webhook_url", mode="before")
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

    @model_validator(mode="after")
    def validate_webhook(self) -> Self:
        secret = self.telegram_webhook_secret.get_secret_value()
        if secret and not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", secret):
            raise ValueError("TELEGRAM_WEBHOOK_SECRET: ожидается 1–256 символов [A-Za-z0-9_-]")
        if self.bot_update_mode == "webhook" and not secret:
            raise ValueError("Для webhook требуется TELEGRAM_WEBHOOK_SECRET")
        url = self.telegram_webhook_url
        if url and (
            url.scheme != "https" or url.username or url.password or url.query or url.fragment
        ):
            raise ValueError("TELEGRAM_WEBHOOK_URL должен быть HTTPS-адресом без параметров")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings(_secrets_dir=os.environ.get("APP_SECRETS_DIR"))
