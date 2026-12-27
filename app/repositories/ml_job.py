import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.ml_job import MlJob
from app.models.user import User

ACTIVE_STATUSES: tuple[str, str] = ("PENDING", "RUNNING")
TERMINAL_STATUSES: tuple[str, str] = ("SUCCEEDED", "FAILED")


class MlJobRepository:
    """Repository managing persistence, single-active lock, and atomic transitions for MlJob."""

    def create_pending(
        self,
        db: Session,
        *,
        job_id: uuid.UUID,
        job_type: str,
        triggered_by: uuid.UUID,
        sync_before_retrain: bool = False,
        metrics_before: dict[str, Any] | None = None,
    ) -> MlJob:
        """Insert a PENDING job row; lets IntegrityError propagate on uq_ml_jobs_single_active clash."""
        now = datetime.now(timezone.utc)
        job = MlJob(
            id=job_id,
            job_type=job_type,
            status="PENDING",
            step="PENDING",
            step_label="Đang khởi tạo tiến trình...",
            progress_pct=0,
            sync_before_retrain=sync_before_retrain,
            triggered_by=triggered_by,
            metrics_before=metrics_before,
            created_at=now,
            updated_at=now,
        )
        db.add(job)
        db.commit()
        db.refresh(job)
        return job

    def get_by_id(self, db: Session, job_id: uuid.UUID) -> MlJob | None:
        return db.scalar(select(MlJob).where(MlJob.id == job_id))

    def get_by_id_with_user(
        self,
        db: Session,
        job_id: uuid.UUID,
    ) -> tuple[MlJob, str | None] | None:
        row = db.execute(
            select(MlJob, User.name)
            .outerjoin(User, MlJob.triggered_by == User.id)
            .where(MlJob.id == job_id)
        ).first()
        if row is None:
            return None
        return row[0], row[1]

    def get_active_job(self, db: Session) -> MlJob | None:
        return db.scalar(
            select(MlJob)
            .where(MlJob.status.in_(ACTIVE_STATUSES))
            .order_by(MlJob.created_at.desc())
            .limit(1)
        )

    def get_latest_succeeded_by_type(self, db: Session, job_type: str) -> MlJob | None:
        return db.scalar(
            select(MlJob)
            .where(MlJob.job_type == job_type, MlJob.status == "SUCCEEDED")
            .order_by(MlJob.finished_at.desc(), MlJob.created_at.desc())
            .limit(1)
        )

    def list_paginated(
        self,
        db: Session,
        *,
        limit: int = 10,
        offset: int = 0,
    ) -> tuple[list[tuple[MlJob, str | None]], int]:
        total = int(db.scalar(select(func.count()).select_from(MlJob)) or 0)
        rows = db.execute(
            select(MlJob, User.name)
            .outerjoin(User, MlJob.triggered_by == User.id)
            .order_by(MlJob.created_at.desc())
            .offset(offset)
            .limit(limit)
        ).all()
        return [(row[0], row[1]) for row in rows], total

    def set_modal_call_id(
        self,
        db: Session,
        job_id: uuid.UUID,
        modal_call_id: str | None,
    ) -> MlJob | None:
        now = datetime.now(timezone.utc)
        db.execute(
            update(MlJob)
            .where(MlJob.id == job_id)
            .values(modal_call_id=modal_call_id, updated_at=now)
        )
        db.commit()
        return self.get_by_id(db, job_id)

    def update_progress(
        self,
        db: Session,
        job_id: uuid.UUID,
        *,
        status: str,
        step: str | None,
        step_label: str | None,
        progress_pct: int,
        started_at: datetime | None,
        updated_at: datetime,
        data_stats: dict[str, Any] | None = None,
    ) -> MlJob | None:
        """Update non-terminal job progress only while the job is still active."""
        values: dict[str, Any] = {
            "status": status,
            "step": step,
            "step_label": step_label,
            "progress_pct": max(0, min(100, int(progress_pct))),
            "updated_at": updated_at,
        }
        if started_at is not None:
            values["started_at"] = started_at
        if data_stats is not None:
            values["data_stats"] = data_stats

        res = db.execute(
            update(MlJob)
            .where(MlJob.id == job_id, MlJob.status.in_(ACTIVE_STATUSES))
            .values(**values)
        )
        db.commit()
        if (res.rowcount or 0) != 1:
            return None
        return self.get_by_id(db, job_id)

    def transition_to_terminal(
        self,
        db: Session,
        job_id: uuid.UUID,
        *,
        target_status: str,
        step: str | None,
        step_label: str | None,
        progress_pct: int,
        started_at: datetime | None = None,
        finished_at: datetime,
        updated_at: datetime,
        data_stats: dict[str, Any] | None = None,
        metrics_after: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> bool:
        """Atomically transition an active job to SUCCEEDED/FAILED; returns True only once."""
        if target_status not in TERMINAL_STATUSES:
            raise ValueError(f"Invalid terminal status: {target_status}")

        values: dict[str, Any] = {
            "status": target_status,
            "step": step,
            "step_label": step_label,
            "progress_pct": max(0, min(100, int(progress_pct))),
            "finished_at": finished_at,
            "updated_at": updated_at,
            "error_message": error_message,
        }
        if started_at is not None:
            values["started_at"] = started_at
        if data_stats is not None:
            values["data_stats"] = data_stats
        if metrics_after is not None:
            values["metrics_after"] = metrics_after

        res = db.execute(
            update(MlJob)
            .where(MlJob.id == job_id, MlJob.status.in_(ACTIVE_STATUSES))
            .values(**values)
        )
        db.commit()
        return (res.rowcount or 0) == 1

    def update_metrics_after(
        self,
        db: Session,
        job_id: uuid.UUID,
        metrics_after: dict[str, Any],
    ) -> None:
        db.execute(
            update(MlJob)
            .where(MlJob.id == job_id)
            .values(metrics_after=metrics_after, updated_at=datetime.now(timezone.utc))
        )
        db.commit()


ml_job_repo = MlJobRepository()
