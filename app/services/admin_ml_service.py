"""Service orchestrating Admin ML data sync, retraining, locking, cooldowns, and lazy sync."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime, timezone
import logging
import math
from typing import Any
import uuid

from fastapi import status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import (
    AppException,
    EntityNotFoundError,
    ExternalServiceUnavailableError,
)
from app.models.ml_job import MlJob
from app.repositories.ml_job import ACTIVE_STATUSES, ml_job_repo
from app.schemas.admin_ml import (
    AdminMlCooldowns,
    AdminMlHealthSnapshot,
    AdminMlStatusResponse,
    MlJobListResponse,
    MlJobResponse,
    MlJobType,
)
from app.services.model_client import model_client

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractContextManager[Session]]

STALE_TIMEOUT_ERROR_MESSAGE = "Tiến trình quá thời gian chờ tối đa (20 phút)."


def _ensure_utc(dt: datetime | None) -> datetime | None:
    """Normalize naive SQLite timestamps to timezone-aware UTC for safe arithmetic."""
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _parse_iso_dt(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp string from Model Service safely."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return _ensure_utc(dt)


def _job_age_seconds(job: MlJob, now: datetime) -> float:
    ref = _ensure_utc(job.updated_at) or _ensure_utc(job.started_at) or _ensure_utc(job.created_at)
    if ref is None:
        return 0.0
    return (now - ref).total_seconds()


def _cooldown_seconds_for(job_type: str) -> int:
    if job_type == "SYNC_DATA":
        return int(settings.ML_SYNC_COOLDOWN_SECONDS)
    return int(settings.ML_RETRAIN_COOLDOWN_SECONDS)


def _enrich_health_snapshot_with_tiers(health: dict[str, Any]) -> dict[str, Any]:
    """Preserve raw /health fields while attaching normalized tier1/tier2 summaries for UI diffs."""
    enriched = dict(health)
    fail_clf = health.get("metrics") if isinstance(health.get("metrics"), dict) else {}
    t2 = health.get("student_tier_metrics") if isinstance(health.get("student_tier_metrics"), dict) else {}
    enriched.setdefault(
        "tier1",
        {
            "roc_auc": fail_clf.get("roc_auc"),
            "average_precision": fail_clf.get("average_precision"),
            "calibrated_threshold": fail_clf.get("calibrated_threshold", health.get("fail_threshold")),
            "f1": fail_clf.get("f1"),
        },
    )
    enriched.setdefault(
        "tier2",
        {
            "dropout_roc_auc": t2.get("dropout_roc_auc"),
            "interval_80_coverage": t2.get("interval_80_coverage"),
            "median_mae": t2.get("median_mae"),
            "overload_pct_inverse_increase": t2.get("overload_pct_inverse_increase"),
        },
    )
    return enriched


def _to_job_response(job: MlJob, triggered_by_name: str | None) -> MlJobResponse:
    return MlJobResponse(
        id=job.id,
        job_type=job.job_type,  # type: ignore[arg-type]
        status=job.status,  # type: ignore[arg-type]
        step=job.step,
        step_label=job.step_label,
        progress_pct=job.progress_pct,
        sync_before_retrain=bool(job.sync_before_retrain),
        modal_call_id=job.modal_call_id,
        triggered_by=job.triggered_by,
        triggered_by_name=triggered_by_name,
        metrics_before=job.metrics_before,
        metrics_after=job.metrics_after,
        data_stats=job.data_stats,
        error_message=job.error_message,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        updated_at=job.updated_at,
    )


class AdminMlService:
    """Control-plane coordinator between Neon `ml_jobs` and the external Model Service."""

    @staticmethod
    def _compute_retry_after(db: Session, job_type: str, now: datetime) -> int:
        cooldown_s = _cooldown_seconds_for(job_type)
        if cooldown_s <= 0:
            return 0
        latest = ml_job_repo.get_latest_succeeded_by_type(db, job_type)
        if latest is None:
            return 0
        ref = _ensure_utc(latest.finished_at) or _ensure_utc(latest.updated_at)
        if ref is None:
            return 0
        elapsed = (now - ref).total_seconds()
        remaining = cooldown_s - elapsed
        return max(0, math.ceil(remaining)) if remaining > 0 else 0

    @staticmethod
    def _get_active_snapshot(
        db_session_factory: SessionFactory,
    ) -> tuple[uuid.UUID, str, str, str | None, int, float] | None:
        now = datetime.now(timezone.utc)
        with db_session_factory() as db:
            active = ml_job_repo.get_active_job(db)
            if active is None:
                return None
            return (
                active.id,
                active.job_type,
                active.status,
                active.step,
                active.progress_pct,
                _job_age_seconds(active, now),
            )

    @staticmethod
    def _get_job_response(
        db_session_factory: SessionFactory,
        job_id: uuid.UUID,
    ) -> MlJobResponse | None:
        with db_session_factory() as db:
            row = ml_job_repo.get_by_id_with_user(db, job_id)
            if row is None:
                return None
            return _to_job_response(row[0], row[1])

    async def _lazy_sync_active_job(
        self,
        db_session_factory: SessionFactory,
        job_id: uuid.UUID,
    ) -> None:
        """Synchronize an active DB job against Model Service; auto-reload strictly once on success."""
        now = datetime.now(timezone.utc)

        def _load_active() -> tuple[str, str, str | None, int, float] | None:
            with db_session_factory() as db:
                job = ml_job_repo.get_by_id(db, job_id)
                if job is None or job.status not in ACTIVE_STATUSES:
                    return None
                return (
                    job.job_type,
                    job.status,
                    job.step,
                    job.progress_pct,
                    _job_age_seconds(job, now),
                )

        snapshot = await run_in_threadpool(_load_active)
        if snapshot is None:
            return
        job_type, _current_status, current_step, current_pct, age_s = snapshot
        is_stale = age_s >= float(settings.ML_JOB_STALE_TIMEOUT_SECONDS)

        try:
            remote = await model_client.get_admin_job_status(str(job_id))
        except EntityNotFoundError:
            def _mark_missing() -> None:
                with db_session_factory() as db:
                    ml_job_repo.transition_to_terminal(
                        db,
                        job_id,
                        target_status="FAILED",
                        step=current_step,
                        step_label="Tiến trình thất bại.",
                        progress_pct=current_pct,
                        finished_at=now,
                        updated_at=now,
                        error_message="Job record not found on Model Service.",
                    )

            await run_in_threadpool(_mark_missing)
            return
        except Exception as exc:
            if is_stale:
                def _mark_stale_unreachable() -> None:
                    with db_session_factory() as db:
                        ml_job_repo.transition_to_terminal(
                            db,
                            job_id,
                            target_status="FAILED",
                            step=current_step,
                            step_label="Tiến trình thất bại.",
                            progress_pct=current_pct,
                            finished_at=now,
                            updated_at=now,
                            error_message=STALE_TIMEOUT_ERROR_MESSAGE,
                        )

                await run_in_threadpool(_mark_stale_unreachable)
            else:
                logger.warning(
                    "Transient poll failure for ML job %s (keeping active): %s",
                    job_id,
                    exc,
                )
            return

        remote_status = str(remote.get("status") or "").upper()
        remote_step = remote.get("step") or current_step
        remote_label = remote.get("step_label")
        remote_pct = int(remote.get("progress_pct") if remote.get("progress_pct") is not None else current_pct)
        remote_started = _parse_iso_dt(remote.get("started_at"))
        remote_updated = _parse_iso_dt(remote.get("updated_at")) or now
        remote_finished = _parse_iso_dt(remote.get("finished_at")) or now
        remote_data_stats = remote.get("data_stats") if isinstance(remote.get("data_stats"), dict) else None
        remote_metrics_after = (
            remote.get("metrics_after") if isinstance(remote.get("metrics_after"), dict) else None
        )

        if remote_status == "SUCCEEDED":
            def _mark_succeeded() -> bool:
                with db_session_factory() as db:
                    return ml_job_repo.transition_to_terminal(
                        db,
                        job_id,
                        target_status="SUCCEEDED",
                        step="SUCCEEDED",
                        step_label=remote_label or "Hoàn tất thành công.",
                        progress_pct=100,
                        started_at=remote_started,
                        finished_at=remote_finished,
                        updated_at=remote_updated,
                        data_stats=remote_data_stats,
                        metrics_after=remote_metrics_after,
                        error_message=None,
                    )

            won = await run_in_threadpool(_mark_succeeded)
            if won:
                reload_scope = "data" if job_type == "SYNC_DATA" else "all"
                reload_succeeded = False
                try:
                    await model_client.trigger_reload(scope=reload_scope, force=False)
                    reload_succeeded = True
                except Exception as exc:
                    logger.warning(
                        "Best-effort hot-reload failed after ML job %s succeeded (Volume is already committed): %s",
                        job_id,
                        exc,
                    )
                if job_type == "SYNC_DATA" and remote_metrics_after is None:
                    after_snapshot: dict[str, Any] | None = None
                    if reload_succeeded:
                        try:
                            raw_after = await model_client.check_health()
                            after_snapshot = _enrich_health_snapshot_with_tiers(raw_after)
                        except Exception as exc:
                            logger.warning(
                                "Could not capture post-sync /health snapshot for job %s: %s",
                                job_id,
                                exc,
                            )
                    if after_snapshot is None and remote_data_stats is not None:
                        after_snapshot = {"data_stats": remote_data_stats}
                    if after_snapshot is not None:
                        await run_in_threadpool(
                            lambda: self._save_metrics_after(db_session_factory, job_id, after_snapshot)
                        )
            return

        if remote_status == "FAILED":
            err_msg = remote.get("error_message") or "Model job failed."

            def _mark_failed() -> None:
                with db_session_factory() as db:
                    ml_job_repo.transition_to_terminal(
                        db,
                        job_id,
                        target_status="FAILED",
                        step=remote_step,
                        step_label=remote_label or "Tiến trình thất bại.",
                        progress_pct=remote_pct,
                        started_at=remote_started,
                        finished_at=remote_finished,
                        updated_at=remote_updated,
                        data_stats=remote_data_stats,
                        error_message=str(err_msg),
                    )

            await run_in_threadpool(_mark_failed)
            return

        # Still PENDING or RUNNING remotely
        if is_stale:
            def _mark_stale_running() -> None:
                with db_session_factory() as db:
                    ml_job_repo.transition_to_terminal(
                        db,
                        job_id,
                        target_status="FAILED",
                        step=remote_step,
                        step_label="Tiến trình thất bại.",
                        progress_pct=remote_pct,
                        started_at=remote_started,
                        finished_at=now,
                        updated_at=now,
                        data_stats=remote_data_stats,
                        error_message=STALE_TIMEOUT_ERROR_MESSAGE,
                    )

            await run_in_threadpool(_mark_stale_running)
            return

        new_status = "RUNNING" if remote_status == "RUNNING" else "PENDING"

        def _update_prog() -> None:
            with db_session_factory() as db:
                ml_job_repo.update_progress(
                    db,
                    job_id,
                    status=new_status,
                    step=remote_step,
                    step_label=remote_label,
                    progress_pct=remote_pct,
                    started_at=remote_started,
                    updated_at=remote_updated,
                    data_stats=remote_data_stats,
                )

        await run_in_threadpool(_update_prog)

    @staticmethod
    def _save_modal_call_id(
        db_session_factory: SessionFactory,
        job_id: uuid.UUID,
        modal_call_id: str | None,
    ) -> None:
        with db_session_factory() as db:
            ml_job_repo.set_modal_call_id(db, job_id, modal_call_id)

    @staticmethod
    def _save_metrics_after(
        db_session_factory: SessionFactory,
        job_id: uuid.UUID,
        metrics_after: dict[str, Any],
    ) -> None:
        with db_session_factory() as db:
            ml_job_repo.update_metrics_after(db, job_id, metrics_after)

    async def get_status(self, db_session_factory: SessionFactory) -> AdminMlStatusResponse:
        """Return Model Service health, lazy-synced active job (if any), and remaining cooldowns."""
        active_info = await run_in_threadpool(self._get_active_snapshot, db_session_factory)
        active_job_resp: MlJobResponse | None = None
        if active_info is not None:
            active_id = active_info[0]
            await self._lazy_sync_active_job(db_session_factory, active_id)
            refreshed = await run_in_threadpool(self._get_job_response, db_session_factory, active_id)
            if refreshed is not None and refreshed.status in ACTIVE_STATUSES:
                active_job_resp = refreshed

        health_snapshot: AdminMlHealthSnapshot | None = None
        service_online = False
        try:
            raw_health = await model_client.check_health()
            health_snapshot = AdminMlHealthSnapshot.model_validate(raw_health)
            service_online = True
        except Exception as exc:
            logger.warning("Model Service /health check failed for admin status: %s", exc)

        def _load_cooldowns() -> AdminMlCooldowns:
            now = datetime.now(timezone.utc)
            with db_session_factory() as db:
                return AdminMlCooldowns(
                    sync_retry_after_s=self._compute_retry_after(db, "SYNC_DATA", now),
                    retrain_retry_after_s=self._compute_retry_after(db, "RETRAIN_MODELS", now),
                )

        cooldowns = await run_in_threadpool(_load_cooldowns)
        return AdminMlStatusResponse(
            service_online=service_online,
            health=health_snapshot,
            active_job=active_job_resp,
            cooldowns=cooldowns,
        )

    async def trigger_job(
        self,
        db_session_factory: SessionFactory,
        *,
        job_type: MlJobType,
        triggered_by: uuid.UUID,
        sync_before_retrain: bool = False,
    ) -> MlJobResponse:
        """Validate lock & cooldown, persist PENDING job, dispatch to Model, compensate on failure."""
        if not (settings.MODEL_SERVICE_ADMIN_KEY or "").strip():
            raise ExternalServiceUnavailableError(
                "MODEL_SERVICE_ADMIN_KEY is not configured on backend."
            )

        active_info = await run_in_threadpool(self._get_active_snapshot, db_session_factory)
        if active_info is not None:
            active_id = active_info[0]
            await self._lazy_sync_active_job(db_session_factory, active_id)
            still_active = await run_in_threadpool(self._get_active_snapshot, db_session_factory)
            if still_active is not None:
                raise AppException(
                    f"Another ML job is currently running ({still_active[0]}).",
                    status_code=status.HTTP_409_CONFLICT,
                    error_code="ML_JOB_CONFLICT",
                )

        def _check_cooldown() -> int:
            with db_session_factory() as db:
                return self._compute_retry_after(db, job_type, datetime.now(timezone.utc))

        retry_after = await run_in_threadpool(_check_cooldown)
        if retry_after > 0:
            raise AppException(
                f"Please wait {retry_after} seconds before starting another {job_type} job.",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                error_code="ML_COOLDOWN_ACTIVE",
                details={"retry_after_seconds": retry_after},
                headers={"Retry-After": str(retry_after)},
            )

        metrics_before: dict[str, Any] | None = None
        try:
            raw_before = await model_client.check_health()
            metrics_before = _enrich_health_snapshot_with_tiers(raw_before)
        except Exception as exc:
            logger.warning("Could not capture metrics_before snapshot for %s: %s", job_type, exc)

        job_id = uuid.uuid4()
        effective_sync_flag = bool(sync_before_retrain) if job_type == "RETRAIN_MODELS" else False

        def _insert_pending() -> None:
            with db_session_factory() as db:
                try:
                    ml_job_repo.create_pending(
                        db,
                        job_id=job_id,
                        job_type=job_type,
                        triggered_by=triggered_by,
                        sync_before_retrain=effective_sync_flag,
                        metrics_before=metrics_before,
                    )
                except IntegrityError as exc:
                    db.rollback()
                    raise AppException(
                        "Another ML job is currently running.",
                        status_code=status.HTTP_409_CONFLICT,
                        error_code="ML_JOB_CONFLICT",
                    ) from exc

        await run_in_threadpool(_insert_pending)

        try:
            if job_type == "SYNC_DATA":
                remote = await model_client.trigger_sync(str(job_id))
            else:
                remote = await model_client.trigger_retrain(
                    str(job_id),
                    sync_before_retrain=effective_sync_flag,
                )
        except Exception as exc:
            # On ambiguous network/timeout failures, probe once before releasing the lock
            # so a worker already spawned on Modal does not cause split-brain execution.
            if isinstance(exc, ExternalServiceUnavailableError):
                try:
                    probed = await model_client.get_admin_job_status(str(job_id))
                except EntityNotFoundError:
                    pass
                except Exception as probe_exc:
                    logger.warning(
                        "Post-timeout probe failed for ML job %s: %s",
                        job_id,
                        probe_exc,
                    )
                else:
                    rescued_call_id = probed.get("modal_call_id") if isinstance(probed, dict) else None
                    if rescued_call_id:
                        await run_in_threadpool(
                            self._save_modal_call_id,
                            db_session_factory,
                            job_id,
                            str(rescued_call_id),
                        )
                    await self._lazy_sync_active_job(db_session_factory, job_id)
                    rescued_resp = await run_in_threadpool(
                        self._get_job_response, db_session_factory, job_id
                    )
                    if rescued_resp is not None:
                        logger.info(
                            "Rescued ML job %s after ambiguous dispatch error (status=%s).",
                            job_id,
                            rescued_resp.status,
                        )
                        return rescued_resp

            now = datetime.now(timezone.utc)

            def _compensate_fail() -> None:
                with db_session_factory() as db:
                    ml_job_repo.transition_to_terminal(
                        db,
                        job_id,
                        target_status="FAILED",
                        step="PENDING",
                        step_label="Tiến trình thất bại.",
                        progress_pct=0,
                        finished_at=now,
                        updated_at=now,
                        error_message=str(exc),
                    )

            try:
                await run_in_threadpool(_compensate_fail)
            except Exception as comp_exc:
                logger.exception(
                    "Failed to compensate ml_jobs row %s after dispatch error: %s",
                    job_id,
                    comp_exc,
                )
            raise

        modal_call_id = remote.get("modal_call_id") if isinstance(remote, dict) else None

        def _save_call_id() -> MlJobResponse:
            with db_session_factory() as db:
                ml_job_repo.set_modal_call_id(db, job_id, str(modal_call_id) if modal_call_id else None)
                row = ml_job_repo.get_by_id_with_user(db, job_id)
                assert row is not None
                return _to_job_response(row[0], row[1])

        return await run_in_threadpool(_save_call_id)

    async def sync_and_get_job(
        self,
        db_session_factory: SessionFactory,
        job_id: uuid.UUID,
    ) -> MlJobResponse:
        """Load a job record, lazy-syncing if it is still PENDING or RUNNING."""
        existing = await run_in_threadpool(self._get_job_response, db_session_factory, job_id)
        if existing is None:
            raise EntityNotFoundError(f"ML job '{job_id}' not found")
        if existing.status in ACTIVE_STATUSES:
            await self._lazy_sync_active_job(db_session_factory, job_id)
            refreshed = await run_in_threadpool(self._get_job_response, db_session_factory, job_id)
            if refreshed is not None:
                return refreshed
        return existing

    def list_jobs(
        self,
        db_session_factory: SessionFactory,
        *,
        limit: int = 10,
        offset: int = 0,
    ) -> MlJobListResponse:
        """Return paginated ML job audit log ordered newest-first."""
        with db_session_factory() as db:
            rows, total = ml_job_repo.list_paginated(db, limit=limit, offset=offset)
            items = [_to_job_response(job, user_name) for job, user_name in rows]
        return MlJobListResponse(items=items, total=total)


admin_ml_service = AdminMlService()
