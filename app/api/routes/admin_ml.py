"""Admin-only endpoints for Neon data sync, production model retraining, and ML job tracking."""

import uuid

from fastapi import APIRouter, Body, Query, status
from fastapi.concurrency import run_in_threadpool

from app.api.deps import CurrentAdmin, SessionFactoryDep
from app.schemas.admin_ml import (
    AdminMlRetrainRequest,
    AdminMlStatusResponse,
    MlJobListResponse,
    MlJobResponse,
)
from app.services.admin_ml_service import admin_ml_service

router = APIRouter()


@router.get(
    "/status",
    response_model=AdminMlStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Model Service status, active ML job (lazy-synced), and cooldowns",
)
async def get_admin_ml_status(
    current_admin: CurrentAdmin,
    db_session_factory: SessionFactoryDep,
) -> AdminMlStatusResponse:
    """Return combined health metrics, active job state, and remaining cooldown seconds."""
    return await admin_ml_service.get_status(db_session_factory)


@router.post(
    "/sync",
    response_model=MlJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger async Neon data sync on the Model Service",
)
async def trigger_admin_ml_sync(
    current_admin: CurrentAdmin,
    db_session_factory: SessionFactoryDep,
) -> MlJobResponse:
    """Start a background Neon CSV cache sync job (protected by single-active lock and cooldown)."""
    return await admin_ml_service.trigger_job(
        db_session_factory,
        job_type="SYNC_DATA",
        triggered_by=current_admin.id,
        sync_before_retrain=False,
    )


@router.post(
    "/retrain",
    response_model=MlJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger async Tier 1 XGBoost + Tier 2 model retraining",
)
async def trigger_admin_ml_retrain(
    current_admin: CurrentAdmin,
    db_session_factory: SessionFactoryDep,
    payload: AdminMlRetrainRequest = Body(default_factory=AdminMlRetrainRequest),
) -> MlJobResponse:
    """Start an all-or-nothing background retrain job with Quality Gate and atomic swap."""
    return await admin_ml_service.trigger_job(
        db_session_factory,
        job_type="RETRAIN_MODELS",
        triggered_by=current_admin.id,
        sync_before_retrain=payload.sync_before_retrain,
    )


@router.get(
    "/jobs",
    response_model=MlJobListResponse,
    status_code=status.HTTP_200_OK,
    summary="List recent Admin ML sync/retrain jobs",
)
async def list_admin_ml_jobs(
    current_admin: CurrentAdmin,
    db_session_factory: SessionFactoryDep,
    limit: int = Query(default=10, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
) -> MlJobListResponse:
    """Retrieve paginated audit log of recent sync and retrain jobs."""
    return await run_in_threadpool(
        admin_ml_service.list_jobs,
        db_session_factory,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/jobs/{job_id}",
    response_model=MlJobResponse,
    status_code=status.HTTP_200_OK,
    summary="Get and lazy-sync progress for a specific Admin ML job",
)
async def get_admin_ml_job(
    job_id: uuid.UUID,
    current_admin: CurrentAdmin,
    db_session_factory: SessionFactoryDep,
) -> MlJobResponse:
    """Inspect a single ML job; polls Model Service when the job is still active."""
    return await admin_ml_service.sync_and_get_job(db_session_factory, job_id)
