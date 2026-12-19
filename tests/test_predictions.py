"""Tests for AI prediction endpoints, counterfactuals, Gemini advise-ai, DB enrichment, RBAC, and 503 handling."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException, status
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import Settings, settings
from app.core.rate_limit import ai_force_refresh_limiter
from app.models.course import Course
from app.models.enrollment import Enrollment
from app.models.semester import Semester
from app.repositories import ai_advice_cache_repo
from app.services.ai_advisor import key_rotator
from app.services.model_client import ModelServiceClient, model_client
from tests.conftest import auth_headers


def test_student_prediction_enrichment_and_ownership(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student_user = seeded_entities["student_user"]
    other_student_user = seeded_entities["other_student_user"]
    academic_class = seeded_entities["academic_class"]

    db_session.add(
        Enrollment(
            student_id=student_user.user_code,
            class_id=academic_class.class_id,
            course_code="CO2017",
            semester_code="HK261",
            status="enrolled",
        )
    )
    db_session.commit()

    mock_payload = {
        "student_id": student_user.user_code,
        "semester_code": "HK261",
        "total_courses": 1,
        "at_risk_count": 0,
        "predicted_semester_gpa4": 3.0,
        "courses": [
            {
                "course_code": "CO2017",
                "semester_code": "HK261",
                "record_status": None,
                "fail_probability": 0.12,
                "predicted_course_fail": 0,
                "is_at_risk": False,
                "risk_level": "LOW",
                "predicted_score10": 7.5,
                "predicted_gpa4": 3.0,
                "current_marks": {"quiz": 7.0, "lab": None, "btl": None, "giua_ky": 7.5},
                "top_shap_factors": [],
            }
        ],
    }
    monkeypatch.setattr(model_client, "predict_student", AsyncMock(return_value=mock_payload))

    # Student can access own prediction and receives enriched course + lecturer fields
    res = client.get(
        f"/api/v1/predictions/students/{student_user.user_code}",
        headers=auth_headers(student_user),
    )
    assert res.status_code == status.HTTP_200_OK
    course_item = res.json()["courses"][0]
    assert course_item["course_name"] == "He dieu hanh"
    assert course_item["credits"] == 3
    assert course_item["class_id"] == "HK261_CO2017_L01"
    assert course_item["lecturer_name"] == "TS. Nguyen Van B"

    # Student CANNOT access another student's predictions
    forbidden = client.get(
        f"/api/v1/predictions/students/{student_user.user_code}",
        headers=auth_headers(other_student_user),
    )
    assert forbidden.status_code == status.HTTP_403_FORBIDDEN


def test_class_prediction_rbac_and_enrichment(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lecturer_user = seeded_entities["lecturer_user"]
    other_lecturer_user = seeded_entities["other_lecturer_user"]
    student_user = seeded_entities["student_user"]
    academic_class = seeded_entities["academic_class"]

    db_session.add(
        Enrollment(
            student_id=student_user.user_code,
            class_id=academic_class.class_id,
            course_code="CO2017",
            semester_code="HK261",
        )
    )
    db_session.commit()

    mock_class_payload = {
        "class_id": academic_class.class_id,
        "course_code": "CO2017",
        "semester_code": "HK261",
        "inference_time_ms": 42.5,
        "analytics": {
            "total_students": 1,
            "high_risk_count": 0,
            "medium_risk_count": 0,
            "low_risk_count": 1,
            "high_risk_rate": 0.0,
            "average_predicted_score10": 7.5,
            "average_predicted_gpa4": 3.0,
            "grade_distribution": {"A": 0, "B+": 0, "B": 1, "C+": 0, "C": 0, "D+": 0, "D": 0, "F": 0},
            "top_class_risk_factors": [],
        },
        "students": [
            {
                "student_id": student_user.user_code,
                "fail_probability": 0.05,
                "predicted_course_fail": 0,
                "is_at_risk": False,
                "risk_level": "LOW",
                "predicted_score10": 7.5,
                "predicted_gpa4": 3.0,
                "predicted_letter_grade": "B",
                "current_marks": {"quiz": None, "lab": None, "btl": None, "giua_ky": 7.5},
                "top_shap_factors": [],
            }
        ],
    }
    monkeypatch.setattr(model_client, "predict_class", AsyncMock(return_value=mock_class_payload))

    # Assigned lecturer succeeds with enriched names
    res = client.get(
        f"/api/v1/predictions/classes/{academic_class.class_id}",
        headers=auth_headers(lecturer_user),
    )
    assert res.status_code == status.HTTP_200_OK
    body = res.json()
    assert body["course_name"] == "He dieu hanh"
    assert body["lecturer_name"] == "TS. Nguyen Van B"
    assert body["students"][0]["student_name"] == "Le Minh A"

    # Another lecturer who does NOT teach the class gets 403
    other_res = client.get(
        f"/api/v1/predictions/classes/{academic_class.class_id}",
        headers=auth_headers(other_lecturer_user),
    )
    assert other_res.status_code == status.HTTP_403_FORBIDDEN

    # Student gets 403
    stu_res = client.get(
        f"/api/v1/predictions/classes/{academic_class.class_id}",
        headers=auth_headers(student_user),
    )
    assert stu_res.status_code == status.HTTP_403_FORBIDDEN


def test_model_health_propagates_503_when_upstream_unavailable(
    client: TestClient,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fail_health():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI Model Service is currently unavailable.",
        )

    monkeypatch.setattr(model_client, "check_health", _fail_health)
    res = client.get(
        "/api/v1/predictions/health",
        headers=auth_headers(seeded_entities["admin_user"]),
    )
    assert res.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


def _sample_counterfactual_payload(student_id: str) -> dict[str, object]:
    return {
        "student_id": student_id,
        "course_code": "CO2017",
        "semester_code": "HK261",
        "target_goal": "GRADE_B",
        "already_at_target": False,
        "is_feasible": True,
        "editable_components": ["lab", "btl"],
        "inference_time_ms": 61.4,
        "baseline": {
            "fail_probability": 0.62,
            "is_calibrated": True,
            "predicted_course_fail": 0,
            "is_at_risk": False,
            "risk_level": "MEDIUM",
            "predicted_score10": 5.6,
            "predicted_gpa4": 1.5,
            "predicted_letter_grade": "C",
            "current_marks": {"quiz": None, "lab": 3.2, "btl": None, "giua_ky": None},
            "weights": {"quiz": 0.0, "lab": 0.2, "btl": 0.2, "giua_ky": 0.0, "cuoi_ky": 0.6},
        },
        "plans": [
            {
                "plan_id": "cf_1",
                "title": "Cai thien Thuc hanh / Lab",
                "changes": {"lab": 7.2, "cuoi_ky_min": 6.9},
                "projected_fail_probability": 0.02,
                "projected_score10": 7.13,
                "projected_letter_grade": "B",
                "effort_score": 4.0,
                "is_feasible": True,
            }
        ],
        "final_exam_targets": {
            "pass_score": 3.7,
            "grade_c_score": 6.2,
            "grade_b_score": 8.7,
            "grade_a_score": None,
            "is_pass_feasible": True,
            "used_exact_marks": False,
            "final_exam_weight": 0.6,
        },
        "recommendations": [
            {
                "scenario_code": "EARLY_WEAK_START_RECOVERABLE",
                "category": "RECOVERY",
                "priority": "MEDIUM",
                "title": "Con don bay lon o cac cot diem sap toi",
                "message": "Ban can dat lab 7.2 va cuoi ky toi thieu 6.9.",
                "targets": {"lab": 7.2, "cuoi_ky_min": 6.9},
                "linked_shap_features": ["lab", "btl"],
                "can_withdraw_hint": True,
            }
        ],
        "top_shap_factors": [
            {
                "feature": "lab",
                "shap_value": 2.17,
                "impact": "INCREASE_RISK",
                "description": "Diem thuc hanh (3.2) lam tang nguy co rot mon",
            }
        ],
    }


def test_counterfactual_rbac_enrichment_and_withdraw_deadline_guard(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student_user = seeded_entities["student_user"]
    other_student_user = seeded_entities["other_student_user"]
    academic_class = seeded_entities["academic_class"]

    db_session.add(
        Enrollment(
            student_id=student_user.user_code,
            class_id=academic_class.class_id,
            course_code="CO2017",
            semester_code="HK261",
            status="enrolled",
        )
    )
    db_session.commit()

    monkeypatch.setattr(
        model_client,
        "predict_course_counterfactual",
        AsyncMock(return_value=_sample_counterfactual_payload(student_user.user_code)),
    )

    # 1. RBAC: Student A cannot request counterfactual for Student B
    forbidden = client.post(
        "/api/v1/predictions/course/counterfactual",
        json={
            "student_id": other_student_user.user_code,
            "course_code": "CO2017",
            "target_goal": "GRADE_B",
        },
        headers=auth_headers(student_user),
    )
    assert forbidden.status_code == status.HTTP_403_FORBIDDEN

    # 2. Proxy & Enrichment + withdraw deadline guard (no deadline configured -> forced False)
    res = client.post(
        "/api/v1/predictions/course/counterfactual",
        json={
            "student_id": student_user.user_code,
            "course_code": "CO2017",
            "semester_code": "HK261",
            "target_goal": "GRADE_B",
        },
        headers=auth_headers(student_user),
    )
    assert res.status_code == status.HTTP_200_OK
    body = res.json()
    assert body["course_name"] == "He dieu hanh"
    assert body["credits"] == 3
    assert body["class_id"] == "HK261_CO2017_L01"
    assert body["lecturer_name"] == "TS. Nguyen Van B"
    assert body["plans"][0]["plan_id"] == "cf_1"
    assert body["recommendations"][0]["can_withdraw_hint"] is False

    # 3. Future withdraw_deadline on active semester preserves can_withdraw_hint=True
    semester = seeded_entities["semester"]
    semester.withdraw_deadline = datetime.now(timezone.utc) + timedelta(days=7)
    db_session.commit()

    monkeypatch.setattr(
        model_client,
        "predict_course_counterfactual",
        AsyncMock(return_value=_sample_counterfactual_payload(student_user.user_code)),
    )
    res_open = client.post(
        "/api/v1/predictions/course/counterfactual",
        json={
            "student_id": student_user.user_code,
            "course_code": "CO2017",
            "semester_code": "HK261",
            "target_goal": "GRADE_B",
        },
        headers=auth_headers(student_user),
    )
    assert res_open.status_code == status.HTTP_200_OK
    assert res_open.json()["recommendations"][0]["can_withdraw_hint"] is True

    # 4. Expired withdraw_deadline forces can_withdraw_hint=False again
    semester.withdraw_deadline = datetime.now(timezone.utc) - timedelta(days=1)
    db_session.commit()

    monkeypatch.setattr(
        model_client,
        "predict_course_counterfactual",
        AsyncMock(return_value=_sample_counterfactual_payload(student_user.user_code)),
    )
    res_expired = client.post(
        "/api/v1/predictions/course/counterfactual",
        json={
            "student_id": student_user.user_code,
            "course_code": "CO2017",
            "semester_code": "HK261",
            "target_goal": "GRADE_B",
        },
        headers=auth_headers(student_user),
    )
    assert res_expired.status_code == status.HTTP_200_OK
    assert res_expired.json()["recommendations"][0]["can_withdraw_hint"] is False


def test_advise_ai_pii_anonymization_and_cache_hit(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student_user = seeded_entities["student_user"]
    academic_class = seeded_entities["academic_class"]

    db_session.add(
        Enrollment(
            student_id=student_user.user_code,
            class_id=academic_class.class_id,
            course_code="CO2017",
            semester_code="HK261",
            status="enrolled",
        )
    )
    db_session.commit()

    monkeypatch.setattr(
        model_client,
        "predict_course_counterfactual",
        AsyncMock(return_value=_sample_counterfactual_payload(student_user.user_code)),
    )
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")

    captured_requests: list[dict[str, object]] = []

    async def _fake_httpx_post(self, url, json=None, headers=None, **kwargs):
        captured_requests.append({"url": str(url), "json": json, "headers": headers})
        return httpx.Response(
            status_code=200,
            json={
                "id": "v1_test_interaction",
                "status": "completed",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "text",
                                "text": "- Tập trung nâng điểm **lab** lên **7.2**.\n- Ôn thi cuối kỳ đạt ít nhất **6.9**.",
                            }
                        ],
                    }
                ],
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", _fake_httpx_post)

    # First call -> invokes Gemini Interactions API and caches result
    res1 = client.post(
        "/api/v1/predictions/course/advise-ai",
        json={
            "student_id": student_user.user_code,
            "course_code": "CO2017",
            "semester_code": "HK261",
            "target_goal": "GRADE_B",
        },
        headers=auth_headers(student_user),
    )
    assert res1.status_code == status.HTTP_200_OK
    data1 = res1.json()
    assert data1["source"] == "gemini"
    assert data1["cached_at"] is not None
    assert "7.2" in data1["advice_markdown"]
    assert len(captured_requests) == 1
    assert captured_requests[0]["url"].endswith("/v1beta/interactions")
    sent_json = captured_requests[0]["json"]
    assert sent_json["generation_config"]["thinking_level"] == settings.GEMINI_THINKING_LEVEL
    assert "temperature" not in sent_json["generation_config"]
    assert "top_p" not in sent_json["generation_config"]
    assert "top_k" not in sent_json["generation_config"]

    # Verify PII is strictly absent from payload sent to Gemini
    serialized_sent = json.dumps(sent_json, ensure_ascii=False)
    assert student_user.user_code not in serialized_sent
    assert student_user.name not in serialized_sent
    assert student_user.email not in serialized_sent

    # Second call with identical state -> cache hit, no extra Gemini call
    res2 = client.post(
        "/api/v1/predictions/course/advise-ai",
        json={
            "student_id": student_user.user_code,
            "course_code": "CO2017",
            "semester_code": "HK261",
            "target_goal": "GRADE_B",
        },
        headers=auth_headers(student_user),
    )
    assert res2.status_code == status.HTTP_200_OK
    data2 = res2.json()
    assert data2["source"] == "cache"
    assert data2["advice_markdown"] == data1["advice_markdown"]
    assert len(captured_requests) == 1


def test_advise_ai_resilience_fallback_on_429_and_timeout(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student_user = seeded_entities["student_user"]
    academic_class = seeded_entities["academic_class"]

    db_session.add(
        Enrollment(
            student_id=student_user.user_code,
            class_id=academic_class.class_id,
            course_code="CO2017",
            semester_code="HK261",
            status="enrolled",
        )
    )
    db_session.commit()

    monkeypatch.setattr(
        model_client,
        "predict_course_counterfactual",
        AsyncMock(return_value=_sample_counterfactual_payload(student_user.user_code)),
    )
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")

    async def _rate_limited_post(self, url, json=None, headers=None, **kwargs):
        return httpx.Response(status_code=429, json={"error": {"message": "Quota exceeded"}})

    monkeypatch.setattr(httpx.AsyncClient, "post", _rate_limited_post)
    res_429 = client.post(
        "/api/v1/predictions/course/advise-ai",
        json={
            "student_id": student_user.user_code,
            "course_code": "CO2017",
            "target_goal": "GRADE_B",
            "force_refresh": True,
        },
        headers=auth_headers(student_user),
    )
    assert res_429.status_code == status.HTTP_200_OK
    assert res_429.json()["source"] == "fallback"
    assert "3.7/10" in res_429.json()["advice_markdown"]

    async def _timeout_post(self, url, json=None, headers=None, **kwargs):
        raise httpx.ReadTimeout("Request timed out")

    monkeypatch.setattr(httpx.AsyncClient, "post", _timeout_post)
    res_timeout = client.post(
        "/api/v1/predictions/course/advise-ai",
        json={
            "student_id": student_user.user_code,
            "course_code": "CO2017",
            "target_goal": "GRADE_B",
            "force_refresh": True,
        },
        headers=auth_headers(student_user),
    )
    assert res_timeout.status_code == status.HTTP_200_OK
    assert res_timeout.json()["source"] == "fallback"


def test_advise_ai_round_robin_key_rotation_and_429_failover(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student_user = seeded_entities["student_user"]
    academic_class = seeded_entities["academic_class"]

    db_session.add(
        Enrollment(
            student_id=student_user.user_code,
            class_id=academic_class.class_id,
            course_code="CO2017",
            semester_code="HK261",
            status="enrolled",
        )
    )
    db_session.commit()

    monkeypatch.setattr(
        model_client,
        "predict_course_counterfactual",
        AsyncMock(return_value=_sample_counterfactual_payload(student_user.user_code)),
    )
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "key-1, key-2, key-3, key-1")
    monkeypatch.setattr(ai_force_refresh_limiter, "max_requests", 20)
    key_rotator.reset()

    used_keys: list[str] = []

    async def _success_post(self, url, json=None, headers=None, **kwargs):
        used_keys.append(headers["x-goog-api-key"])
        return httpx.Response(
            status_code=200,
            json={
                "steps": [
                    {"type": "model_output", "content": [{"type": "text", "text": "- Lời khuyên test."}]}
                ]
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", _success_post)

    # 4 consecutive force_refresh calls must cycle key-1 -> key-2 -> key-3 -> key-1
    for _ in range(4):
        res = client.post(
            "/api/v1/predictions/course/advise-ai",
            json={
                "student_id": student_user.user_code,
                "course_code": "CO2017",
                "target_goal": "GRADE_B",
                "force_refresh": True,
            },
            headers=auth_headers(student_user),
        )
        assert res.status_code == status.HTTP_200_OK
        assert res.json()["source"] == "gemini"

    assert used_keys == ["key-1", "key-2", "key-3", "key-1"]

    # On next call (starts at key-2), simulate key-2 hitting 429 -> seamlessly fails over to key-3
    failover_attempts: list[str] = []

    async def _failover_post(self, url, json=None, headers=None, **kwargs):
        api_key = headers["x-goog-api-key"]
        failover_attempts.append(api_key)
        if api_key == "key-2":
            return httpx.Response(status_code=429, json={"error": {"message": "Rate limit"}})
        return httpx.Response(
            status_code=200,
            json={
                "steps": [
                    {"type": "model_output", "content": [{"type": "text", "text": "- Failover thành công."}]}
                ]
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", _failover_post)
    res_failover = client.post(
        "/api/v1/predictions/course/advise-ai",
        json={
            "student_id": student_user.user_code,
            "course_code": "CO2017",
            "target_goal": "GRADE_B",
            "force_refresh": True,
        },
        headers=auth_headers(student_user),
    )
    assert res_failover.status_code == status.HTTP_200_OK
    assert res_failover.json()["source"] == "gemini"
    assert failover_attempts == ["key-2", "key-3"]

    # If all 3 keys hit 429, each key is tried once before falling back safely to HTTP 200 fallback
    all_429_attempts: list[str] = []

    async def _all_429_post(self, url, json=None, headers=None, **kwargs):
        all_429_attempts.append(headers["x-goog-api-key"])
        return httpx.Response(status_code=429, json={"error": {"message": "All exhausted"}})

    monkeypatch.setattr(httpx.AsyncClient, "post", _all_429_post)
    res_all_429 = client.post(
        "/api/v1/predictions/course/advise-ai",
        json={
            "student_id": student_user.user_code,
            "course_code": "CO2017",
            "target_goal": "GRADE_B",
            "force_refresh": True,
        },
        headers=auth_headers(student_user),
    )
    assert res_all_429.status_code == status.HTTP_200_OK
    assert res_all_429.json()["source"] == "fallback"
    assert all_429_attempts == ["key-3", "key-1", "key-2"]


def test_ai_advice_cache_upsert_recovers_from_concurrent_integrity_error(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simulate a concurrent insert race on identical input_hash and verify clean recovery."""
    now = datetime.now(timezone.utc)
    expires = now + timedelta(days=7)

    # First writer persists the hash cleanly
    ai_advice_cache_repo.upsert(
        db_session,
        input_hash="race-hash-123",
        student_id="2610001",
        course_code="CO2017",
        semester_code="HK261",
        scenario_code="EARLY_WEAK_START_RECOVERABLE",
        advice_markdown="- Initial concurrent advice",
        model_name="gemini-3.5-flash-lite",
        expires_at=expires,
        now=now,
    )

    # Simulate second concurrent writer whose pre-check saw None before the first committed
    real_get_by_hash = ai_advice_cache_repo.get_by_hash
    calls = {"count": 0}

    def _stale_first_lookup(db: Session, input_hash: str):
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return real_get_by_hash(db, input_hash)

    monkeypatch.setattr(ai_advice_cache_repo, "get_by_hash", _stale_first_lookup)

    recovered = ai_advice_cache_repo.upsert(
        db_session,
        input_hash="race-hash-123",
        student_id="2610001",
        course_code="CO2017",
        semester_code="HK261",
        scenario_code="EARLY_WEAK_START_RECOVERABLE",
        advice_markdown="- Updated after IntegrityError rollback",
        model_name="gemini-3.5-flash-lite",
        expires_at=expires,
        now=now,
    )

    assert calls["count"] == 2
    assert recovered.advice_markdown == "- Updated after IntegrityError rollback"


def test_graduated_student_blocked_on_counterfactual_and_advise_ai(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student_user = seeded_entities["student_user"]
    sem_past = Semester(semester_code="HK252", academic_year="2025-2026", term=2, is_active=False)
    thesis = Course(course_code="CO4337", course_name="Do an Tot nghiep", credits=4)
    db_session.add_all([sem_past, thesis])
    db_session.flush()
    db_session.add(
        Enrollment(
            student_id=student_user.user_code,
            course_code="CO4337",
            semester_code="HK252",
            final_score=9.0,
            gpa_4=4.0,
            letter_grade="A",
            passed=True,
            status="Pass",
        )
    )
    db_session.commit()

    monkeypatch.setattr(
        model_client,
        "predict_course_counterfactual",
        AsyncMock(side_effect=AssertionError("Model service must not be called for graduated student")),
    )

    cf_res = client.post(
        "/api/v1/predictions/course/counterfactual",
        json={"student_id": student_user.user_code, "course_code": "CO2017", "target_goal": "GRADE_B"},
        headers=auth_headers(student_user),
    )
    assert cf_res.status_code == status.HTTP_400_BAD_REQUEST
    assert "CO4337" in cf_res.json()["detail"]

    advise_res = client.post(
        "/api/v1/predictions/course/advise-ai",
        json={"student_id": student_user.user_code, "course_code": "CO2017", "target_goal": "GRADE_B"},
        headers=auth_headers(student_user),
    )
    assert advise_res.status_code == status.HTTP_400_BAD_REQUEST
    assert "CO4337" in advise_res.json()["detail"]


def test_model_client_health_503_and_unexpected_upstream_status_mapped_to_502(
    client: TestClient,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_user = seeded_entities["admin_user"]
    student_user = seeded_entities["student_user"]

    # 1. Model /health returning 503 maps to ExternalServiceUnavailableError (EXTERNAL_SERVICE_UNAVAILABLE)
    req_health = httpx.Request("GET", "http://localhost:8001/health")
    res_503 = httpx.Response(503, json={"detail": "Models warming up"}, request=req_health)
    mock_client_503 = AsyncMock()
    mock_client_503.request = AsyncMock(return_value=res_503)
    monkeypatch.setattr(model_client, "_get_client", lambda: mock_client_503)

    health_res = client.get("/api/v1/predictions/health", headers=auth_headers(admin_user))
    assert health_res.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert health_res.json()["error"]["code"] == "EXTERNAL_SERVICE_UNAVAILABLE"

    # 2. Unexpected upstream 401/500 from serve.py maps to 502 Bad Gateway (never leaks 401 to Frontend)
    req_course = httpx.Request("POST", "http://localhost:8001/predict/course")
    res_401 = httpx.Response(401, json={"detail": "Upstream auth error"}, request=req_course)
    mock_client_401 = AsyncMock()
    mock_client_401.request = AsyncMock(return_value=res_401)
    monkeypatch.setattr(model_client, "_get_client", lambda: mock_client_401)

    course_res = client.post(
        "/api/v1/predictions/course",
        json={"student_id": student_user.user_code, "course_code": "CO2017"},
        headers=auth_headers(student_user),
    )
    assert course_res.status_code == status.HTTP_502_BAD_GATEWAY
    assert course_res.json()["error"]["code"] == "UPSTREAM_MODEL_ERROR"


def test_advise_ai_400_aborts_rotation_empty_200_logs_and_cache_write_failure_safe(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    student_user = seeded_entities["student_user"]
    academic_class = seeded_entities["academic_class"]
    db_session.add(
        Enrollment(
            student_id=student_user.user_code,
            class_id=academic_class.class_id,
            course_code="CO2017",
            semester_code="HK261",
            status="enrolled",
        )
    )
    db_session.commit()

    monkeypatch.setattr(
        model_client,
        "predict_course_counterfactual",
        AsyncMock(return_value=_sample_counterfactual_payload(student_user.user_code)),
    )

    # 1. HTTP 400 Bad Request aborts rotation immediately (does not try remaining 4 keys)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "k1,k2,k3,k4,k5")
    key_rotator.reset()

    attempts_400: list[str] = []

    class _Client400:
        async def post(self, url, json, headers, timeout):
            attempts_400.append(headers["x-goog-api-key"])
            return httpx.Response(400, json={"error": {"message": "Invalid config"}})

    monkeypatch.setattr("app.services.ai_advisor._get_gemini_client", lambda: _Client400())
    res_400 = client.post(
        "/api/v1/predictions/course/advise-ai",
        json={"student_id": student_user.user_code, "course_code": "CO2017", "target_goal": "GRADE_B"},
        headers=auth_headers(student_user),
    )
    assert res_400.status_code == status.HTTP_200_OK
    assert res_400.json()["source"] == "fallback"
    assert "Thực hành / Lab" in res_400.json()["advice_markdown"]
    assert "Cuối kỳ tối thiểu" in res_400.json()["advice_markdown"]
    assert len(attempts_400) == 1

    # 2. HTTP 200 with empty text logs warning and rotates; 5 timeouts cap at MAX_GEMINI_ATTEMPTS_PER_REQUEST (3)
    attempts_timeout: list[str] = []

    class _ClientTimeout:
        async def post(self, url, json, headers, timeout):
            attempts_timeout.append(headers["x-goog-api-key"])
            raise httpx.ReadTimeout("timeout")

    monkeypatch.setattr("app.services.ai_advisor._get_gemini_client", lambda: _ClientTimeout())
    res_timeout = client.post(
        "/api/v1/predictions/course/advise-ai",
        json={
            "student_id": student_user.user_code,
            "course_code": "CO2017",
            "target_goal": "GRADE_B",
            "force_refresh": True,
        },
        headers=auth_headers(student_user),
    )
    assert res_timeout.status_code == status.HTTP_200_OK
    assert res_timeout.json()["source"] == "fallback"
    assert len(attempts_timeout) == 3

    # 3. Empty 200 logs warning, rotates to next key, and DB cache write failure still returns Gemini advice
    caplog.clear()
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "k1,k2")
    key_rotator.reset()

    class _ClientEmptyThenOk:
        def __init__(self) -> None:
            self.calls = 0

        async def post(self, url, json, headers, timeout):
            self.calls += 1
            if self.calls == 1:
                return httpx.Response(200, json={"outputs": []})
            return httpx.Response(
                200,
                json={"outputs": [{"type": "text", "text": "- Lời khuyên trực tiếp từ Gemini."}]},
            )

    monkeypatch.setattr("app.services.ai_advisor._get_gemini_client", lambda: _ClientEmptyThenOk())
    monkeypatch.setattr(
        ai_advice_cache_repo,
        "upsert",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Simulated DB failure")),
    )

    with caplog.at_level("WARNING"):
        res_cache_fail = client.post(
            "/api/v1/predictions/course/advise-ai",
            json={
                "student_id": student_user.user_code,
                "course_code": "CO2017",
                "target_goal": "GRADE_B",
                "force_refresh": True,
            },
            headers=auth_headers(student_user),
        )

    assert res_cache_fail.status_code == status.HTTP_200_OK
    body = res_cache_fail.json()
    assert body["source"] == "gemini"
    assert body["cached_at"] is None
    assert "Gemini" in body["advice_markdown"]
    assert "empty/unparseable text" in caplog.text
    assert "Failed to persist AI advice cache" in caplog.text


def test_model_service_timeouts_read_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MODEL_SERVICE_HEALTH_TIMEOUT_SECONDS", 3.0)
    monkeypatch.setattr(settings, "MODEL_SERVICE_TIMEOUT_SECONDS", 42.0)
    monkeypatch.setattr(settings, "MODEL_SERVICE_CLASS_TIMEOUT_SECONDS", 77.0)

    captured_timeouts: list[tuple[str, float]] = []

    async def _fake_request(self, method, url, json=None, timeout=None, **kwargs):
        captured_timeouts.append((url, timeout))
        return httpx.Response(200, json={"status": "ok"}, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx.AsyncClient, "request", _fake_request)

    async def _run() -> None:
        client = ModelServiceClient("http://test")
        try:
            await client.check_health()
            await client.predict_course("SV001", "CO2017")
            await client.predict_class("L01")
        finally:
            await client.aclose()

    asyncio.run(_run())

    assert captured_timeouts == [
        ("http://test/health", 3.0),
        ("http://test/predict/course", 42.0),
        ("http://test/predict/class", 77.0),
    ]


def test_model_service_timeout_settings_reject_non_positive_values() -> None:
    with pytest.raises(ValidationError):
        Settings(MODEL_SERVICE_TIMEOUT_SECONDS=0)
    with pytest.raises(ValidationError):
        Settings(MODEL_SERVICE_HEALTH_TIMEOUT_SECONDS=-1.0)
    with pytest.raises(ValidationError):
        Settings(MODEL_SERVICE_CLASS_TIMEOUT_SECONDS=0)


def test_prediction_preserves_model_v2_shap_visual_meta_letter_grade_and_overload_scenario(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.ai_advisor import build_anonymized_prompt_payload

    student_user = seeded_entities["student_user"]
    academic_class = seeded_entities["academic_class"]
    db_session.add(
        Enrollment(
            student_id=student_user.user_code,
            class_id=academic_class.class_id,
            course_code="CO2017",
            semester_code="HK261",
            status="enrolled",
        )
    )
    db_session.commit()

    rich_shap = [
        {
            "feature": "giua_ky",
            "shap_value": -1.42,
            "impact": "DECREASE_RISK",
            "description": "Điểm giữa kỳ (7.0) góp phần giảm nguy cơ rớt môn",
            "category": "IN_TERM_MARKS",
            "label": "Điểm giữa kỳ",
            "evidence": "7.0/10",
            "contribution_pct": 100.0,
            "severity": "HIGH",
        },
        {
            "feature": "term_registered_credits",
            "shap_value": 0.91,
            "impact": "INCREASE_RISK",
            "description": "Quá tải học kỳ (đang đăng ký 21 tín chỉ / 7 môn) làm tăng nguy cơ rớt môn",
            "category": "WORKLOAD",
            "label": "Quá tải học kỳ",
            "evidence": "21 tín chỉ / 7 môn",
            "contribution_pct": 62.5,
            "severity": "HIGH",
        },
        {
            "feature": "prereq_min_score10",
            "shap_value": 0.55,
            "impact": "INCREASE_RISK",
            "description": "Hổng kiến thức tiên quyết đặc thù (CO1005: 4.5/10) làm tăng nguy cơ rớt môn",
            "category": "PREREQUISITE",
            "label": "Hổng kiến thức tiên quyết",
            "evidence": "CO1005: 4.5/10",
            "contribution_pct": 37.5,
            "severity": "MEDIUM",
        },
    ]

    mock_course_payload = {
        "course_code": "CO2017",
        "semester_code": "HK261",
        "record_status": None,
        "fail_probability": 0.42,
        "predicted_course_fail": 0,
        "is_at_risk": False,
        "risk_level": "MEDIUM",
        "predicted_score10": 6.8,
        "predicted_gpa4": 2.5,
        "predicted_letter_grade": "C+",
        "current_marks": {"quiz": None, "lab": None, "btl": None, "giua_ky": 7.0},
        "top_shap_factors": rich_shap,
    }
    monkeypatch.setattr(model_client, "predict_course", AsyncMock(return_value=mock_course_payload))

    res = client.post(
        "/api/v1/predictions/course",
        json={"student_id": student_user.user_code, "course_code": "CO2017"},
        headers=auth_headers(student_user),
    )
    assert res.status_code == status.HTTP_200_OK
    body = res.json()
    assert body["predicted_letter_grade"] == "C+"
    assert len(body["top_shap_factors"]) == 3
    workload_factor = body["top_shap_factors"][1]
    assert workload_factor["category"] == "WORKLOAD"
    assert workload_factor["label"] == "Quá tải học kỳ"
    assert workload_factor["evidence"] == "21 tín chỉ / 7 môn"
    assert workload_factor["contribution_pct"] == 62.5
    assert workload_factor["severity"] == "HIGH"

    # Counterfactual with new 14th scenario SEMESTER_OVERLOAD_RISK preserves rich SHAP & enforces withdraw guard
    cf_payload = _sample_counterfactual_payload(student_user.user_code)
    cf_payload["top_shap_factors"] = rich_shap
    cf_payload["recommendations"].append(
        {
            "scenario_code": "SEMESTER_OVERLOAD_RISK",
            "category": "WARNING",
            "priority": "HIGH",
            "title": "Cảnh báo quá tải học kỳ (21 tín chỉ)",
            "message": "Kỳ này bạn đang đăng ký khối lượng học phần cao (21 tín chỉ).",
            "targets": {"term_registered_credits": 21, "recommended_max_credits": 18},
            "linked_shap_features": ["term_registered_credits"],
            "can_withdraw_hint": True,
        }
    )
    monkeypatch.setattr(
        model_client, "predict_course_counterfactual", AsyncMock(return_value=cf_payload)
    )

    cf_res = client.post(
        "/api/v1/predictions/course/counterfactual",
        json={"student_id": student_user.user_code, "course_code": "CO2017", "target_goal": "GRADE_B"},
        headers=auth_headers(student_user),
    )
    assert cf_res.status_code == status.HTTP_200_OK
    cf_body = cf_res.json()
    assert cf_body["top_shap_factors"][2]["category"] == "PREREQUISITE"
    assert cf_body["top_shap_factors"][2]["evidence"] == "CO1005: 4.5/10"
    overload_rec = next(r for r in cf_body["recommendations"] if r["scenario_code"] == "SEMESTER_OVERLOAD_RISK")
    # HK261 in test fixture has no withdraw_deadline -> backend forces can_withdraw_hint=False
    assert overload_rec["can_withdraw_hint"] is False

    # Anonymized Gemini prompt preserves structured XAI metadata without leaking student_id
    prompt_payload = build_anonymized_prompt_payload(cf_body)
    assert "student_id" not in prompt_payload
    assert prompt_payload["top_shap_factors"][1]["category"] == "WORKLOAD"
    assert prompt_payload["top_shap_factors"][1]["evidence"] == "21 tín chỉ / 7 môn"
    assert prompt_payload["top_shap_factors"][1]["severity"] == "HIGH"


def test_extended_xai_categories_and_pedagogical_scenarios_passthrough(
    client: TestClient,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify backend passes through 6 SHAP factors (8 categories) and 4 recommendations incl. new scenarios."""
    from app.services.ai_advisor import build_anonymized_prompt_payload

    student_user = seeded_entities["student_user"]
    extended_shap = [
        {
            "feature": "giua_ky",
            "shap_value": -0.75,
            "impact": "DECREASE_RISK",
            "description": "Điểm giữa kỳ (7.5) giúp giảm nguy cơ rớt môn",
            "category": "IN_TERM_MARKS",
            "label": "Điểm giữa kỳ",
            "evidence": "7.5/10",
            "contribution_pct": 60.0,
            "severity": "MEDIUM",
        },
        {
            "feature": "prior_cpa_4",
            "shap_value": -0.5,
            "impact": "DECREASE_RISK",
            "description": "CPA tích lũy ổn định giúp giảm nguy cơ rớt môn",
            "category": "HISTORY",
            "label": "Lịch sử học tập",
            "evidence": "CPA 2.95/4.0",
            "contribution_pct": 40.0,
            "severity": "MEDIUM",
        },
        {
            "feature": "prior_block_avg_score10",
            "shap_value": 0.92,
            "impact": "INCREASE_RISK",
            "description": "Điểm yếu ở khối kiến thức Toán và Khoa học Tự nhiên làm tăng nguy cơ rớt môn",
            "category": "KNOWLEDGE_BLOCK",
            "label": "Điểm yếu khối Toán và Khoa học Tự nhiên",
            "evidence": "TB trước đó 5.1/10, thấp hơn 1.2đ so với mặt bằng chung của bạn",
            "contribution_pct": 35.0,
            "severity": "HIGH",
        },
        {
            "feature": "gpa_trend",
            "shap_value": 0.68,
            "impact": "INCREASE_RISK",
            "description": "Đà phong độ học tập đang tụt giảm làm tăng nguy cơ rớt môn",
            "category": "PERFORMANCE_TREND",
            "label": "Đà phong độ đang giảm",
            "evidence": "GPA kỳ trước 2.10, giảm 0.45 so với CPA nền 2.55",
            "contribution_pct": 26.0,
            "severity": "MEDIUM",
        },
        {
            "feature": "outstanding_failed_courses",
            "shap_value": 0.55,
            "impact": "INCREASE_RISK",
            "description": "Đang tồn đọng 2 môn nợ chưa trả từ các kỳ trước làm tăng nguy cơ rớt môn",
            "category": "BACKLOG_DEBT",
            "label": "Tồn đọng môn nợ chưa trả",
            "evidence": "Còn 2 môn nợ chưa trả",
            "contribution_pct": 21.0,
            "severity": "MEDIUM",
        },
        {
            "feature": "prereq_avg_score10",
            "shap_value": 0.47,
            "impact": "INCREASE_RISK",
            "description": "Nền tảng môn tiên quyết Giải tích 1 (MT1003) còn yếu",
            "category": "PREREQUISITE",
            "label": "Hổng kiến thức tiên quyết",
            "evidence": "Giải tích 1 (MT1003): 4.5/10",
            "contribution_pct": 18.0,
            "severity": "MEDIUM",
        },
    ]

    cf_payload = _sample_counterfactual_payload(student_user.user_code)
    cf_payload["top_shap_factors"] = extended_shap
    cf_payload["recommendations"].extend(
        [
            {
                "scenario_code": "KNOWLEDGE_BLOCK_WEAKNESS",
                "category": "WARNING",
                "priority": "HIGH",
                "title": "Củng cố điểm yếu khối kiến thức Toán và Khoa học Tự nhiên",
                "message": "Khối kiến thức Toán và Khoa học Tự nhiên là mảng bạn dễ mất điểm.",
                "targets": {
                    "knowledge_block": "Toán và Khoa học Tự nhiên",
                    "prior_block_avg_score10": 5.1,
                    "prior_block_vs_overall_gap": -1.2,
                },
                "linked_shap_features": ["prior_block_avg_score10"],
                "can_withdraw_hint": False,
            },
            {
                "scenario_code": "PERFORMANCE_SLUMP_RECOVERY",
                "category": "WARNING",
                "priority": "MEDIUM",
                "title": "Chặn đà suy giảm phong độ học tập",
                "message": "GPA học kỳ liền trước giảm so với CPA nền.",
                "targets": {"prev_sem_gpa_4": 2.1, "prior_cpa_4": 2.55, "gpa_trend": -0.45},
                "linked_shap_features": ["gpa_trend"],
                "can_withdraw_hint": False,
            },
            {
                "scenario_code": "BACKLOG_DEBT_PRESSURE",
                "category": "WARNING",
                "priority": "MEDIUM",
                "title": "Kiểm soát áp lực tồn đọng 2 môn nợ chưa trả",
                "message": "Bạn hiện còn tồn đọng 2 học phần nợ chưa trả từ các kỳ trước.",
                "targets": {"outstanding_failed_courses": 2},
                "linked_shap_features": ["outstanding_failed_courses"],
                "can_withdraw_hint": False,
            },
        ]
    )
    monkeypatch.setattr(
        model_client, "predict_course_counterfactual", AsyncMock(return_value=cf_payload)
    )

    res = client.post(
        "/api/v1/predictions/course/counterfactual",
        json={"student_id": student_user.user_code, "course_code": "CO2017", "target_goal": "GRADE_B"},
        headers=auth_headers(student_user),
    )
    assert res.status_code == status.HTTP_200_OK
    body = res.json()

    assert len(body["top_shap_factors"]) == 6
    categories = {f["category"] for f in body["top_shap_factors"]}
    assert {"KNOWLEDGE_BLOCK", "PERFORMANCE_TREND", "BACKLOG_DEBT"}.issubset(categories)

    assert len(body["recommendations"]) == 4
    scenario_codes = {r["scenario_code"] for r in body["recommendations"]}
    assert {
        "KNOWLEDGE_BLOCK_WEAKNESS",
        "PERFORMANCE_SLUMP_RECOVERY",
        "BACKLOG_DEBT_PRESSURE",
    }.issubset(scenario_codes)

    prompt_payload = build_anonymized_prompt_payload(body)
    assert len(prompt_payload["top_shap_factors"]) == 6
    assert len(prompt_payload["recommendations"]) == 4
    assert {f["category"] for f in prompt_payload["top_shap_factors"]} == categories
    assert {r["scenario_code"] for r in prompt_payload["recommendations"]} == scenario_codes
