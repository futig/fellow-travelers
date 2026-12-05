import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, str_enum
from app.models.enums import JobStatus, NotifyKind


class Notification(Base):
    """Уведомление участникам группы: ставится в транзакции правки, рассылается воркером.

    Отдельная таблица-аутбокс, а не очередь заданий: у дедупликации свой ключ с `trip_id`
    (`trip_changed` двух разных рейсов не склеивается), а выполнение — не транзакция в БД,
    а рассылка сообщений через бота. Поведение повторов повторяет `BackgroundJob`: при ошибке
    растёт `attempts`, `run_after` сдвигается, после лимита попыток статус `failed`.
    `trip_id` без FK, как у заданий: уведомление переживает удаление рейса (тогда оно просто
    выполняется без отправки). Статус переиспользует перечисление заданий: наборы статусов
    совпадают, второй одинаковый CHECK в БД не страшен.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        Index(
            "ix_notifications_pending_run_after",
            "run_after",
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_notifications_event_id", "event_id"),
        # одно ожидающее уведомление на группу, вид и рейс; NULLS NOT DISTINCT, чтобы и
        # уведомления без рейса (состав/точки) дедуплицировались, а не только по trip_id
        Index(
            "uq_notifications_pending",
            "event_id",
            "kind",
            "trip_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    kind: Mapped[NotifyKind] = mapped_column(str_enum(NotifyKind, name="notify_kind", length=32))
    trip_id: Mapped[uuid.UUID | None]
    status: Mapped[JobStatus] = mapped_column(
        str_enum(JobStatus, name="job_status"), server_default=JobStatus.PENDING.value
    )
    attempts: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_error: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
