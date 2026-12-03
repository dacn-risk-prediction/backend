"""Tests for Graduation What-If endpoints (/what-if/context, /student/what-if, /student/what-if/recommend)."""

from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.course import Course
from app.models.curriculum import Curriculum, KnowledgeBlock, ProgramStructure
from app.models.enrollment import Enrollment
from app.models.semester import Semester
from app.services.academic_service import academic_service
from app.services.model_client import model_client
from tests.conftest import auth_headers


def _seed_what_if_curriculum_and_transcript(db_session: Session, student_id: str, class_id: str) -> None:
    """Seed realistic curriculum, blocks, courses, and mixed enrollments (graded, retaken, exempted, pending, dropped)."""
    sem_past_1 = Semester(semester_code="HK241", academic_year="2024-2025", term=1, is_active=False)
    sem_past_2 = Semester(semester_code="HK242", academic_year="2024-2025", term=2, is_active=False)

    # Curriculum major_name has Vietnamese diacritics while student.major is ASCII 'Khoa hoc May tinh'
    curr = Curriculum(
        curriculum_id="KHMT_K26",
        curriculum_name="CTDT Khoa hoc May tinh K26",
        major_code="KHMT",
        major_name="Khoa học Máy tính",
        cohort="K26",
        total_credits=128.0,
    )

    kb_math = KnowledgeBlock(block_id="MATH_SCI", block_code="A", block_name_vi="Toan va Khoa hoc Tu nhien")
    kb_core = KnowledgeBlock(block_id="CORE", block_code="C", block_name_vi="Co so nganh")
    kb_fl = KnowledgeBlock(block_id="FOREIGN_LANG", block_code="B.3", block_name_vi="Ngoai ngu (Tieng Anh)")

    mt1003 = Course(course_code="MT1003", course_name="Giai tich 1", credits=4)
    co1007 = Course(course_code="CO1007", course_name="Cau truc Roi rac", credits=4)
    co2003 = Course(course_code="CO2003", course_name="Cau truc Du lieu va Giai thuat", credits=4)
    la1003 = Course(course_code="LA1003", course_name="Anh van 1", credits=2)
    la1005 = Course(course_code="LA1005", course_name="Anh van 2", credits=2)

    db_session.add_all(
        [sem_past_1, sem_past_2, curr, kb_math, kb_core, kb_fl, mt1003, co1007, co2003, la1003, la1005]
    )
    db_session.flush()

    db_session.add_all(
        [
            ProgramStructure(
                structure_id=101,
                curriculum_id="KHMT_K26",
                course_code="MT1003",
                block_id="MATH_SCI",
                course_type="BB",
                credits=4,
                recommended_semester="HK1",
            ),
            ProgramStructure(
                structure_id=102,
                curriculum_id="KHMT_K26",
                course_code="CO1007",
                block_id="CORE",
                course_type="BB",
                credits=4,
                recommended_semester="HK2",
            ),
            ProgramStructure(
                structure_id=103,
                curriculum_id="KHMT_K26",
                course_code="CO2003",
                block_id="CORE",
                course_type="BB",
                credits=4,
                recommended_semester="HK3",
            ),
            ProgramStructure(
                structure_id=104,
                curriculum_id="KHMT_K26",
                course_code="LA1003",
                block_id="FOREIGN_LANG",
                course_type="BB",
                credits=2,
                recommended_semester="HK1",
            ),
            ProgramStructure(
                structure_id=105,
                curriculum_id="KHMT_K26",
                course_code="LA1005",
                block_id="FOREIGN_LANG",
                course_type="BB",
                credits=2,
                recommended_semester="HK2",
            ),
            ProgramStructure(
                structure_id=106,
                curriculum_id="KHMT_K26",
                course_code="CO2017",
                block_id="CORE",
                course_type="BB",
                credits=3,
                recommended_semester="HK4",
            ),
        ]
    )

    # Enrollment history for student:
    # 1. CO1007 attempted in HK241 (D, 1.0) and retaken/improved in HK242 (C+, 2.5) -> best 2.5, retake=4 credits
    # 2. MT1003 passed in HK241 (B, 3.0) -> 4 credits
    # 3. LA1003 exempted English (final_score=12.0, gpa_4=None, passed=True) -> counted in passed (2cr) but excluded from graded/CPA
    # 4. CO2017 ongoing in HK261 (passed=None) with lecturer's class_id -> establishes lecturer teaching relationship, excluded from snapshot GPA
    # 5. LA1005 dropped in HK242 -> ignored completely
    # Graded passed = CO1007 (4cr @ 2.5 = 10) + MT1003 (4cr @ 3.0 = 12) => CPA = 22/8 = 2.75; graded credits = 8.0; total passed = 10.0
    # Uncompleted in curriculum: CO2003 (4cr, CORE, HK3), LA1005 (2cr, FOREIGN_LANG, HK2), CO2017 (3cr, CORE, HK4)
    db_session.add_all(
        [
            Enrollment(
                student_id=student_id,
                course_code="CO1007",
                semester_code="HK241",
                retaken=False,
                final_score=4.5,
                gpa_4=1.0,
                letter_grade="D",
                passed=True,
                status="Pass",
            ),
            Enrollment(
                student_id=student_id,
                course_code="CO1007",
                semester_code="HK242",
                retaken=True,
                final_score=6.8,
                gpa_4=2.5,
                letter_grade="C+",
                passed=True,
                status="Pass",
            ),
            Enrollment(
                student_id=student_id,
                course_code="MT1003",
                semester_code="HK241",
                retaken=False,
                final_score=7.6,
                gpa_4=3.0,
                letter_grade="B",
                passed=True,
                status="Pass",
            ),
            Enrollment(
                student_id=student_id,
                course_code="LA1003",
                semester_code="HK241",
                retaken=False,
                final_score=12.0,
                gpa_4=None,
                letter_grade=None,
                passed=True,
                status="Exempted",
            ),
            Enrollment(
                student_id=student_id,
                class_id=class_id,
                course_code="CO2017",
                semester_code="HK261",
                retaken=False,
                passed=None,
                status=None,
            ),
            Enrollment(
                student_id=student_id,
                course_code="LA1005",
                semester_code="HK242",
                retaken=False,
                gpa_4=0.0,
                passed=False,
                status="dropped",
            ),
        ]
    )
    db_session.commit()


def _sample_model_sim_response(student_id: str, spillover_details: list[dict[str, object]] | None = None) -> dict[str, object]:
    return {
        "student_id": student_id,
        "inference_time_ms": 18.4,
        "current_cpa": 2.75,
        "cpa_after_retake": 2.95,
        "delta_cpa": 0.2,
        "direct_cpa_delta": 0.2,
        "spillover_cpa_delta": 0.05,
        "projected_graduation_cpa": 3.0,
        "max_achievable_cpa": 3.9,
        "remaining_new_credits": 118.0,
        "improve_credits": 4.0,
        "total_credits_to_take": 122.0,
        "credits_per_semester": 17.43,
        "required_gpa_remaining": 3.22,
        "feasibility_status": "EFFORT_REQUIRED",
        "total_retake_credits": 8.0,
        "retake_ratio": 0.0625,
        "exceeds_credit_cap": False,
        "exceeds_retake_cap": True,
        "spillover_details": spillover_details
        if spillover_details is not None
        else [
            {
                "course_code": "CO2003",
                "block_id": "CORE",
                "credits": 4.0,
                "recommended_semester": 3.0,
                "trigger_type": "prerequisite",
                "source_courses": ["CO1007"],
                "weight_used": 0.1773,
                "baseline_gpa4": 2.75,
                "gpa_delta": 0.18,
                "projected_course_gpa": 2.93,
            }
        ],
        "ml_assessment": {
            "predicted_term_gpa_4": {"q10": 2.4, "q50": 2.9, "q90": 3.4},
            "outcomes": {"dropout": {"risk": "LOW"}},
        },
    }


def test_what_if_context_snapshot_rules_and_rbac(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student_user = seeded_entities["student_user"]
    other_student_user = seeded_entities["other_student_user"]
    lecturer_user = seeded_entities["lecturer_user"]
    other_lecturer_user = seeded_entities["other_lecturer_user"]
    admin_user = seeded_entities["admin_user"]
    academic_class = seeded_entities["academic_class"]

    _seed_what_if_curriculum_and_transcript(
        db_session, student_id=student_user.user_code, class_id=academic_class.class_id
    )

    sim_mock = AsyncMock(return_value=_sample_model_sim_response(student_user.user_code, spillover_details=[]))
    monkeypatch.setattr(model_client, "simulate_graduation_what_if", sim_mock)

    # 1. Student accesses own context -> 200 OK
    res = client.get(
        f"/api/v1/predictions/students/{student_user.user_code}/what-if/context",
        headers=auth_headers(student_user),
    )
    assert res.status_code == status.HTTP_200_OK
    body = res.json()

    assert body["is_eligible"] is True
    assert body["ineligible_reason"] is None
    assert body["current_cpa"] == 2.75
    assert body["accumulated_graded_credits"] == 8.0
    assert body["total_passed_credits"] == 10.0  # includes 2cr exempted LA1003
    assert body["curriculum_total_credits"] == 128.0
    assert body["remaining_new_credits"] == 118.0
    assert body["past_retake_credits"] == 4.0  # CO1007 retaken once (not double counted)
    assert body["is_graduated"] is False
    assert body["estimated_remaining_semesters"] == 7  # ceil(118 / 18)
    assert body["uncompleted_courses_count"] == 3

    # Exempted LA1003 is NOT in completed_courses; sorted descending by max_direct_cpa_gain (CO1007 before MT1003)
    codes = [c["course_code"] for c in body["completed_courses"]]
    assert codes == ["CO1007", "MT1003"]
    assert body["completed_courses"][0]["old_gpa4"] == 2.5
    assert body["completed_courses"][0]["is_improvable"] is True
    assert body["completed_courses"][0]["recommended_semester"] == 2.0
    assert body["completed_courses"][0]["block_id"] == "CORE"
    assert body["completed_courses"][0]["block_name_vi"] == "Co so nganh"
    assert body["completed_courses"][1]["is_improvable"] is False  # 3.0 > 2.5

    # Verify exact upstream payload sent to :8001 (semester parsed to float, exempted credits deducted, block credits)
    upstream_sent = sim_mock.await_args.args[0]
    assert upstream_sent["accumulated_graded_credits"] == 8.0
    assert upstream_sent["curriculum_total_credits"] == 126.0  # 128.0 - 2.0 exempted LA1003
    assert body["curriculum_total_credits"] == 128.0  # context preserves original CTĐT total
    assert upstream_sent["target_degree_gpa"] == 3.2
    assert upstream_sent["remaining_semesters"] == 7
    assert upstream_sent["course_improvements"] == []
    assert upstream_sent["block_completed_credits"] == {"CORE": 4.0, "MATH_SCI": 4.0}
    co2003_uc = next(u for u in upstream_sent["uncompleted_courses"] if u["course_code"] == "CO2003")
    assert co2003_uc["recommended_semester"] == 3.0
    assert co2003_uc["block_id"] == "CORE"
    assert body["baseline_simulation"]["ml_assessment"]["predicted_term_gpa_4"]["q50"] == 2.9

    # 2. Other student -> 403
    res_other_stu = client.get(
        f"/api/v1/predictions/students/{student_user.user_code}/what-if/context",
        headers=auth_headers(other_student_user),
    )
    assert res_other_stu.status_code == status.HTTP_403_FORBIDDEN

    # 3. Unassigned lecturer -> 403
    res_other_lec = client.get(
        f"/api/v1/predictions/students/{student_user.user_code}/what-if/context",
        headers=auth_headers(other_lecturer_user),
    )
    assert res_other_lec.status_code == status.HTTP_403_FORBIDDEN

    # 4. Assigned lecturer -> 200
    res_lec = client.get(
        f"/api/v1/predictions/students/{student_user.user_code}/what-if/context",
        headers=auth_headers(lecturer_user),
    )
    assert res_lec.status_code == status.HTTP_200_OK

    # 5. Admin -> 200, non-existent student -> 404
    res_admin = client.get(
        f"/api/v1/predictions/students/{student_user.user_code}/what-if/context",
        headers=auth_headers(admin_user),
    )
    assert res_admin.status_code == status.HTTP_200_OK

    res_404 = client.get(
        "/api/v1/predictions/students/9999999/what-if/context",
        headers=auth_headers(admin_user),
    )
    assert res_404.status_code == status.HTTP_404_NOT_FOUND
    assert res_404.json()["detail"] == "Student '9999999' not found"


def test_what_if_context_ineligible_freshman_and_graduated_return_200(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student_user = seeded_entities["student_user"]
    other_student_user = seeded_entities["other_student_user"]

    # Freshman (other_student_user has 0 enrollments)
    sim_mock = AsyncMock(side_effect=AssertionError("Model service should not be called when ineligible"))
    rec_mock = AsyncMock(side_effect=AssertionError("Model service should not be called when ineligible"))
    monkeypatch.setattr(model_client, "simulate_graduation_what_if", sim_mock)
    monkeypatch.setattr(model_client, "recommend_graduation_what_if", rec_mock)

    freshman_res = client.get(
        f"/api/v1/predictions/students/{other_student_user.user_code}/what-if/context",
        headers=auth_headers(other_student_user),
    )
    assert freshman_res.status_code == status.HTTP_200_OK
    freshman_data = freshman_res.json()
    assert freshman_data["is_eligible"] is False
    assert freshman_data["accumulated_graded_credits"] == 0.0
    assert freshman_data["baseline_simulation"] is None
    assert "chưa có học phần tích lũy" in freshman_data["ineligible_reason"]

    # POST /student/what-if and /recommend must block early with 400 Bad Request
    freshman_sim_400 = client.post(
        "/api/v1/predictions/student/what-if",
        headers=auth_headers(other_student_user),
        json={
            "student_id": other_student_user.user_code,
            "target_degree_gpa": 3.2,
            "remaining_semesters": 6,
            "course_improvements": [],
        },
    )
    assert freshman_sim_400.status_code == status.HTTP_400_BAD_REQUEST
    assert "chưa có học phần tích lũy" in freshman_sim_400.json()["detail"]

    freshman_rec_400 = client.post(
        "/api/v1/predictions/student/what-if/recommend",
        headers=auth_headers(other_student_user),
        json={
            "student_id": other_student_user.user_code,
            "target_degree_gpa": 3.2,
            "remaining_semesters": 6,
        },
    )
    assert freshman_rec_400.status_code == status.HTTP_400_BAD_REQUEST
    assert "chưa có học phần tích lũy" in freshman_rec_400.json()["detail"]

    # Graduated student (passed CO4337)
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

    grad_res = client.get(
        f"/api/v1/predictions/students/{student_user.user_code}/what-if/context",
        headers=auth_headers(student_user),
    )
    assert grad_res.status_code == status.HTTP_200_OK
    grad_data = grad_res.json()
    assert grad_data["is_graduated"] is True
    assert grad_data["is_eligible"] is False
    assert grad_data["baseline_simulation"] is None
    assert "CO4337" in grad_data["ineligible_reason"]

    grad_sim_400 = client.post(
        "/api/v1/predictions/student/what-if",
        headers=auth_headers(student_user),
        json={
            "student_id": student_user.user_code,
            "target_degree_gpa": 3.6,
            "remaining_semesters": 1,
            "course_improvements": [],
        },
    )
    assert grad_sim_400.status_code == status.HTTP_400_BAD_REQUEST
    assert "CO4337" in grad_sim_400.json()["detail"]

    grad_rec_400 = client.post(
        "/api/v1/predictions/student/what-if/recommend",
        headers=auth_headers(student_user),
        json={
            "student_id": student_user.user_code,
            "target_degree_gpa": 3.6,
            "remaining_semesters": 1,
        },
    )
    assert grad_rec_400.status_code == status.HTTP_400_BAD_REQUEST
    assert "CO4337" in grad_rec_400.json()["detail"]


def test_simulate_what_if_validation_enrichment_and_503(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student_user = seeded_entities["student_user"]
    academic_class = seeded_entities["academic_class"]
    _seed_what_if_curriculum_and_transcript(
        db_session, student_id=student_user.user_code, class_id=academic_class.class_id
    )

    sim_mock = AsyncMock(return_value=_sample_model_sim_response(student_user.user_code))
    monkeypatch.setattr(model_client, "simulate_graduation_what_if", sim_mock)

    # Valid simulation -> 200 OK with enriched spillover_details
    res = client.post(
        "/api/v1/predictions/student/what-if",
        headers=auth_headers(student_user),
        json={
            "student_id": student_user.user_code,
            "target_degree_gpa": 3.2,
            "remaining_semesters": 6,
            "course_improvements": [{"course_code": "CO1007", "new_gpa4": 3.5}],
        },
    )
    assert res.status_code == status.HTTP_200_OK
    body = res.json()
    assert sim_mock.await_args.args[0]["curriculum_total_credits"] == 126.0
    assert body["spillover_details"][0]["course_code"] == "CO2003"
    assert body["spillover_details"][0]["course_name"] == "Cau truc Du lieu va Giai thuat"
    assert body["spillover_details"][0]["block_id"] == "CORE"
    assert body["spillover_details"][0]["block_name_vi"] == "Co so nganh"
    assert body["spillover_details"][0]["source_course_names"] == ["Cau truc Roi rac"]

    # Validation: new_gpa4 <= old_gpa4 -> 400
    bad_gpa = client.post(
        "/api/v1/predictions/student/what-if",
        headers=auth_headers(student_user),
        json={
            "student_id": student_user.user_code,
            "target_degree_gpa": 3.2,
            "remaining_semesters": 6,
            "course_improvements": [{"course_code": "CO1007", "new_gpa4": 2.5}],
        },
    )
    assert bad_gpa.status_code == status.HTTP_400_BAD_REQUEST

    # Validation: uncompleted / unknown course -> 400
    uncompleted = client.post(
        "/api/v1/predictions/student/what-if",
        headers=auth_headers(student_user),
        json={
            "student_id": student_user.user_code,
            "target_degree_gpa": 3.2,
            "remaining_semesters": 6,
            "course_improvements": [{"course_code": "CO2003", "new_gpa4": 3.5}],
        },
    )
    assert uncompleted.status_code == status.HTTP_400_BAD_REQUEST

    # Validation: exempted course (LA1003, final_score=12.0) -> 400
    exempted = client.post(
        "/api/v1/predictions/student/what-if",
        headers=auth_headers(student_user),
        json={
            "student_id": student_user.user_code,
            "target_degree_gpa": 3.2,
            "remaining_semesters": 6,
            "course_improvements": [{"course_code": "LA1003", "new_gpa4": 3.5}],
        },
    )
    assert exempted.status_code == status.HTTP_400_BAD_REQUEST

    # Validation: non-milestone GPA4 -> 422
    bad_schema = client.post(
        "/api/v1/predictions/student/what-if",
        headers=auth_headers(student_user),
        json={
            "student_id": student_user.user_code,
            "target_degree_gpa": 3.2,
            "remaining_semesters": 6,
            "course_improvements": [{"course_code": "CO1007", "new_gpa4": 3.3}],
        },
    )
    assert bad_schema.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    # Upstream timeout via real ModelServiceClient handler -> 503 Service Unavailable
    monkeypatch.undo()
    mock_async_client = AsyncMock()
    mock_async_client.request = AsyncMock(side_effect=httpx.ReadTimeout("Model timed out"))
    monkeypatch.setattr(model_client, "_get_client", lambda: mock_async_client)

    timeout_res = client.post(
        "/api/v1/predictions/student/what-if",
        headers=auth_headers(student_user),
        json={
            "student_id": student_user.user_code,
            "target_degree_gpa": 3.2,
            "remaining_semesters": 6,
            "course_improvements": [{"course_code": "CO1007", "new_gpa4": 3.5}],
        },
    )
    assert timeout_res.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


def test_recommend_what_if_candidates_and_enrichment(
    client: TestClient,
    db_session: Session,
    seeded_entities: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student_user = seeded_entities["student_user"]
    academic_class = seeded_entities["academic_class"]
    _seed_what_if_curriculum_and_transcript(
        db_session, student_id=student_user.user_code, class_id=academic_class.class_id
    )

    upstream_rec = {
        "student_id": student_user.user_code,
        "inference_time_ms": 22.1,
        "desired_max_remaining_gpa": 2.9,
        "selected_courses": [
            {
                "course_code": "CO1007",
                "credits": 4.0,
                "old_gpa4": 2.5,
                "new_gpa4": 3.5,
            }
        ],
        "simulation": _sample_model_sim_response(student_user.user_code),
    }
    rec_mock = AsyncMock(return_value=upstream_rec)
    monkeypatch.setattr(model_client, "recommend_graduation_what_if", rec_mock)

    res = client.post(
        "/api/v1/predictions/student/what-if/recommend",
        headers=auth_headers(student_user),
        json={
            "student_id": student_user.user_code,
            "target_degree_gpa": 3.2,
            "remaining_semesters": 6,
        },
    )
    assert res.status_code == status.HTTP_200_OK
    body = res.json()

    # Default include_all_completed=False only sends courses with old_gpa4 <= 2.5 (CO1007)
    sent_payload = rec_mock.await_args.args[0]
    assert sent_payload["curriculum_total_credits"] == 126.0
    sent_candidates = sent_payload["candidate_courses"]
    assert [c["course_code"] for c in sent_candidates] == ["CO1007"]

    # Enriched selected_courses & simulation.spillover_details
    sel = body["selected_courses"][0]
    assert sel["course_name"] == "Cau truc Roi rac"
    assert sel["block_id"] == "CORE"
    assert sel["block_name_vi"] == "Co so nganh"

    spill = body["simulation"]["spillover_details"][0]
    assert spill["course_name"] == "Cau truc Du lieu va Giai thuat"
    assert spill["block_name_vi"] == "Co so nganh"
    assert spill["source_course_names"] == ["Cau truc Roi rac"]


def test_failed_course_not_yet_passed_appears_only_in_uncompleted_courses(
    db_session: Session,
    seeded_entities: dict[str, object],
) -> None:
    student_user = seeded_entities["student_user"]
    academic_class = seeded_entities["academic_class"]
    _seed_what_if_curriculum_and_transcript(
        db_session, student_id=student_user.user_code, class_id=academic_class.class_id
    )

    # Add a failed attempt for CO2003 (not retaken/passed yet)
    db_session.add(
        Enrollment(
            student_id=student_user.user_code,
            course_code="CO2003",
            semester_code="HK242",
            retaken=False,
            final_score=3.2,
            gpa_4=0.0,
            letter_grade="F",
            passed=False,
            status="Fail",
        )
    )
    db_session.commit()

    snapshot = academic_service.build_graduation_what_if_snapshot(
        db_session, student_id=student_user.user_code
    )
    completed_codes = {c["course_code"] for c in snapshot["completed_courses"]}
    uncompleted_codes = [c["course_code"] for c in snapshot["uncompleted_courses"]]

    assert "CO2003" not in completed_codes
    assert uncompleted_codes.count("CO2003") == 1
    assert completed_codes & set(uncompleted_codes) == set()
