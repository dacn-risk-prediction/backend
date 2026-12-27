import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

MlJobType = Literal["SYNC_DATA", "RETRAIN_MODELS"]
MlJobStatus = Literal["PENDING", "RUNNING", "SUCCEEDED", "FAILED"]


class AdminMlRetrainRequest(BaseModel):
    """Request payload for triggering production model retraining."""

    sync_before_retrain: bool = Field(
        default=True,
        description="Sync fresh data from Neon before retraining (all-or-nothing staging).",
    )


class AdminMlHealthSnapshot(BaseModel):
    """Extended Model Service /health snapshot (backward compatible with older model builds)."""

    status: str
    service: str
    model_status: str
    fail_threshold: float
    total_records_cached: int
    metrics: dict[str, Any] = Field(default_factory=dict)
    student_snapshots_cached: int = 0
    artifact_source: str = "image"
    data_version: str | None = None
    data_updated_at: str | None = None
    model_version: str | None = None
    model_updated_at: str | None = None
    student_tier_metrics: dict[str, Any] = Field(default_factory=dict)
    active_job: dict[str, Any] | None = None

    model_config = ConfigDict(extra="allow")


class AdminMlCooldowns(BaseModel):
    """Remaining cooldown durations (seconds) before each admin action may run again."""

    sync_retry_after_s: int = Field(ge=0)
    retrain_retry_after_s: int = Field(ge=0)


class MlJobResponse(BaseModel):
    """Admin ML sync/retrain job record returned to the Admin Web UI."""

    id: uuid.UUID
    job_type: MlJobType
    status: MlJobStatus
    step: str | None = None
    step_label: str | None = None
    progress_pct: int = Field(ge=0, le=100)
    sync_before_retrain: bool = False
    modal_call_id: str | None = None
    triggered_by: uuid.UUID
    triggered_by_name: str | None = None
    metrics_before: dict[str, Any] | None = None
    metrics_after: dict[str, Any] | None = None
    data_stats: dict[str, Any] | None = None
    error_message: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class MlJobListResponse(BaseModel):
    """Paginated audit log of recent Admin ML jobs."""

    items: list[MlJobResponse] = Field(default_factory=list)
    total: int = Field(ge=0)


class AdminMlStatusResponse(BaseModel):
    """Combined Model Service health, active job state (lazy-synced), and cooldowns."""

    service_online: bool
    health: AdminMlHealthSnapshot | None = None
    active_job: MlJobResponse | None = None
    cooldowns: AdminMlCooldowns
