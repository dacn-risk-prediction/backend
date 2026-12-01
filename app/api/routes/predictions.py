"""API endpoints for AI Model Predictions & Explainable AI (XAI).

Adheres to .agent/rules/fastapi-backend.md:
- Rule 1 & Rule 6: Uses async def for endpoints calling model_client / Gemini via httpx,
  offloads synchronous SQLAlchemy lookups via run_in_threadpool, and opens short-lived
  DB sessions via SessionFactoryDep so no PostgreSQL connection is held during network waits.
- Rule 2 & Rule 7: Enforces strict allowlist RBAC and resource ownership (Admin; Student
  self-only; Lecturer only for classes/students they teach).
- Rule 3: Thin route layer with explicit response_model and status_code.
- Rule 4: Validates with Pydantic v2 schemas and enriches output with course metadata.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.api.deps import CurrentAdmin, CurrentUser, SessionFactoryDep
from app.core.rate_limit import ai_force_refresh_limiter
from app.core.security import ROLE_ADMIN, ROLE_LECTURER, ROLE_STUDENT
from app.models.user import User
from app.repositories import (
    academic_class_repo,
    course_repo,
    enrollment_repo,
    semester_repo,
    student_repo,
)
from app.schemas.prediction import (
    ClassPredictionResponse,
    CourseAdviseAIRequest,
    CourseAdviseAIResponse,
    CourseCounterfactualResponse,
    CoursePredictionResponse,
    ModelHealthResponse,
    PredictClassRequest,
    PredictCourseCounterfactualRequest,
    PredictCourseRequest,
    PredictStudentRequest,
    StudentPredictionResponse,
    StudentWhatIfContextResponse,
    StudentWhatIfRecommendRequest,
    StudentWhatIfRecommendResponse,
    StudentWhatIfSimulateRequest,
    StudentWhatIfSimulateResponse,
)
from app.services.academic_service import academic_service
from app.services.ai_advisor import generate_grounded_advice
from app.services.model_client import model_client

router = APIRouter()

SessionFactory = Callable[[], AbstractContextManager[Session]]


def _verify_student_prediction_access_and_exists(
    db_session_factory: SessionFactory,
    current_user: User,
    student_id: str,
    *,
    reject_graduated: bool = False,
) -> None:
    """Enforce strict allowlist RBAC and verify student existence inside a short-lived DB session."""
    if current_user.role == ROLE_STUDENT:
        if student_id != current_user.user_code:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: students can only access their own prediction records",
            )
    elif current_user.role not in {ROLE_ADMIN, ROLE_LECTURER}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: insufficient permissions",
        )

    with db_session_factory() as db:
        if current_user.role == ROLE_LECTURER and not academic_class_repo.lecturer_teaches_student(
            db, lecturer_id=current_user.user_code, student_id=student_id
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: lecturers can only access predictions for students in their classes",
            )
        if not student_repo.get_by_student_id(db, student_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Student '{student_id}' not found in database",
            )
        if reject_graduated and academic_service.is_student_graduated(db, student_id=student_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Sinh viên đã hoàn thành đồ án tốt nghiệp (CO4337) và đủ điều kiện tốt nghiệp.",
            )


def _enrich_course_prediction(
    db: Session,
    prediction: dict[str, Any],
    *,
    student_id: str,
    course_code: str,
) -> dict[str, Any]:
    """Attach course title, credits, class section, and lecturer info from DB."""
    course = course_repo.get_by_code(db, course_code)
    prediction["course_name"] = course.course_name if course else None
    prediction["credits"] = course.credits if course else None

    sem_code = prediction.get("semester_code")
    if sem_code:
        enrollments = enrollment_repo.get_student_semester_courses(
            db, student_id=student_id, semester_code=sem_code
        )
        matched = next((e for e in enrollments if e["course_code"] == course_code), None)
        if matched:
            prediction["class_id"] = matched.get("class_id")
            prediction["class_group"] = matched.get("class_group")
            prediction["lecturer_name"] = matched.get("lecturer_name")
    return prediction


def _enrich_course_prediction_with_factory(
    db_session_factory: SessionFactory,
    prediction: dict[str, Any],
    *,
    student_id: str,
    course_code: str,
) -> dict[str, Any]:
    with db_session_factory() as db:
        return _enrich_course_prediction(
            db, prediction, student_id=student_id, course_code=course_code
        )


def _enrich_student_term_prediction_with_factory(
    db_session_factory: SessionFactory,
    prediction: dict[str, Any],
    *,
    student_id: str,
    semester_code: str | None,
) -> dict[str, Any]:
    """Attach course metadata and lecturer details using batch lookups (no N+1)."""
    with db_session_factory() as db:
        target_sem = prediction.get("semester_code") or semester_code
        enrollments_map: dict[str, dict[str, Any]] = {}
        if target_sem:
            enrollments = enrollment_repo.get_student_semester_courses(
                db, student_id=student_id, semester_code=target_sem
            )
            enrollments_map = {e["course_code"]: e for e in enrollments}

        courses_list = prediction.get("courses", [])
        missing_codes = [
            item["course_code"]
            for item in courses_list
            if item.get("course_code") and item["course_code"] not in enrollments_map
        ]
        fallback_courses = course_repo.get_by_codes(db, missing_codes) if missing_codes else {}

        for course_item in courses_list:
            c_code = course_item.get("course_code")
            enr_info = enrollments_map.get(c_code)
            if enr_info:
                course_item["course_name"] = enr_info.get("course_name")
                course_item["credits"] = enr_info.get("credits")
                course_item["class_id"] = enr_info.get("class_id")
                course_item["class_group"] = enr_info.get("class_group")
                course_item["lecturer_name"] = enr_info.get("lecturer_name")
            elif c_code and c_code in fallback_courses:
                course = fallback_courses[c_code]
                course_item["course_name"] = course.course_name
                course_item["credits"] = course.credits
        return prediction


def _get_class_meta_or_404_with_factory(
    db_session_factory: SessionFactory, class_id: str
) -> dict[str, Any]:
    """Fetch class prediction metadata or raise 404 inside a short-lived DB session."""
    with db_session_factory() as db:
        class_meta = academic_class_repo.get_class_prediction_metadata(db, class_id=class_id)
        if not class_meta:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Class '{class_id}' not found in database",
            )
        return class_meta


def _enrich_class_prediction_with_factory(
    db_session_factory: SessionFactory,
    prediction: dict[str, Any],
    *,
    class_id: str,
    class_meta: dict[str, Any],
) -> dict[str, Any]:
    """Attach class metadata and student full names from DB."""
    prediction["course_name"] = class_meta.get("course_name")
    prediction["credits"] = class_meta.get("credits")
    prediction["class_group"] = class_meta.get("class_group")
    prediction["lecturer_name"] = class_meta.get("lecturer_name")

    with db_session_factory() as db:
        student_names = enrollment_repo.get_student_names_by_class(db, class_id=class_id)
    for student_item in prediction.get("students", []):
        sid = student_item.get("student_id")
        student_item["student_name"] = student_names.get(sid)
    return prediction


def _enrich_course_counterfactual_with_factory(
    db_session_factory: SessionFactory,
    prediction: dict[str, Any],
    *,
    student_id: str,
    course_code: str,
) -> dict[str, Any]:
    """Enrich counterfactual response with course/lecturer info and enforce semester withdraw deadline."""
    with db_session_factory() as db:
        _enrich_course_prediction(db, prediction, student_id=student_id, course_code=course_code)

        sem_code = prediction.get("semester_code")
        semester = semester_repo.get_by_code(db, sem_code) if sem_code else None
        deadline = semester.withdraw_deadline if semester else None
        if deadline is not None and deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        withdraw_allowed = bool(
            semester
            and semester.is_active
            and deadline is not None
            and deadline >= datetime.now(timezone.utc)
        )
        if not withdraw_allowed:
            for rec in prediction.get("recommendations", []):
                rec["can_withdraw_hint"] = False

        return prediction


async def _fetch_enriched_counterfactual(
    payload: PredictCourseCounterfactualRequest,
    current_user: CurrentUser,
    db_session_factory: SessionFactory,
    *,
    check_ai_refresh_limit: bool = False,
) -> dict[str, Any]:
    """Shared RBAC, optional rate limit, Model Service call, and DB enrichment."""
    await run_in_threadpool(
        lambda: _verify_student_prediction_access_and_exists(
            db_session_factory,
            current_user,
            payload.student_id,
            reject_graduated=True,
        )
    )
    if check_ai_refresh_limit:
        ai_force_refresh_limiter.check(str(current_user.id))

    prediction = await model_client.predict_course_counterfactual(
        student_id=payload.student_id,
        course_code=payload.course_code,
        semester_code=payload.semester_code,
        target_goal=payload.target_goal,
        locked_components=payload.locked_components,
        allow_improve_recorded_process=payload.allow_improve_recorded_process,
        what_if_marks=payload.what_if_marks,
    )
    return await run_in_threadpool(
        _enrich_course_counterfactual_with_factory,
        db_session_factory,
        prediction,
        student_id=payload.student_id,
        course_code=payload.course_code,
    )


@router.get(
    "/health",
    response_model=ModelHealthResponse,
    status_code=status.HTTP_200_OK,
    summary="Check AI Model Service health and loaded model status (Admin)",
)
async def get_model_health(current_admin: CurrentAdmin) -> ModelHealthResponse:
    """Retrieve operational status, active fail threshold, and metrics from upstream model service."""
    raw = await model_client.check_health()
    return ModelHealthResponse.model_validate(raw)


@router.post(
    "/course",
    response_model=CoursePredictionResponse,
    status_code=status.HTTP_200_OK,
    summary="Predict outcome and XAI factors for a single enrolled course",
)
async def predict_course(
    payload: PredictCourseRequest,
    current_user: CurrentUser,
    db_session_factory: SessionFactoryDep,
) -> CoursePredictionResponse:
    """Predict risk, expected score, GPA, and SHAP explanations for a single course enrollment."""
    await run_in_threadpool(
        _verify_student_prediction_access_and_exists,
        db_session_factory,
        current_user,
        payload.student_id,
    )

    prediction = await model_client.predict_course(
        student_id=payload.student_id,
        course_code=payload.course_code,
        semester_code=payload.semester_code,
    )

    enriched = await run_in_threadpool(
        _enrich_course_prediction_with_factory,
        db_session_factory,
        prediction,
        student_id=payload.student_id,
        course_code=payload.course_code,
    )
    return CoursePredictionResponse.model_validate(enriched)


@router.post(
    "/course/counterfactual",
    response_model=CourseCounterfactualResponse,
    status_code=status.HTTP_200_OK,
    summary="Compute constrained counterfactual recourse plans and 13-scenario pedagogical advice",
)
async def predict_course_counterfactual(
    payload: PredictCourseCounterfactualRequest,
    current_user: CurrentUser,
    db_session_factory: SessionFactoryDep,
) -> CourseCounterfactualResponse:
    """Compute minimal-effort feasible plans, exact final exam targets, and pedagogical advice."""
    enriched = await _fetch_enriched_counterfactual(payload, current_user, db_session_factory)
    return CourseCounterfactualResponse.model_validate(enriched)


@router.post(
    "/course/advise-ai",
    response_model=CourseAdviseAIResponse,
    status_code=status.HTTP_200_OK,
    summary="Generate on-demand grounded natural-language AI advice with cache and fallback",
)
async def advise_course_with_ai(
    payload: CourseAdviseAIRequest,
    current_user: CurrentUser,
    db_session_factory: SessionFactoryDep,
) -> CourseAdviseAIResponse:
    """Produce concise Vietnamese academic advice grounded in counterfactual numbers, cached by state hash."""
    enriched = await _fetch_enriched_counterfactual(
        payload,
        current_user,
        db_session_factory,
        check_ai_refresh_limit=payload.force_refresh,
    )
    advice_result = await generate_grounded_advice(
        None,
        enriched,
        force_refresh=payload.force_refresh,
        db_session_factory=db_session_factory,
    )
    return CourseAdviseAIResponse.model_validate(advice_result)


@router.get(
    "/students/{student_id}",
    response_model=StudentPredictionResponse,
    status_code=status.HTTP_200_OK,
    summary="Predict all courses in the active semester for a student (GET by student ID)",
)
async def get_student_term_prediction(
    student_id: str,
    current_user: CurrentUser,
    db_session_factory: SessionFactoryDep,
    semester_code: str | None = Query(
        default=None,
        description="Target academic semester (e.g. 'HK261'). If omitted, defaults to current active semester",
    ),
) -> StudentPredictionResponse:
    """Predict failure risk, expected GPA, and XAI factors for all courses enrolled by student in target semester."""
    await run_in_threadpool(
        _verify_student_prediction_access_and_exists,
        db_session_factory,
        current_user,
        student_id,
    )

    prediction = await model_client.predict_student(
        student_id=student_id,
        semester_code=semester_code,
    )

    enriched = await run_in_threadpool(
        _enrich_student_term_prediction_with_factory,
        db_session_factory,
        prediction,
        student_id=student_id,
        semester_code=semester_code,
    )
    return StudentPredictionResponse.model_validate(enriched)


@router.post(
    "/student",
    response_model=StudentPredictionResponse,
    status_code=status.HTTP_200_OK,
    summary="Predict all courses in the active semester for a student (POST payload)",
)
async def post_student_term_prediction(
    payload: PredictStudentRequest,
    current_user: CurrentUser,
    db_session_factory: SessionFactoryDep,
) -> StudentPredictionResponse:
    """Alternative POST endpoint accepting a JSON body to predict term outcome for a student."""
    return await get_student_term_prediction(
        student_id=payload.student_id,
        current_user=current_user,
        db_session_factory=db_session_factory,
        semester_code=payload.semester_code,
    )


@router.get(
    "/classes/{class_id}",
    response_model=ClassPredictionResponse,
    status_code=status.HTTP_200_OK,
    summary="Predict failure risks and batch analytics for an entire class (Lecturer / Admin)",
)
async def get_class_prediction(
    class_id: str,
    current_user: CurrentUser,
    db_session_factory: SessionFactoryDep,
    include_shap: bool = Query(
        default=True,
        description="Whether to include top SHAP explanatory risk factors per student",
    ),
) -> ClassPredictionResponse:
    """Predict risk, expected score, GPA, and class-level risk drivers for all enrolled students in a class."""
    if current_user.role not in {ROLE_ADMIN, ROLE_LECTURER}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: only lecturers and admins can access class-wide batch predictions",
        )

    class_meta = await run_in_threadpool(
        _get_class_meta_or_404_with_factory, db_session_factory, class_id
    )

    if current_user.role == ROLE_LECTURER and class_meta.get("lecturer_id") != current_user.user_code:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: lecturers can only access predictions for classes they teach",
        )

    prediction = await model_client.predict_class(class_id=class_id, include_shap=include_shap)

    enriched = await run_in_threadpool(
        _enrich_class_prediction_with_factory,
        db_session_factory,
        prediction,
        class_id=class_id,
        class_meta=class_meta,
    )
    return ClassPredictionResponse.model_validate(enriched)


@router.post(
    "/class",
    response_model=ClassPredictionResponse,
    status_code=status.HTTP_200_OK,
    summary="Predict risk and batch analytics for an entire class (POST payload)",
)
async def post_class_prediction(
    payload: PredictClassRequest,
    current_user: CurrentUser,
    db_session_factory: SessionFactoryDep,
) -> ClassPredictionResponse:
    """Alternative POST endpoint accepting a JSON body to predict class outcomes for lecturers/admins."""
    return await get_class_prediction(
        class_id=payload.class_id,
        current_user=current_user,
        db_session_factory=db_session_factory,
        include_shap=payload.include_shap,
    )


def _load_what_if_snapshot_with_access(
    db_session_factory: SessionFactory,
    current_user: User,
    student_id: str,
) -> dict[str, Any]:
    """Enforce allowlist RBAC, check student existence, and build live graduation What-If snapshot."""
    if current_user.role == ROLE_STUDENT:
        if student_id != current_user.user_code:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: students can only access their own prediction records",
            )
    elif current_user.role not in {ROLE_ADMIN, ROLE_LECTURER}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: insufficient permissions",
        )

    with db_session_factory() as db:
        if current_user.role == ROLE_LECTURER and not academic_class_repo.lecturer_teaches_student(
            db, lecturer_id=current_user.user_code, student_id=student_id
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access forbidden: lecturers can only access predictions for students in their classes",
            )
        if not student_repo.get_by_student_id(db, student_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Student '{student_id}' not found",
            )
        return academic_service.build_graduation_what_if_snapshot(db, student_id=student_id)


def _default_target_degree_gpa(current_cpa: float) -> float:
    """Select the next university degree classification CPA threshold above current CPA."""
    for milestone in (2.0, 2.5, 3.2, 3.6, 4.0):
        if current_cpa < milestone:
            return milestone
    return 4.0


def _build_what_if_base_payload(
    snapshot: dict[str, Any],
    *,
    target_degree_gpa: float,
    remaining_semesters: int,
    expected_remaining_gpa: float | None = None,
) -> dict[str, Any]:
    """Construct shared graduation What-If payload aligned with Model Service contracts."""
    uncompleted_payload = [
        {
            "course_code": uc["course_code"],
            "credits": float(uc["credits"]),
            "block_id": uc.get("block_id"),
            "recommended_semester": uc.get("recommended_semester"),
        }
        for uc in snapshot["uncompleted_courses"]
    ]
    payload: dict[str, Any] = {
        "student_id": snapshot["student_id"],
        "current_cpa": snapshot["current_cpa"],
        "accumulated_graded_credits": snapshot["accumulated_graded_credits"],
        "curriculum_total_credits": snapshot["graded_curriculum_total_credits"],
        "past_retake_credits": snapshot["past_retake_credits"],
        "target_degree_gpa": target_degree_gpa,
        "remaining_semesters": remaining_semesters,
        "uncompleted_courses": uncompleted_payload,
        "block_completed_credits": snapshot["block_completed_credits"],
    }
    if expected_remaining_gpa is not None:
        payload["expected_remaining_gpa"] = expected_remaining_gpa
    return payload


def _enrich_what_if_simulation(
    sim_result: dict[str, Any],
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Attach Vietnamese course names, block names, and source names onto spillover items."""
    course_meta_map: dict[str, dict[str, Any]] = snapshot.get("course_meta_map", {})
    block_meta_map: dict[str, dict[str, Any]] = snapshot.get("block_meta_map", {})

    enriched_details: list[dict[str, Any]] = []
    for item in sim_result.get("spillover_details", []):
        detail = dict(item)
        c_code = detail.get("course_code", "")
        c_meta = course_meta_map.get(c_code, {})
        block_id = detail.get("block_id") or c_meta.get("block_id")
        block_name_vi = c_meta.get("block_name_vi") or (
            block_meta_map.get(block_id, {}).get("block_name_vi") if block_id else None
        )
        detail["course_name"] = detail.get("course_name") or c_meta.get("course_name")
        if not detail.get("credits") and c_meta.get("credits"):
            detail["credits"] = float(c_meta["credits"])
        detail["block_id"] = block_id
        detail["block_name_vi"] = block_name_vi
        detail["source_course_names"] = [
            course_meta_map.get(src, {}).get("course_name") or src
            for src in detail.get("source_courses", [])
        ]
        enriched_details.append(detail)

    result = dict(sim_result)
    result["spillover_details"] = enriched_details
    return result


def _enrich_recommended_courses(
    selected_courses: list[dict[str, Any]],
    snapshot: dict[str, Any],
) -> list[dict[str, Any]]:
    """Attach course and knowledge block names onto recommended retake courses."""
    course_meta_map: dict[str, dict[str, Any]] = snapshot.get("course_meta_map", {})
    block_meta_map: dict[str, dict[str, Any]] = snapshot.get("block_meta_map", {})

    enriched: list[dict[str, Any]] = []
    for item in selected_courses:
        row = dict(item)
        c_meta = course_meta_map.get(row.get("course_code", ""), {})
        block_id = row.get("block_id") or c_meta.get("block_id")
        row["course_name"] = row.get("course_name") or c_meta.get("course_name")
        row["block_id"] = block_id
        row["block_name_vi"] = c_meta.get("block_name_vi") or (
            block_meta_map.get(block_id, {}).get("block_name_vi") if block_id else None
        )
        enriched.append(row)
    return enriched


@router.get(
    "/students/{student_id}/what-if/context",
    response_model=StudentWhatIfContextResponse,
    status_code=status.HTTP_200_OK,
    summary="Fetch live Graduation What-If academic context and baseline ML simulation",
)
async def get_student_graduation_what_if_context(
    student_id: str,
    current_user: CurrentUser,
    db_session_factory: SessionFactoryDep,
) -> StudentWhatIfContextResponse:
    """Aggregate student transcript context, completed/uncompleted courses, and baseline What-If forecast."""
    snapshot = await run_in_threadpool(
        _load_what_if_snapshot_with_access,
        db_session_factory,
        current_user,
        student_id,
    )

    baseline_simulation: dict[str, Any] | None = None
    if snapshot["is_eligible"]:
        upstream_payload = _build_what_if_base_payload(
            snapshot,
            target_degree_gpa=_default_target_degree_gpa(snapshot["current_cpa"]),
            remaining_semesters=snapshot["estimated_remaining_semesters"],
        )
        upstream_payload["course_improvements"] = []
        raw_sim = await model_client.simulate_graduation_what_if(upstream_payload)
        baseline_simulation = _enrich_what_if_simulation(raw_sim, snapshot)

    return StudentWhatIfContextResponse(
        student_id=snapshot["student_id"],
        is_eligible=snapshot["is_eligible"],
        ineligible_reason=snapshot["ineligible_reason"],
        current_cpa=snapshot["current_cpa"],
        accumulated_graded_credits=snapshot["accumulated_graded_credits"],
        total_passed_credits=snapshot["total_passed_credits"],
        curriculum_total_credits=snapshot["curriculum_total_credits"],
        remaining_new_credits=snapshot["remaining_new_credits"],
        past_retake_credits=snapshot["past_retake_credits"],
        is_graduated=snapshot["is_graduated"],
        estimated_remaining_semesters=snapshot["estimated_remaining_semesters"],
        completed_courses=snapshot["completed_courses"],
        uncompleted_courses_count=len(snapshot["uncompleted_courses"]),
        baseline_simulation=baseline_simulation,
    )


@router.post(
    "/student/what-if",
    response_model=StudentWhatIfSimulateResponse,
    status_code=status.HTTP_200_OK,
    summary="Simulate Graduation CPA, knowledge-block spillover, regulations, and ML feasibility",
)
async def simulate_student_graduation_what_if(
    payload: StudentWhatIfSimulateRequest,
    current_user: CurrentUser,
    db_session_factory: SessionFactoryDep,
) -> StudentWhatIfSimulateResponse:
    """Validate retake course selections against live DB records and simulate graduation trajectory."""
    snapshot = await run_in_threadpool(
        _load_what_if_snapshot_with_access,
        db_session_factory,
        current_user,
        payload.student_id,
    )
    if not snapshot["is_eligible"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=snapshot["ineligible_reason"]
            or "Sinh viên không đủ điều kiện giả lập lộ trình tốt nghiệp.",
        )

    completed_map = {item["course_code"]: item for item in snapshot["completed_courses"]}
    exempted_codes: set[str] = snapshot["exempted_course_codes"]
    seen_codes: set[str] = set()
    upstream_improvements: list[dict[str, Any]] = []

    for item in payload.course_improvements:
        code = item.course_code
        if code in seen_codes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Môn học '{code}' bị trùng lặp trong danh sách cải thiện.",
            )
        seen_codes.add(code)

        if code in exempted_codes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Môn '{code}' là môn miễn điểm (12.0), không thể chọn để học cải thiện.",
            )

        course_item = completed_map.get(code)
        if not course_item:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Môn '{code}' chưa được sinh viên hoàn thành có tính điểm.",
            )

        old_gpa4 = float(course_item["old_gpa4"])
        if item.new_gpa4 <= old_gpa4:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Điểm giả lập mới ({item.new_gpa4}) của môn '{code}' phải lớn hơn điểm hiện tại ({old_gpa4}).",
            )

        upstream_improvements.append(
            {
                "course_code": code,
                "credits": float(course_item["credits"]),
                "old_gpa4": old_gpa4,
                "new_gpa4": item.new_gpa4,
                "block_id": course_item.get("block_id"),
                "recommended_semester": course_item.get("recommended_semester"),
            }
        )

    upstream_payload = _build_what_if_base_payload(
        snapshot,
        target_degree_gpa=payload.target_degree_gpa,
        remaining_semesters=payload.remaining_semesters,
        expected_remaining_gpa=payload.expected_remaining_gpa,
    )
    upstream_payload["course_improvements"] = upstream_improvements

    raw_sim = await model_client.simulate_graduation_what_if(upstream_payload)
    enriched = _enrich_what_if_simulation(raw_sim, snapshot)
    return StudentWhatIfSimulateResponse.model_validate(enriched)


@router.post(
    "/student/what-if/recommend",
    response_model=StudentWhatIfRecommendResponse,
    status_code=status.HTTP_200_OK,
    summary="Recommend optimal retake courses within credit and retake regulations",
)
async def recommend_student_graduation_what_if(
    payload: StudentWhatIfRecommendRequest,
    current_user: CurrentUser,
    db_session_factory: SessionFactoryDep,
) -> StudentWhatIfRecommendResponse:
    """Solve minimal high-leverage retake plan via Model Service and enrich course/block metadata."""
    snapshot = await run_in_threadpool(
        _load_what_if_snapshot_with_access,
        db_session_factory,
        current_user,
        payload.student_id,
    )
    if not snapshot["is_eligible"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=snapshot["ineligible_reason"]
            or "Sinh viên không đủ điều kiện gợi ý lộ trình học cải thiện.",
        )

    candidate_courses = [
        {
            "course_code": c["course_code"],
            "credits": float(c["credits"]),
            "old_gpa4": c["old_gpa4"],
            "block_id": c.get("block_id"),
            "recommended_semester": c.get("recommended_semester"),
        }
        for c in snapshot["completed_courses"]
        if (payload.include_all_completed or c["is_improvable"])
        and c["old_gpa4"] < payload.assumed_retake_target_gpa4
    ]

    upstream_payload = _build_what_if_base_payload(
        snapshot,
        target_degree_gpa=payload.target_degree_gpa,
        remaining_semesters=payload.remaining_semesters,
    )
    upstream_payload["candidate_courses"] = candidate_courses
    upstream_payload["assumed_retake_target_gpa4"] = payload.assumed_retake_target_gpa4
    if payload.desired_max_remaining_gpa is not None:
        upstream_payload["desired_max_remaining_gpa"] = payload.desired_max_remaining_gpa

    raw_rec = await model_client.recommend_graduation_what_if(upstream_payload)
    enriched_rec = dict(raw_rec)
    enriched_rec["selected_courses"] = _enrich_recommended_courses(
        raw_rec.get("selected_courses", []), snapshot
    )
    enriched_rec["simulation"] = _enrich_what_if_simulation(
        raw_rec.get("simulation", {}), snapshot
    )
    return StudentWhatIfRecommendResponse.model_validate(enriched_rec)
