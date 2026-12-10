"""transport mode train

Добавляет `train` в CHECK колонки `trips.mode`: поезд — такой же ручной рейс группы,
как и ручной авиарейс, но с вокзалами вместо аэропортов (docs/superpowers/plans/).

Список значений повторяет `str_enum(TransportMode)` из `app.models.enums`. Колонка —
VARCHAR + CHECK (`native_enum=False`), поэтому достаточно пересоздать ограничение.

Откат валиден, пока в БД нет поездов: CHECK не даст сохранить `mode='train'`, а переписывать
рейсы в полёты — значит ломать данные. При наличии поездов миграция явно об этом сообщает.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-10 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FLIGHT_ONLY = ("flight",)
_ALL_MODES = ("flight", "train")
_CHECK_NAME = "ck_trips_transport_mode"


def _check_sql(values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"mode IN ({quoted})"


def _replace_check(values: tuple[str, ...]) -> None:
    # op.f(): имя уже итоговое, конвенция имён не должна досоздавать префикс за него
    op.drop_constraint(op.f(_CHECK_NAME), "trips", type_="check")
    op.create_check_constraint(op.f(_CHECK_NAME), "trips", sa.text(_check_sql(values)))


def upgrade() -> None:
    _replace_check(_ALL_MODES)


def downgrade() -> None:
    bind = op.get_bind()
    has_trains = bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM trips WHERE mode = 'train')"))
    if has_trains:
        raise RuntimeError(
            "Нельзя откатить миграцию 0007: в таблице trips есть поезда (mode='train'). "
            "Удалите или перенесите их и повторите откат."
        )
    _replace_check(_FLIGHT_ONLY)
