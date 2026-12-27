import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    JSON,
    SmallInteger,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base_class import Base

_JSON_DICT_TYPE = JSON().with_variant(JSONB(), "postgresql")


class MlJob(Base):
    """Audit log and single-active lock record for Admin ML sync/retrain jobs."""

    __tablename__ = "ml_jobs"
    __table_args__ = (
        Index(
            "uq_ml_jobs_single_active",
            text("(1)"),
            unique=True,
            sqlite_where=text("status IN ('PENDING', 'RUNNING')"),
            postgresql_where=text("status IN ('PENDING', 'RUNNING')"),
        ),
        Index("ix_ml_jobs_created_at_desc", text("created_at DESC")),
        Index(
            "ix_ml_jobs_type_status_finished",
            "job_type",
            "status",
            text("finished_at DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    job_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    step: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    step_label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    progress_pct: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    sync_before_retrain: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    modal_call_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    triggered_by: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    metrics_before: Mapped[Optional[dict[str, Any]]] = mapped_column(
        _JSON_DICT_TYPE,
        nullable=True,
    )
    metrics_after: Mapped[Optional[dict[str, Any]]] = mapped_column(
        _JSON_DICT_TYPE,
        nullable=True,
    )
    data_stats: Mapped[Optional[dict[str, Any]]] = mapped_column(
        _JSON_DICT_TYPE,
        nullable=True,
    )
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
