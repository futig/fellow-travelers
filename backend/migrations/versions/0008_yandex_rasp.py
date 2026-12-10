"""yandex rasp provider codes

Добавляет `locations.provider_code` — код точки в API Яндекс.Расписаний: у вокзалов
это `s<цифры>` из `data/stations.csv`, у аэропортов он не заполняется (адаптер
передаёт IATA-код). Заодно старые рейсы поставщика переводятся в ручные:
AeroAPI удаляется, а `provider_ref` хранит uid нитки Яндекса, поэтому обновить
эти рейсы по прежним ссылкам нельзя. Сами рейсы остаются в группе и продолжают
работать как ручные; админ может пересоздать их через поиск Яндекса.

Откат удаляет только новую колонку. Рейсы остаются ручными: вернуть им
`source='provider'` и старые `provider_ref` невозможно — исходные значения
миграция намеренно не сохраняет.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-10 15:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("locations", sa.Column("provider_code", sa.String(length=16), nullable=True))
    op.execute(
        sa.text("UPDATE trips SET source = 'manual', provider_ref = NULL WHERE source = 'provider'")
    )


def downgrade() -> None:
    op.drop_column("locations", "provider_code")
