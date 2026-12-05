import json

from app.auth.telegram import sign_init_data

__all__ = ["BOT_TOKEN", "sign_init_data", "user_json"]

# conftest выставляет его в окружение как BOT_TOKEN приложения
BOT_TOKEN = "123456:test-token"


def user_json(**overrides: object) -> str:
    """JSON-поле `user` initData. None означает «поля нет»: Telegram его просто опускает."""
    user: dict[str, object] = {"id": 42, "first_name": "Ivan", "username": "ivan"}
    user.update(overrides)
    user = {key: value for key, value in user.items() if value is not None}
    return json.dumps(user, ensure_ascii=False)
