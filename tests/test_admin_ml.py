"""Tests for Admin ML operations: ModelServiceClient, MlJobRepository, AdminMlService, and API routes."""

import logging
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import (
    AppException,
    EntityNotFoundError,
    ExternalServiceUnavailableError,
)
from app.services.model_client import ModelServiceClient, model_client
from tests.conftest import auth_headers


# ==========================================
# Task 2: ModelServiceClient Admin Methods
# ==========================================


@pytest.mark.anyio
async def test_admin_client_fail_closed_when_key_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", None)
    client = ModelServiceClient(base_url="http://model.test")
    mock_http = AsyncMock()
    mock_http.request = AsyncMock()
    monkeypatch.setattr(client, "_get_client", lambda: mock_http)

    for call in (
        client.trigger_sync("job-1"),
        client.trigger_retrain("job-1", sync_before_retrain=True),
        client.get_admin_job_status("job-1"),
        client.trigger_reload(scope="all", force=False),
    ):
        with pytest.raises(ExternalServiceUnavailableError) as exc_info:
            await call
        assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE

    mock_http.request.assert_not_awaited()


@pytest.mark.anyio
async def test_admin_client_requests_headers_payloads_and_timeouts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "super-secret-admin-key-32-chars!!"
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", secret)
    client = ModelServiceClient(base_url="http://model.test/")

    recorded: list[dict[str, object]] = []

    async def _fake_request(method: str, url: str, **kwargs):
        recorded.append({"method": method, "url": url, **kwargs})
        return httpx.Response(200, json={"ok": True}, request=httpx.Request(method, url))

    mock_http = AsyncMock()
    mock_http.request = AsyncMock(side_effect=_fake_request)
    monkeypatch.setattr(client, "_get_client", lambda: mock_http)

    job_id = str(uuid.uuid4())
    await client.trigger_sync(job_id)
    await client.trigger_retrain(job_id, sync_before_retrain=False)
    await client.get_admin_job_status(job_id)
    await client.trigger_reload(scope="data", force=True)

    assert len(recorded) == 4
    expected_headers = {"X-Internal-Admin-Key": secret}

    assert recorded[0]["method"] == "POST"
    assert recorded[0]["url"] == "http://model.test/internal/admin/sync"
    assert recorded[0]["json"] == {"job_id": job_id}
    assert recorded[0]["headers"] == expected_headers
    assert recorded[0]["timeout"] == 15.0

    assert recorded[1]["method"] == "POST"
    assert recorded[1]["url"] == "http://model.test/internal/admin/retrain"
    assert recorded[1]["json"] == {"job_id": job_id, "sync_before_retrain": False}
    assert recorded[1]["headers"] == expected_headers
    assert recorded[1]["timeout"] == 15.0

    assert recorded[2]["method"] == "GET"
    assert recorded[2]["url"] == f"http://model.test/internal/admin/jobs/{job_id}"
    assert recorded[2]["json"] is None
    assert recorded[2]["headers"] == expected_headers
    assert recorded[2]["timeout"] == 10.0

    assert recorded[3]["method"] == "POST"
    assert recorded[3]["url"] == "http://model.test/internal/admin/reload"
    assert recorded[3]["json"] == {"scope": "data", "force": True}
    assert recorded[3]["headers"] == expected_headers
    assert recorded[3]["timeout"] == 30.0


@pytest.mark.anyio
async def test_admin_client_auth_error_and_conflict_mapping(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "super-secret-admin-key-do-not-leak"
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", secret)
    client = ModelServiceClient(base_url="http://model.test")

    req = httpx.Request("POST", "http://model.test/internal/admin/sync")

    # 1. 409 Conflict -> ML_JOB_CONFLICT
    mock_409 = AsyncMock()
    mock_409.request = AsyncMock(
        return_value=httpx.Response(409, json={"detail": "Another ML job is already active"}, request=req)
    )
    monkeypatch.setattr(client, "_get_client", lambda: mock_409)
    with pytest.raises(AppException) as exc_409:
        await client.trigger_sync("job-conflict")
    assert exc_409.value.status_code == status.HTTP_409_CONFLICT
    assert exc_409.value.error_code == "ML_JOB_CONFLICT"

    # 2. 401 on admin endpoint -> 502 UPSTREAM_MODEL_AUTH_ERROR, never leaks key in detail or logs
    mock_401 = AsyncMock()
    mock_401.request = AsyncMock(
        return_value=httpx.Response(401, json={"detail": "Invalid or missing X-Internal-Admin-Key"}, request=req)
    )
    monkeypatch.setattr(client, "_get_client", lambda: mock_401)
    with caplog.at_level(logging.CRITICAL):
        with pytest.raises(AppException) as exc_401:
            await client.trigger_sync("job-auth-fail")
    assert exc_401.value.status_code == status.HTTP_502_BAD_GATEWAY
    assert exc_401.value.error_code == "UPSTREAM_MODEL_AUTH_ERROR"
    assert secret not in exc_401.value.detail
    assert secret not in caplog.text

    # 3. 404 on job status -> EntityNotFoundError
    req_get = httpx.Request("GET", "http://model.test/internal/admin/jobs/missing")
    mock_404 = AsyncMock()
    mock_404.request = AsyncMock(
        return_value=httpx.Response(404, json={"detail": "Admin job 'missing' not found."}, request=req_get)
    )
    monkeypatch.setattr(client, "_get_client", lambda: mock_404)
    with pytest.raises(EntityNotFoundError) as exc_404:
        await client.get_admin_job_status("missing")
    assert exc_404.value.status_code == status.HTTP_404_NOT_FOUND


# ==========================================
# Task 3: MlJobRepository
# ==========================================


def test_ml_job_repo_single_active_and_terminal_transition_once(
    db_session: Session,
    seeded_entities: dict[str, object],
) -> None:
    from app.repositories.ml_job import ml_job_repo

    admin_user = seeded_entities["admin_user"]
    now = datetime.now(timezone.utc)
    job_a_id = uuid.uuid4()
    job_b_id = uuid.uuid4()

    job_a = ml_job_repo.create_pending(
        db_session,
        job_id=job_a_id,
        job_type="SYNC_DATA",
        triggered_by=admin_user.id,
        sync_before_retrain=False,
        metrics_before={"total_records_cached": 394788},
    )
    assert job_a.status == "PENDING"

    # Second concurrent active job must hit uq_ml_jobs_single_active
    with pytest.raises(IntegrityError):
        ml_job_repo.create_pending(
            db_session,
            job_id=job_b_id,
            job_type="RETRAIN_MODELS",
            triggered_by=admin_user.id,
            sync_before_retrain=True,
        )
    db_session.rollback()

    # Conditional terminal transition succeeds strictly once
    won = ml_job_repo.transition_to_terminal(
        db_session,
        job_a_id,
        target_status="SUCCEEDED",
        step="SUCCEEDED",
        step_label="Hoàn tất thành công.",
        progress_pct=100,
        started_at=now,
        finished_at=now,
        updated_at=now,
        data_stats={"course_records": 400000, "student_snapshots": 76000},
    )
    assert won is True

    lost = ml_job_repo.transition_to_terminal(
        db_session,
        job_a_id,
        target_status="FAILED",
        step="FAILED",
        step_label="Tiến trình thất bại.",
        progress_pct=50,
        finished_at=now,
        updated_at=now,
        error_message="Should not overwrite SUCCEEDED",
    )
    assert lost is False

    refreshed_a = ml_job_repo.get_by_id(db_session, job_a_id)
    assert refreshed_a is not None
    assert refreshed_a.status == "SUCCEEDED"
    assert refreshed_a.error_message is None

    # Now that job A is terminal, creating job B must succeed
    job_b = ml_job_repo.create_pending(
        db_session,
        job_id=job_b_id,
        job_type="RETRAIN_MODELS",
        triggered_by=admin_user.id,
        sync_before_retrain=True,
    )
    assert job_b.status == "PENDING"


def test_ml_job_repo_pagination_and_user_name_join(
    db_session: Session,
    seeded_entities: dict[str, object],
) -> None:
    from app.models.ml_job import MlJob
    from app.repositories.ml_job import ml_job_repo

    admin_user = seeded_entities["admin_user"]
    base = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
    ids = [uuid.uuid4(), uuid.uuid4(), uuid.uuid4()]
    for idx, jid in enumerate(ids):
        ts = base + timedelta(minutes=idx)
        db_session.add(
            MlJob(
                id=jid,
                job_type="SYNC_DATA" if idx % 2 == 0 else "RETRAIN_MODELS",
                status="SUCCEEDED",
                progress_pct=100,
                triggered_by=admin_user.id,
                created_at=ts,
                finished_at=ts,
                updated_at=ts,
            )
        )
    db_session.commit()

    rows, total = ml_job_repo.list_paginated(db_session, limit=2, offset=0)
    assert total == 3
    assert len(rows) == 2
    assert [row[0].id for row in rows] == [ids[2], ids[1]]
    assert rows[0][1] == admin_user.name

    latest_sync = ml_job_repo.get_latest_succeeded_by_type(db_session, "SYNC_DATA")
    assert latest_sync is not None
    assert latest_sync.id == ids[2]


def test_ml_job_repo_update_progress_ignores_terminal_job(
    db_session: Session,
    seeded_entities: dict[str, object],
) -> None:
    from app.repositories.ml_job import ml_job_repo

    admin_user = seeded_entities["admin_user"]
    now = datetime.now(timezone.utc)
    job_id = uuid.uuid4()
    ml_job_repo.create_pending(
        db_session,
        job_id=job_id,
        job_type="SYNC_DATA",
        triggered_by=admin_user.id,
    )
    ml_job_repo.transition_to_terminal(
        db_session,
        job_id,
        target_status="FAILED",
        step="SYNCING_DATA",
        step_label="Tiến trình thất bại.",
        progress_pct=25,
        finished_at=now,
        updated_at=now,
        error_message="Network error",
    )

    updated = ml_job_repo.update_progress(
        db_session,
        job_id,
        status="RUNNING",
        step="PUBLISHING",
        step_label="Late write",
        progress_pct=80,
        started_at=now,
        updated_at=now,
    )
    assert updated is None
    reloaded = ml_job_repo.get_by_id(db_session, job_id)
    assert reloaded is not None
    assert reloaded.status == "FAILED"
    assert reloaded.progress_pct == 25


# ==========================================
# Task 4: AdminMlService & /api/v1/admin/ml/*
# ==========================================


def _sample_health_payload() -> dict[str, object]:
    return {
        "status": "ok",
        "service": "dacn-model-service",
        "model_status": "loaded",
        "fail_threshold": 0.403846,
        "total_records_cached": 394788,
        "metrics": {"roc_auc": 0.9835, "average_precision": 0.9207, "f1": 0.827},
        "student_snapshots_cached": 75596,
        "artifact_source": "volume",
        "data_version": "2026-12-26T16:40:12Z",
        "data_updated_at": "2026-12-26T16:40:12Z",
        "model_version": "2026-12-26T16:43:05Z",
        "model_updated_at": "2026-12-26T16:43:05Z",
        "student_tier_metrics": {
            "dropout_roc_auc": 0.9653,
            "interval_80_coverage": 0.802,
            "median_mae": 0.24,
            "overload_pct_inverse_increase": 0.0,
        },
        "active_job": None,
    }


def test_admin_ml_rbac_rejects_unauthenticated_and_non_admin(
    client: TestClient,
    seeded_entities: dict[str, object],
) -> None:
    student = seeded_entities["student_user"]
    lecturer = seeded_entities["lecturer_user"]
    random_id = uuid.uuid4()

    endpoints = (
        ("GET", "/api/v1/admin/ml/status", None),
        ("POST", "/api/v1/admin/ml/sync", None),
        ("POST", "/api/v1/admin/ml/retrain", {"sync_before_retrain": True}),
        ("GET", "/api/v1/admin/ml/jobs", None),
        ("GET", f"/api/v1/admin/ml/jobs/{random_id}", None),
    )
    for method, path, body in endpoints:
        unauth = client.request(method, path, json=body)
        assert unauth.status_code == status.HTTP_401_UNAUTHORIZED

        stud_res = client.request(method, path, json=body, headers=auth_headers(student))
        assert stud_res.status_code == status.HTTP_403_FORBIDDEN

        lect_res = client.request(method, path, json=body, headers=auth_headers(lecturer))
        assert lect_res.status_code == status.HTTP_403_FORBIDDEN


def test_status_returns_200_when_model_offline(
    client: TestClient,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(
        model_client,
        "check_health",
        AsyncMock(side_effect=ExternalServiceUnavailableError("Model offline")),
    )

    res = client.get("/api/v1/admin/ml/status", headers=auth_headers(admin))
    assert res.status_code == status.HTTP_200_OK
    body = res.json()
    assert body["service_online"] is False
    assert body["health"] is None
    assert body["active_job"] is None
    assert body["cooldowns"] == {"sync_retry_after_s": 0, "retrain_retry_after_s": 0}


def test_status_online_with_extended_health_and_active_job(
    client: TestClient,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(
        model_client,
        "check_health",
        AsyncMock(return_value=_sample_health_payload()),
    )

    res = client.get("/api/v1/admin/ml/status", headers=auth_headers(admin))
    assert res.status_code == status.HTTP_200_OK
    body = res.json()
    assert body["service_online"] is True
    assert body["health"]["artifact_source"] == "volume"
    assert body["health"]["student_snapshots_cached"] == 75596
    assert body["health"]["student_tier_metrics"]["dropout_roc_auc"] == 0.9653


def test_trigger_sync_and_retrain_202_and_cooldown_429(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.repositories.ml_job import ml_job_repo

    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", "valid-admin-key")
    monkeypatch.setattr(settings, "ML_SYNC_COOLDOWN_SECONDS", 60)
    monkeypatch.setattr(settings, "ML_RETRAIN_COOLDOWN_SECONDS", 300)
    monkeypatch.setattr(
        model_client,
        "check_health",
        AsyncMock(return_value=_sample_health_payload()),
    )
    mock_sync = AsyncMock(
        return_value={
            "job_id": "ignored",
            "job_type": "SYNC_DATA",
            "status": "PENDING",
            "runner": "modal",
            "modal_call_id": "fc-sync-123",
            "accepted_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    mock_retrain = AsyncMock(
        return_value={
            "job_id": "ignored",
            "job_type": "RETRAIN_MODELS",
            "status": "PENDING",
            "runner": "modal",
            "modal_call_id": "fc-retrain-456",
            "accepted_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    monkeypatch.setattr(model_client, "trigger_sync", mock_sync)
    monkeypatch.setattr(model_client, "trigger_retrain", mock_retrain)
    monkeypatch.setattr(
        model_client,
        "get_admin_job_status",
        AsyncMock(
            return_value={
                "status": "RUNNING",
                "step": "SYNCING_DATA",
                "step_label": "Đang đồng bộ dữ liệu từ Neon DB...",
                "progress_pct": 25,
            }
        ),
    )

    res = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert res.status_code == status.HTTP_202_ACCEPTED
    sync_job = res.json()
    assert sync_job["job_type"] == "SYNC_DATA"
    assert sync_job["modal_call_id"] == "fc-sync-123"
    assert sync_job["triggered_by_name"] == admin.name
    mock_sync.assert_awaited_once_with(sync_job["id"])

    # Second POST while active -> 409 ML_JOB_CONFLICT
    conflict_res = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert conflict_res.status_code == status.HTTP_409_CONFLICT
    assert conflict_res.json()["error"]["code"] == "ML_JOB_CONFLICT"

    # Mark SYNC_DATA SUCCEEDED 10s ago -> SYNC cooldown active, RETRAIN NOT blocked
    finished_at = datetime.now(timezone.utc) - timedelta(seconds=10)
    ml_job_repo.transition_to_terminal(
        db_session,
        uuid.UUID(sync_job["id"]),
        target_status="SUCCEEDED",
        step="SUCCEEDED",
        step_label="Hoàn tất thành công.",
        progress_pct=100,
        finished_at=finished_at,
        updated_at=finished_at,
    )

    cooldown_res = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert cooldown_res.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert cooldown_res.json()["error"]["code"] == "ML_COOLDOWN_ACTIVE"
    retry_after = cooldown_res.json()["error"]["details"]["retry_after_seconds"]
    assert 40 <= retry_after <= 55
    assert int(cooldown_res.headers["Retry-After"]) == retry_after

    retrain_res = client.post(
        "/api/v1/admin/ml/retrain",
        json={"sync_before_retrain": False},
        headers=auth_headers(admin),
    )
    assert retrain_res.status_code == status.HTTP_202_ACCEPTED
    assert retrain_res.json()["job_type"] == "RETRAIN_MODELS"
    assert retrain_res.json()["sync_before_retrain"] is False
    assert retrain_res.json()["modal_call_id"] == "fc-retrain-456"
    mock_retrain.assert_awaited_once_with(retrain_res.json()["id"], sync_before_retrain=False)

    # Finish retrain so we can test cooldown=0 disables SYNC cooldown
    ml_job_repo.transition_to_terminal(
        db_session,
        uuid.UUID(retrain_res.json()["id"]),
        target_status="SUCCEEDED",
        step="SUCCEEDED",
        step_label="Hoàn tất thành công.",
        progress_pct=100,
        finished_at=finished_at,
        updated_at=finished_at,
    )
    monkeypatch.setattr(settings, "ML_SYNC_COOLDOWN_SECONDS", 0)
    retry_res = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert retry_res.status_code == status.HTTP_202_ACCEPTED


def test_trigger_compensation_releases_lock_on_upstream_error(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.ml_job import MlJob

    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", "valid-admin-key")
    monkeypatch.setattr(settings, "ML_SYNC_COOLDOWN_SECONDS", 0)
    monkeypatch.setattr(
        model_client,
        "check_health",
        AsyncMock(return_value=_sample_health_payload()),
    )
    monkeypatch.setattr(
        model_client,
        "trigger_sync",
        AsyncMock(side_effect=ExternalServiceUnavailableError("Modal unreachable")),
    )
    # Probe returns 404 confirming Model never accepted the job -> compensate to FAILED
    monkeypatch.setattr(
        model_client,
        "get_admin_job_status",
        AsyncMock(side_effect=EntityNotFoundError("Not accepted")),
    )

    fail_res = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert fail_res.status_code == status.HTTP_503_SERVICE_UNAVAILABLE

    jobs = db_session.query(MlJob).all()
    assert len(jobs) == 1
    assert jobs[0].status == "FAILED"
    assert jobs[0].finished_at is not None
    assert "Modal unreachable" in (jobs[0].error_message or "")

    # Lock must be released so the next trigger succeeds immediately
    monkeypatch.setattr(
        model_client,
        "trigger_sync",
        AsyncMock(return_value={"modal_call_id": "fc-recovered"}),
    )
    ok_res = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert ok_res.status_code == status.HTTP_202_ACCEPTED
    assert ok_res.json()["modal_call_id"] == "fc-recovered"


def test_trigger_ambiguous_timeout_rescues_accepted_remote_job(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If trigger_* times out after Model already spawned the worker, keep job active instead of failing."""
    from app.models.ml_job import MlJob

    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", "valid-admin-key")
    monkeypatch.setattr(settings, "ML_SYNC_COOLDOWN_SECONDS", 0)
    monkeypatch.setattr(model_client, "check_health", AsyncMock(return_value=_sample_health_payload()))
    monkeypatch.setattr(
        model_client,
        "trigger_sync",
        AsyncMock(side_effect=ExternalServiceUnavailableError("Read timeout after dispatch")),
    )
    monkeypatch.setattr(
        model_client,
        "get_admin_job_status",
        AsyncMock(
            return_value={
                "status": "RUNNING",
                "step": "SYNCING_DATA",
                "step_label": "Đang đồng bộ dữ liệu từ Neon DB...",
                "progress_pct": 25,
                "modal_call_id": "fc-accepted-before-timeout",
            }
        ),
    )

    res = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert res.status_code == status.HTTP_202_ACCEPTED
    body = res.json()
    assert body["status"] == "RUNNING"
    assert body["modal_call_id"] == "fc-accepted-before-timeout"
    assert db_session.query(MlJob).filter_by(id=uuid.UUID(body["id"])).one().status == "RUNNING"


def test_trigger_compensation_on_upstream_409_and_502_auth_error(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.ml_job import MlJob

    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", "valid-admin-key")
    monkeypatch.setattr(settings, "ML_SYNC_COOLDOWN_SECONDS", 0)
    monkeypatch.setattr(model_client, "check_health", AsyncMock(return_value=_sample_health_payload()))

    monkeypatch.setattr(
        model_client,
        "trigger_sync",
        AsyncMock(side_effect=AppException("Already active upstream", status_code=409, error_code="ML_JOB_CONFLICT")),
    )
    r409 = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert r409.status_code == status.HTTP_409_CONFLICT
    assert db_session.query(MlJob).filter_by(status="FAILED").count() == 1

    monkeypatch.setattr(
        model_client,
        "trigger_sync",
        AsyncMock(
            side_effect=AppException(
                "Model Service internal admin authentication failed.",
                status_code=502,
                error_code="UPSTREAM_MODEL_AUTH_ERROR",
            )
        ),
    )
    r502 = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert r502.status_code == status.HTTP_502_BAD_GATEWAY
    assert r502.json()["error"]["code"] == "UPSTREAM_MODEL_AUTH_ERROR"
    assert db_session.query(MlJob).filter_by(status="FAILED").count() == 2


def test_trigger_db_unique_conflict_maps_to_409(
    client: TestClient,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.repositories.ml_job import ml_job_repo

    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", "valid-admin-key")
    monkeypatch.setattr(
        model_client,
        "check_health",
        AsyncMock(return_value=_sample_health_payload()),
    )

    def _raise_integrity(*args, **kwargs):
        raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed: uq_ml_jobs_single_active"))

    monkeypatch.setattr(ml_job_repo, "create_pending", _raise_integrity)
    res = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert res.status_code == status.HTTP_409_CONFLICT
    assert res.json()["error"]["code"] == "ML_JOB_CONFLICT"


def test_trigger_fails_fast_503_when_admin_key_unset_without_inserting_row(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.ml_job import MlJob

    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", None)

    res = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert res.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert db_session.query(MlJob).count() == 0


def test_lazy_sync_triggers_reload_once_and_ignores_reload_error(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.repositories.ml_job import ml_job_repo

    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", "valid-admin-key")

    # Case 1: SYNC_DATA -> reload scope="data"; reload failure must NOT revert SUCCEEDED
    sync_id = uuid.uuid4()
    ml_job_repo.create_pending(db_session, job_id=sync_id, job_type="SYNC_DATA", triggered_by=admin.id)
    now_iso = datetime.now(timezone.utc).isoformat()
    monkeypatch.setattr(
        model_client,
        "get_admin_job_status",
        AsyncMock(
            return_value={
                "status": "SUCCEEDED",
                "step": "SUCCEEDED",
                "step_label": "Hoàn tất thành công.",
                "progress_pct": 100,
                "started_at": now_iso,
                "updated_at": now_iso,
                "finished_at": now_iso,
                "data_stats": {"course_records": 401234, "student_snapshots": 76123},
                "metrics_after": None,
                "error_message": None,
            }
        ),
    )
    mock_reload = AsyncMock(side_effect=ExternalServiceUnavailableError("Short timeout"))
    monkeypatch.setattr(model_client, "trigger_reload", mock_reload)
    monkeypatch.setattr(
        model_client,
        "check_health",
        AsyncMock(return_value=_sample_health_payload()),
    )

    poll_1 = client.get(f"/api/v1/admin/ml/jobs/{sync_id}", headers=auth_headers(admin))
    assert poll_1.status_code == status.HTTP_200_OK
    assert poll_1.json()["status"] == "SUCCEEDED"
    assert poll_1.json()["data_stats"] == {"course_records": 401234, "student_snapshots": 76123}
    # When trigger_reload fails, do NOT save stale pre-reload /health counts
    assert poll_1.json()["metrics_after"] == {
        "data_stats": {"course_records": 401234, "student_snapshots": 76123}
    }
    mock_reload.assert_awaited_once_with(scope="data", force=False)

    # Second poll must NOT trigger reload again
    poll_2 = client.get(f"/api/v1/admin/ml/jobs/{sync_id}", headers=auth_headers(admin))
    assert poll_2.status_code == status.HTTP_200_OK
    assert mock_reload.await_count == 1

    # Case 2: RETRAIN_MODELS -> reload scope="all" & preserves tier1/tier2 metrics_after
    retrain_id = uuid.uuid4()
    ml_job_repo.create_pending(
        db_session,
        job_id=retrain_id,
        job_type="RETRAIN_MODELS",
        triggered_by=admin.id,
        sync_before_retrain=True,
    )
    retrain_metrics = {
        "tier1": {"roc_auc": 0.985, "average_precision": 0.924, "f1": 0.831, "score10_mae": 0.51},
        "tier2": {"dropout_roc_auc": 0.968, "interval_80_coverage": 0.805, "overload_pct_inverse_increase": 0.0},
    }
    monkeypatch.setattr(
        model_client,
        "get_admin_job_status",
        AsyncMock(
            return_value={
                "status": "SUCCEEDED",
                "step": "SUCCEEDED",
                "step_label": "Hoàn tất thành công.",
                "progress_pct": 100,
                "finished_at": now_iso,
                "updated_at": now_iso,
                "data_stats": {"course_records": 401500, "student_snapshots": 76200},
                "metrics_after": retrain_metrics,
                "error_message": None,
            }
        ),
    )
    mock_reload_all = AsyncMock(return_value={"reloaded": True})
    monkeypatch.setattr(model_client, "trigger_reload", mock_reload_all)

    r_poll = client.get(f"/api/v1/admin/ml/jobs/{retrain_id}", headers=auth_headers(admin))
    assert r_poll.status_code == status.HTTP_200_OK
    assert r_poll.json()["status"] == "SUCCEEDED"
    assert r_poll.json()["metrics_after"] == retrain_metrics
    mock_reload_all.assert_awaited_once_with(scope="all", force=False)


def test_stale_recovery_rescues_remote_succeeded_and_fails_stuck_job(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.repositories.ml_job import ml_job_repo

    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", "valid-admin-key")
    monkeypatch.setattr(settings, "ML_SYNC_COOLDOWN_SECONDS", 0)
    monkeypatch.setattr(settings, "ML_JOB_STALE_TIMEOUT_SECONDS", 1200)
    monkeypatch.setattr(
        model_client,
        "check_health",
        AsyncMock(return_value=_sample_health_payload()),
    )
    monkeypatch.setattr(
        model_client,
        "trigger_sync",
        AsyncMock(return_value={"modal_call_id": "fc-new"}),
    )
    mock_reload = AsyncMock(return_value={"reloaded": True})
    monkeypatch.setattr(model_client, "trigger_reload", mock_reload)

    # Case A: stale job actually SUCCEEDED remotely -> rescue instead of failing
    stale_a = uuid.uuid4()
    ml_job_repo.create_pending(db_session, job_id=stale_a, job_type="SYNC_DATA", triggered_by=admin.id)
    old_ts = datetime.now(timezone.utc) - timedelta(seconds=1205)
    ml_job_repo.update_progress(
        db_session,
        stale_a,
        status="RUNNING",
        step="SYNCING_DATA",
        step_label="Old",
        progress_pct=25,
        started_at=old_ts,
        updated_at=old_ts,
    )
    monkeypatch.setattr(
        model_client,
        "get_admin_job_status",
        AsyncMock(
            return_value={
                "status": "SUCCEEDED",
                "step": "SUCCEEDED",
                "step_label": "Hoàn tất thành công.",
                "progress_pct": 100,
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        ),
    )

    res_a = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert res_a.status_code == status.HTTP_202_ACCEPTED
    assert ml_job_repo.get_by_id(db_session, stale_a).status == "SUCCEEDED"
    mock_reload.assert_awaited_once_with(scope="data", force=False)

    # Case B: newly active job goes stale & remote still RUNNING -> mark FAILED and allow next job
    job_b = uuid.UUID(res_a.json()["id"])
    ml_job_repo.update_progress(
        db_session,
        job_b,
        status="RUNNING",
        step="SYNCING_DATA",
        step_label="Stuck",
        progress_pct=25,
        started_at=old_ts,
        updated_at=old_ts,
    )
    monkeypatch.setattr(
        model_client,
        "get_admin_job_status",
        AsyncMock(
            return_value={
                "status": "RUNNING",
                "step": "SYNCING_DATA",
                "step_label": "Still running",
                "progress_pct": 25,
            }
        ),
    )
    res_b = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert res_b.status_code == status.HTTP_202_ACCEPTED
    failed_b = ml_job_repo.get_by_id(db_session, job_b)
    assert failed_b is not None
    assert failed_b.status == "FAILED"
    assert "20 phút" in (failed_b.error_message or "")

    # Case C: stale job + unreachable Model Service -> mark FAILED and allow next job
    job_c = uuid.UUID(res_b.json()["id"])
    ml_job_repo.update_progress(
        db_session,
        job_c,
        status="RUNNING",
        step="SYNCING_DATA",
        step_label="Unreachable",
        progress_pct=25,
        started_at=old_ts,
        updated_at=old_ts,
    )
    monkeypatch.setattr(
        model_client,
        "get_admin_job_status",
        AsyncMock(side_effect=ExternalServiceUnavailableError("Timeout")),
    )
    res_c = client.post("/api/v1/admin/ml/sync", headers=auth_headers(admin))
    assert res_c.status_code == status.HTTP_202_ACCEPTED
    failed_c = ml_job_repo.get_by_id(db_session, job_c)
    assert failed_c is not None
    assert failed_c.status == "FAILED"
    assert "20 phút" in (failed_c.error_message or "")


def test_poll_transient_error_preserves_job_while_404_fails_it(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.repositories.ml_job import ml_job_repo

    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", "valid-admin-key")
    job_id = uuid.uuid4()
    ml_job_repo.create_pending(db_session, job_id=job_id, job_type="SYNC_DATA", triggered_by=admin.id)
    now = datetime.now(timezone.utc)
    ml_job_repo.update_progress(
        db_session,
        job_id,
        status="RUNNING",
        step="SYNCING_DATA",
        step_label="Đang đồng bộ dữ liệu từ Neon DB...",
        progress_pct=25,
        started_at=now,
        updated_at=now,
    )

    # Transient 503 before stale timeout -> leave job RUNNING
    monkeypatch.setattr(
        model_client,
        "get_admin_job_status",
        AsyncMock(side_effect=ExternalServiceUnavailableError("Cold start")),
    )
    res_503 = client.get(f"/api/v1/admin/ml/jobs/{job_id}", headers=auth_headers(admin))
    assert res_503.status_code == status.HTTP_200_OK
    assert res_503.json()["status"] == "RUNNING"

    # 404 from Model -> job record lost -> mark FAILED and free lock
    monkeypatch.setattr(
        model_client,
        "get_admin_job_status",
        AsyncMock(side_effect=EntityNotFoundError("Not found")),
    )
    res_404 = client.get(f"/api/v1/admin/ml/jobs/{job_id}", headers=auth_headers(admin))
    assert res_404.status_code == status.HTTP_200_OK
    assert res_404.json()["status"] == "FAILED"
    assert ml_job_repo.get_active_job(db_session) is None


def test_list_jobs_pagination_and_invalid_uuid_422_unknown_404(
    client: TestClient,
    seeded_entities: dict[str, object],
) -> None:
    admin = seeded_entities["admin_user"]
    assert client.get("/api/v1/admin/ml/jobs?limit=51", headers=auth_headers(admin)).status_code == 422
    assert client.get("/api/v1/admin/ml/jobs/not-a-uuid", headers=auth_headers(admin)).status_code == 422
    assert client.get(f"/api/v1/admin/ml/jobs/{uuid.uuid4()}", headers=auth_headers(admin)).status_code == 404

    ok = client.get("/api/v1/admin/ml/jobs?limit=10&offset=0", headers=auth_headers(admin))
    assert ok.status_code == status.HTTP_200_OK
    assert ok.json() == {"items": [], "total": 0}


def test_status_lazy_syncs_active_job_remote_failed_and_jobs_history(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.repositories.ml_job import ml_job_repo

    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", "valid-admin-key")
    monkeypatch.setattr(model_client, "check_health", AsyncMock(return_value=_sample_health_payload()))

    active_id = uuid.uuid4()
    ml_job_repo.create_pending(db_session, job_id=active_id, job_type="RETRAIN_MODELS", triggered_by=admin.id)
    monkeypatch.setattr(
        model_client,
        "get_admin_job_status",
        AsyncMock(
            return_value={
                "status": "RUNNING",
                "step": "TRAINING_TIER1",
                "step_label": "Đang huấn luyện mô hình Tầng 1 (XGBoost)...",
                "progress_pct": 45,
            }
        ),
    )

    st_res = client.get("/api/v1/admin/ml/status", headers=auth_headers(admin))
    assert st_res.status_code == status.HTTP_200_OK
    assert st_res.json()["active_job"]["id"] == str(active_id)
    assert st_res.json()["active_job"]["status"] == "RUNNING"
    assert st_res.json()["active_job"]["progress_pct"] == 45

    monkeypatch.setattr(
        model_client,
        "get_admin_job_status",
        AsyncMock(
            return_value={
                "status": "FAILED",
                "step": "VALIDATING",
                "step_label": "Tiến trình thất bại.",
                "progress_pct": 88,
                "error_message": "Quality Gate failed: ROC-AUC too low",
            }
        ),
    )
    poll_fail = client.get(f"/api/v1/admin/ml/jobs/{active_id}", headers=auth_headers(admin))
    assert poll_fail.status_code == status.HTTP_200_OK
    assert poll_fail.json()["status"] == "FAILED"
    assert "Quality Gate failed" in poll_fail.json()["error_message"]

    history = client.get("/api/v1/admin/ml/jobs?limit=10&offset=0", headers=auth_headers(admin))
    assert history.status_code == status.HTTP_200_OK
    assert history.json()["total"] == 1
    assert history.json()["items"][0]["id"] == str(active_id)
    assert history.json()["items"][0]["triggered_by_name"] == admin.name


def test_settings_admin_key_normalization_and_production_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from app.core.config import Settings

    s_blank = Settings(
        ENVIRONMENT="production",
        SECRET_KEY="a" * 64,
        MODEL_SERVICE_ADMIN_KEY="   ",
    )
    assert s_blank.MODEL_SERVICE_ADMIN_KEY is None
    with caplog.at_level(logging.WARNING):
        s_blank.validate_security()
    assert "MODEL_SERVICE_ADMIN_KEY is not configured" in caplog.text


@pytest.mark.anyio
async def test_admin_client_scales_timeouts_with_health_and_service_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", "secret-key")
    monkeypatch.setattr(settings, "MODEL_SERVICE_HEALTH_TIMEOUT_SECONDS", 30.0)
    monkeypatch.setattr(settings, "MODEL_SERVICE_TIMEOUT_SECONDS", 60.0)
    client = ModelServiceClient(base_url="http://model.test")

    timeouts: list[float] = []

    async def _fake_request(method: str, url: str, **kwargs):
        timeouts.append(kwargs["timeout"])
        return httpx.Response(200, json={"ok": True}, request=httpx.Request(method, url))

    mock_http = AsyncMock()
    mock_http.request = AsyncMock(side_effect=_fake_request)
    monkeypatch.setattr(client, "_get_client", lambda: mock_http)

    await client.trigger_sync("job-1")
    await client.trigger_retrain("job-1")
    await client.get_admin_job_status("job-1")
    await client.trigger_reload(scope="all")

    assert timeouts == [30.0, 30.0, 30.0, 60.0]


def test_retrain_empty_body_defaults_sync_true_and_metrics_before_has_normalized_tiers(
    client: TestClient,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", "valid-admin-key")
    monkeypatch.setattr(settings, "ML_RETRAIN_COOLDOWN_SECONDS", 0)
    monkeypatch.setattr(model_client, "check_health", AsyncMock(return_value=_sample_health_payload()))
    mock_retrain = AsyncMock(return_value={"modal_call_id": "fc-empty-body"})
    monkeypatch.setattr(model_client, "trigger_retrain", mock_retrain)

    # POST without JSON body must succeed with default sync_before_retrain=True
    res = client.post("/api/v1/admin/ml/retrain", headers=auth_headers(admin))
    assert res.status_code == status.HTTP_202_ACCEPTED
    body = res.json()
    assert body["sync_before_retrain"] is True
    mock_retrain.assert_awaited_once_with(body["id"], sync_before_retrain=True)

    # metrics_before preserves raw /health keys AND adds normalized tier1/tier2 for Before->After UI diff
    mb = body["metrics_before"]
    assert mb["total_records_cached"] == 394788
    assert mb["tier1"]["roc_auc"] == 0.9835
    assert mb["tier1"]["average_precision"] == 0.9207
    assert mb["tier1"]["f1"] == 0.827
    assert mb["tier1"]["calibrated_threshold"] == 0.403846
    assert mb["tier2"]["dropout_roc_auc"] == 0.9653
    assert mb["tier2"]["interval_80_coverage"] == 0.802


def test_cors_exposes_retry_after_header_on_cooldown_429(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.repositories.ml_job import ml_job_repo

    admin = seeded_entities["admin_user"]
    monkeypatch.setattr(settings, "MODEL_SERVICE_ADMIN_KEY", "valid-admin-key")
    monkeypatch.setattr(settings, "ML_SYNC_COOLDOWN_SECONDS", 60)

    jid = uuid.uuid4()
    now = datetime.now(timezone.utc)
    ml_job_repo.create_pending(db_session, job_id=jid, job_type="SYNC_DATA", triggered_by=admin.id)
    ml_job_repo.transition_to_terminal(
        db_session,
        jid,
        target_status="SUCCEEDED",
        step="SUCCEEDED",
        step_label="Hoàn tất thành công.",
        progress_pct=100,
        finished_at=now - timedelta(seconds=5),
        updated_at=now - timedelta(seconds=5),
    )

    headers = {**auth_headers(admin), "Origin": "http://localhost:5173"}
    res = client.post("/api/v1/admin/ml/sync", headers=headers)
    assert res.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert "Retry-After" in res.headers.get("access-control-expose-headers", "")
    assert int(res.headers["Retry-After"]) >= 50
