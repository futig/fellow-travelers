from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings


@pytest.fixture(autouse=True)
def _required_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
    monkeypatch.setenv("BOT_TOKEN", "123:abc")


def make_settings(monkeypatch: pytest.MonkeyPatch, bot_username: str) -> Settings:
    monkeypatch.setenv("BOT_USERNAME", bot_username)
    return Settings(_env_file=None)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("@my_bot1", "my_bot1"),
        ("my_bot1", "my_bot1"),
        ("abcde", "abcde"),
        ("a" * 32, "a" * 32),
    ],
)
def test_bot_username_valid(monkeypatch: pytest.MonkeyPatch, raw: str, expected: str) -> None:
    assert make_settings(monkeypatch, raw).bot_username == expected


@pytest.mark.parametrize(
    "raw",
    ["bad name", "abc", "abcd", "@abcd", "a" * 33, "", "@", "@@my_bot1", "my-bot1", "бот_тест"],
)
def test_bot_username_invalid(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    with pytest.raises(ValidationError, match="BOT_USERNAME"):
        make_settings(monkeypatch, raw)


def test_log_level_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOG_LEVEL", raising=False)

    assert make_settings(monkeypatch, "my_bot1").log_level == "INFO"


def test_log_level_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")

    assert make_settings(monkeypatch, "my_bot1").log_level == "DEBUG"


def make_web_app_url(monkeypatch: pytest.MonkeyPatch, raw: str) -> str | None:
    monkeypatch.setenv("BOT_USERNAME", "my_bot1")
    monkeypatch.setenv("WEB_APP_URL", raw)
    return Settings(_env_file=None).web_app_url


def make_yandex_base_url(monkeypatch: pytest.MonkeyPatch, raw: str) -> str:
    monkeypatch.setenv("BOT_USERNAME", "my_bot1")
    monkeypatch.setenv("YANDEX_RASP_BASE_URL", raw)
    return Settings(_env_file=None).yandex_rasp_base_url


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("poputchiki.example.com", "https://poputchiki.example.com"),
        ("https://poputchiki.example.com", "https://poputchiki.example.com"),
        ("https://poputchiki.example.com/", "https://poputchiki.example.com"),
        ("poputchiki.example.com/", "https://poputchiki.example.com"),
        ("", None),
        ("   ", None),
    ],
)
def test_web_app_url_normalized(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: str | None
) -> None:
    assert make_web_app_url(monkeypatch, raw) == expected


def test_web_app_url_default_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_USERNAME", "my_bot1")
    monkeypatch.delenv("WEB_APP_URL", raising=False)
    assert Settings(_env_file=None).web_app_url is None


@pytest.mark.parametrize("raw", ["http://poputchiki.example.com", "ftp://x.example.com"])
def test_web_app_url_requires_https(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    with pytest.raises(ValidationError, match="WEB_APP_URL"):
        make_web_app_url(monkeypatch, raw)


def test_yandex_rasp_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("YANDEX_RASP_API_KEY", raising=False)
    monkeypatch.delenv("YANDEX_RASP_BASE_URL", raising=False)
    monkeypatch.delenv("YANDEX_RASP_POLL_BUDGET", raising=False)

    settings = make_settings(monkeypatch, "my_bot1")

    assert settings.yandex_rasp_api_key.get_secret_value() == ""
    assert settings.yandex_rasp_base_url == "https://api.rasp.yandex-net.ru/v3.0"
    assert settings.yandex_rasp_poll_budget == 400


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", "https://api.rasp.yandex-net.ru/v3.0"),
        ("   ", "https://api.rasp.yandex-net.ru/v3.0"),
        ("https://api.example.com/v3.0/", "https://api.example.com/v3.0"),
        ("http://127.0.0.1:8080/", "http://127.0.0.1:8080"),
        (" https://api.example.com ", "https://api.example.com"),
    ],
)
def test_yandex_rasp_base_url_normalized(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: str
) -> None:
    assert make_yandex_base_url(monkeypatch, raw) == expected


@pytest.mark.parametrize("raw", ["api.example.com", "ftp://api.example.com"])
def test_yandex_rasp_base_url_requires_http(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    with pytest.raises(ValidationError, match="YANDEX_RASP_BASE_URL"):
        make_yandex_base_url(monkeypatch, raw)


@pytest.mark.parametrize(("raw", "expected"), [("0", 0), ("1", 1), ("400", 400)])
def test_yandex_rasp_poll_budget_from_env(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: int
) -> None:
    monkeypatch.setenv("BOT_USERNAME", "my_bot1")
    monkeypatch.setenv("YANDEX_RASP_POLL_BUDGET", raw)

    assert Settings(_env_file=None).yandex_rasp_poll_budget == expected


def test_yandex_rasp_poll_budget_rejects_negative(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_USERNAME", "my_bot1")
    monkeypatch.setenv("YANDEX_RASP_POLL_BUDGET", "-1")

    with pytest.raises(ValidationError, match="yandex_rasp_poll_budget"):
        Settings(_env_file=None)


def test_runtime_secret_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Production reads raw values from files, including shell/dotenv metacharacters."""
    for name in ("DATABASE_URL", "BOT_TOKEN", "TELEGRAM_RELAY_SECRET", "YANDEX_RASP_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BOT_USERNAME", "test_bot")
    monkeypatch.setenv("TELEGRAM_RELAY_URL", "https://relay.example.com")
    monkeypatch.setenv("APP_SECRETS_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    values = {
        "database_url": "postgresql+asyncpg://fellow:abc123@db:5432/fellow_travelers",
        "bot_token": "123:secret",
        "telegram_relay_secret": "literal-${NOT_AN_ENV_VAR}-'\\\"$",
        "yandex_rasp_api_key": "yandex-${NOT_AN_ENV_VAR}-secret",
    }
    for name, value in values.items():
        (tmp_path / name).write_text(value, encoding="utf-8")
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.database_url == values["database_url"]
        assert settings.bot_token.get_secret_value() == values["bot_token"]
        assert settings.telegram_relay_secret.get_secret_value() == values["telegram_relay_secret"]
        assert settings.yandex_rasp_api_key.get_secret_value() == values["yandex_rasp_api_key"]
    finally:
        get_settings.cache_clear()
