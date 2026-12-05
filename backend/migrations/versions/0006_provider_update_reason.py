"""provider_update reason

Причина `provider_update` в истории группы: опрос рейса у поставщика обновил его время
или статус (M-01b). Значение уже описано в контракте (`docs/contracts/openapi.yaml`,
HistoryReason); здесь дополняется CHECK колонки `audit_log.reason` — без этого запись
с новой причиной отклоняется.

Список значений повторяет `str_enum(AuditReason)` из `app.models.enums`; текст условия —
как его хранит PostgreSQL после миграции 0003 (литералы `::character varying`), чтобы
сравнение схемы с метаданными моделей оставалось чистым.

Откат валиден, пока записей с `provider_update` нет: `audit_log` менять нельзя (таблица
только для добавления), а переписывать причину в старых записях — значит лгать в истории.
Если такие записи уже есть, оператору нужно сначала выгрузить или согласовать их обработку.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-04 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REASON_VALUES = (
    "go_solo",
    "cancel",
    "resume_search",
    "auto_match",
    "auto_fill",
    "incompatible_after_change",
    "member_left",
    "all_departed",
    "admin_edit",
)

_CHECK_NAME = "ck_audit_log_audit_reason"


def _check_sql(values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{value}'::character varying" for value in values)
    return f"reason IN ({quoted})"


def _replace_check(values: tuple[str, ...]) -> None:
    # op.f(): имя уже итоговое, конвенция имён не должна досоздавать префикс за него
    op.drop_constraint(op.f(_CHECK_NAME), "audit_log", type_="check")
    op.create_check_constraint(op.f(_CHECK_NAME), "audit_log", sa.text(_check_sql(values)))


def upgrade() -> None:
    _replace_check((*_REASON_VALUES, "provider_update"))


def downgrade() -> None:
    _replace_check(_REASON_VALUES)
