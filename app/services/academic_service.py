"""Academic service for student performance calculations and analytics.

Follows the layered architecture specified in .agent/rules/fastapi-backend.md.
"""

import math
import re
import unicodedata
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.curriculum import Curriculum, KnowledgeBlock, ProgramStructure
from app.models.enrollment import Enrollment
from app.models.student import Student
from app.repositories import (
    academic_class_repo,
    enrollment_repo,
    semester_repo,
    student_repo,
)


class AcademicService:
    """Service providing academic metrics, GPA calculations, and student warning evaluations."""

    @staticmethod
    def get_cumulative_gpa(
        db: Session,
        *,
        student_id: str,
        up_to_semester: str | None = None,
        only_passed: bool = True,
    ) -> float:
        """Calculate the cumulative GPA (4.0 scale) for a student.

        Args:
            db: Database session.
            student_id: Student code identifier.
            up_to_semester: Optional semester code boundary (e.g. 'HK142') to evaluate
                historical GPA at that point in time.
            only_passed: If True (default), includes only passed courses in the weighted
                average (standard degree completion calculation).

        Returns:
            Weighted Cumulative GPA rounded to 2 decimal places, or 0.0 if no courses.
        """
        return enrollment_repo.calculate_cumulative_gpa(
            db,
            student_id=student_id,
            up_to_semester=up_to_semester,
            only_passed=only_passed,
        )

    @staticmethod
    def get_semester_gpa(
        db: Session,
        *,
        student_id: str,
        semester_code: str,
    ) -> float:
        """Calculate the semester GPA (4.0 scale) for a student in a specific term.

        Args:
            db: Database session.
            student_id: Student code identifier.
            semester_code: Target semester (e.g. 'HK231').

        Returns:
            Weighted term GPA rounded to 2 decimal places, or 0.0 if no courses.
        """
        return enrollment_repo.calculate_semester_gpa(
            db,
            student_id=student_id,
            semester_code=semester_code,
        )

    @staticmethod
    def get_semester_gpa_history(
        db: Session,
        *,
        student_id: str,
    ) -> list[dict[str, Any]]:
        """Retrieve chronological semester-by-semester GPA and credit history for a student.

        Args:
            db: Database session.
            student_id: Student code identifier.

        Returns:
            List of dictionaries for each semester studied, containing:
            - semester_code
            - gpa (and semester_gpa): GPA of all classes/courses taken in that semester
            - attempted_credits
            - passed_credits
            - courses_count
        """
        return enrollment_repo.get_semester_gpa_history(db, student_id=student_id)

    @staticmethod
    def get_student_academic_summary(
        db: Session,
        *,
        student_id: str,
    ) -> dict[str, Any]:
        """Fetch comprehensive academic summary metrics for a student.

        Args:
            db: Database session.
            student_id: Student code identifier.

        Returns:
            Dictionary containing:
            - student_id
            - cumulative_gpa
            - total_passed_credits
            - total_attempted_credits
            - passed_courses_count
            - failed_courses_count
            - is_graduated: whether student passed graduation thesis (CO4337)
            - semester_gpas: list of per-semester GPA performance records
        """
        return enrollment_repo.get_full_academic_summary(db, student_id=student_id)

    @staticmethod
    def is_student_graduated(
        db: Session,
        *,
        student_id: str,
    ) -> bool:
        """Check if a student has successfully passed the graduation thesis (CO4337).

        Args:
            db: Database session.
            student_id: Student code identifier.

        Returns:
            True if student passed CO4337, otherwise False.
        """
        return enrollment_repo.is_student_graduated(db, student_id=student_id)

    @staticmethod
    def get_current_semester_code(db: Session) -> str:
        """Resolve current active semester code, defaulting to 'HK261' if not configured."""
        active_semester = semester_repo.get_active_semester(db)
        return active_semester.semester_code if active_semester else "HK261"

    @staticmethod
    def get_student_current_courses(
        db: Session,
        *,
        student_id: str,
        semester_code: str | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Fetch all courses enrolled by a student in the current active semester.

        Args:
            db: Database session.
            student_id: Student code identifier.
            semester_code: Target semester code. If None, resolves active semester from database.

        Returns:
            Tuple of (semester_code, list of course enrollment details).
        """
        target_term = semester_code or AcademicService.get_current_semester_code(db)
        courses = enrollment_repo.get_student_semester_courses(
            db,
            student_id=student_id,
            semester_code=target_term,
        )
        return target_term, courses

    @staticmethod
    def get_lecturer_current_classes(
        db: Session,
        *,
        lecturer_id: str,
        semester_code: str | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Fetch all classes taught by a lecturer in the current active semester.

        Args:
            db: Database session.
            lecturer_id: Lecturer staff code identifier.
            semester_code: Optional semester code. If omitted, uses active semester.

        Returns:
            Tuple of (semester_code, list of class records with course and student count details).
        """
        target_term = semester_code or AcademicService.get_current_semester_code(db)
        classes = academic_class_repo.get_classes_by_lecturer_and_semester(
            db,
            lecturer_id=lecturer_id,
            semester_code=target_term,
        )
        return target_term, classes

    @staticmethod
    def _parse_recommended_semester(value: str | int | float | None) -> float | None:
        """Parse recommended_semester strings such as 'HK3' or numeric values to float."""
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        cleaned = str(value).strip()
        if not cleaned:
            return None
        match = re.search(r"(\d+(?:\.\d+)?)", cleaned)
        return float(match.group(1)) if match else None

    @staticmethod
    def _normalize_text(value: str | None) -> str:
        """Fold Vietnamese diacritics and case for resilient cohort/major matching."""
        if not value:
            return ""
        text = value.replace("đ", "d").replace("Đ", "D")
        text = unicodedata.normalize("NFKD", text)
        text = "".join(ch for ch in text if not unicodedata.combining(ch))
        return " ".join(text.lower().split())

    @staticmethod
    def _resolve_student_curriculum(db: Session, student: Student) -> Curriculum | None:
        """Match student cohort/major to a Curriculum record with cohort-level fallback."""
        candidates = list(
            db.scalars(
                select(Curriculum)
                .where(Curriculum.cohort == student.cohort)
                .order_by(Curriculum.curriculum_id)
            ).all()
        )
        if not candidates:
            return None

        student_major_raw = (student.major or "").strip().lower()
        student_major_norm = AcademicService._normalize_text(student.major)

        for curr in candidates:
            if student_major_raw in {
                (curr.major_code or "").strip().lower(),
                (curr.major_name or "").strip().lower(),
                curr.curriculum_id.strip().lower(),
            }:
                return curr

        for curr in candidates:
            if student_major_norm and student_major_norm in {
                AcademicService._normalize_text(curr.major_name),
                AcademicService._normalize_text(curr.major_code),
                AcademicService._normalize_text(curr.curriculum_id),
            }:
                return curr

        return candidates[0]

    @staticmethod
    def build_graduation_what_if_snapshot(
        db: Session,
        *,
        student_id: str,
    ) -> dict[str, Any]:
        """Aggregate live transcript, exemption rules, curriculum blocks, and metadata for graduation What-If."""
        student = student_repo.get_by_student_id(db, student_id)
        if not student:
            raise ValueError(f"Student '{student_id}' not found")

        curriculum = AcademicService._resolve_student_curriculum(db, student)
        curriculum_total_credits = (
            float(curriculum.total_credits)
            if (curriculum and curriculum.total_credits and curriculum.total_credits > 0)
            else 128.0
        )

        # Load knowledge blocks and curriculum program structures without N+1 queries
        blocks = list(db.scalars(select(KnowledgeBlock)).all())
        block_meta_map: dict[str, dict[str, Any]] = {
            kb.block_id: {
                "block_id": kb.block_id,
                "block_code": kb.block_code,
                "block_name_vi": kb.block_name_vi,
            }
            for kb in blocks
        }

        program_structures: list[ProgramStructure] = []
        if curriculum:
            program_structures = list(
                db.scalars(
                    select(ProgramStructure)
                    .options(
                        selectinload(ProgramStructure.knowledge_block),
                        selectinload(ProgramStructure.course),
                    )
                    .where(ProgramStructure.curriculum_id == curriculum.curriculum_id)
                    .order_by(ProgramStructure.structure_id)
                ).all()
            )

        course_meta_map: dict[str, dict[str, Any]] = {}
        structure_order: list[str] = []
        student_spec_norm = AcademicService._normalize_text(student.specialization)

        for ps in program_structures:
            if not ps.course_code:
                continue
            code = ps.course_code
            ps_credits = int(
                ps.credits
                if ps.credits is not None
                else (ps.course.credits if ps.course and ps.course.credits is not None else 0)
            )
            block_id = ps.block_id
            block_name_vi = None
            if ps.knowledge_block is not None:
                block_name_vi = ps.knowledge_block.block_name_vi
            elif block_id and block_id in block_meta_map:
                block_name_vi = block_meta_map[block_id]["block_name_vi"]

            entry = {
                "course_code": code,
                "course_name": ps.course.course_name if ps.course else None,
                "credits": ps_credits,
                "block_id": block_id,
                "block_name_vi": block_name_vi,
                "recommended_semester": AcademicService._parse_recommended_semester(
                    ps.recommended_semester
                ),
            }

            if code not in course_meta_map:
                course_meta_map[code] = entry
                structure_order.append(code)
            elif student_spec_norm and AcademicService._normalize_text(ps.specialization) == student_spec_norm:
                course_meta_map[code] = entry

        # Load student enrollments joined with course catalog in a single query
        enrollments = list(
            db.scalars(
                select(Enrollment)
                .options(selectinload(Enrollment.course))
                .where(Enrollment.student_id == student_id)
                .order_by(Enrollment.semester_code)
            ).all()
        )

        is_graduated = False
        attempts_by_course: dict[str, list[Enrollment]] = {}
        passed_by_course: dict[str, dict[str, Any]] = {}
        exempted_course_codes: set[str] = set()

        for enr in enrollments:
            status_lower = (enr.status or "").strip().lower()
            if status_lower in {"dropped", "withdrawn"}:
                continue
            if enr.passed is None or not enr.course_code:
                continue

            code = enr.course_code
            course_obj = enr.course
            enr_credits = int(course_obj.credits) if course_obj and course_obj.credits else 0

            # Enrich in-memory lookup map for courses outside program_structures
            if code not in course_meta_map:
                course_meta_map[code] = {
                    "course_code": code,
                    "course_name": course_obj.course_name if course_obj else None,
                    "credits": enr_credits,
                    "block_id": None,
                    "block_name_vi": None,
                    "recommended_semester": None,
                }
            elif course_obj:
                if not course_meta_map[code].get("course_name"):
                    course_meta_map[code]["course_name"] = course_obj.course_name
                if not course_meta_map[code].get("credits") and enr_credits > 0:
                    course_meta_map[code]["credits"] = enr_credits

            credits = int(course_meta_map[code].get("credits") or enr_credits or 0)
            attempts_by_course.setdefault(code, []).append(enr)

            if enr.passed:
                if code == "CO4337":
                    is_graduated = True
                if credits <= 0:
                    continue

                is_exempted = (
                    (enr.final_score == 12.0)
                    or (status_lower == "exempted")
                    or (enr.gpa_4 is None)
                )
                eff_gpa = None if is_exempted else float(enr.gpa_4)

                prev = passed_by_course.get(code)
                if prev is None:
                    passed_by_course[code] = {
                        "gpa_4": eff_gpa,
                        "credits": credits,
                        "letter_grade": enr.letter_grade,
                    }
                else:
                    prev_gpa = prev["gpa_4"]
                    if eff_gpa is not None and (prev_gpa is None or eff_gpa > prev_gpa):
                        passed_by_course[code] = {
                            "gpa_4": eff_gpa,
                            "credits": max(credits, prev["credits"]),
                            "letter_grade": enr.letter_grade,
                        }
                    elif prev["credits"] < credits:
                        prev["credits"] = credits

        # Calculate past retake credits across all settled attempts without double-counting
        past_retake_credits = 0.0
        for code, attempts in attempts_by_course.items():
            creds = int(course_meta_map.get(code, {}).get("credits") or 0)
            if creds <= 0:
                continue
            retake_flags = sum(1 for item in attempts if item.retaken)
            extra_attempts = max(0, len(attempts) - 1)
            past_retake_credits += float(max(retake_flags, extra_attempts) * creds)

        for code, passed_info in passed_by_course.items():
            if passed_info["gpa_4"] is None:
                exempted_course_codes.add(code)

        total_passed_credits = float(sum(item["credits"] for item in passed_by_course.values()))
        exempted_credits = float(
            sum(
                item["credits"]
                for item in passed_by_course.values()
                if item["gpa_4"] is None and item["credits"] > 0
            )
        )
        graded_passed = {
            code: item
            for code, item in passed_by_course.items()
            if item["gpa_4"] is not None and item["credits"] > 0
        }
        accumulated_graded_credits = float(sum(item["credits"] for item in graded_passed.values()))
        graded_curriculum_total_credits = max(
            accumulated_graded_credits, curriculum_total_credits - exempted_credits
        )
        weighted_points = sum(item["gpa_4"] * item["credits"] for item in graded_passed.values())
        current_cpa = (
            round(weighted_points / accumulated_graded_credits, 2)
            if accumulated_graded_credits > 0
            else 0.0
        )

        remaining_new_credits = round(max(0.0, curriculum_total_credits - total_passed_credits), 2)
        estimated_remaining_semesters = (
            max(1, min(8, math.ceil(remaining_new_credits / 18.0)))
            if remaining_new_credits > 0
            else 1
        )

        block_completed_credits: dict[str, float] = {}
        completed_courses: list[dict[str, Any]] = []
        for code, item in graded_passed.items():
            meta = course_meta_map.get(code, {})
            credits = int(item["credits"])
            old_gpa4 = float(item["gpa_4"])
            block_id = meta.get("block_id")
            if block_id:
                block_completed_credits[block_id] = block_completed_credits.get(block_id, 0.0) + float(
                    credits
                )

            max_direct_cpa_gain = (
                round(((4.0 - old_gpa4) * credits) / accumulated_graded_credits, 4)
                if accumulated_graded_credits > 0 and old_gpa4 < 4.0
                else 0.0
            )
            completed_courses.append(
                {
                    "course_code": code,
                    "course_name": meta.get("course_name"),
                    "credits": credits,
                    "old_gpa4": old_gpa4,
                    "letter_grade": item.get("letter_grade"),
                    "block_id": block_id,
                    "block_name_vi": meta.get("block_name_vi"),
                    "recommended_semester": meta.get("recommended_semester"),
                    "is_improvable": old_gpa4 <= 2.5,
                    "max_direct_cpa_gain": max_direct_cpa_gain,
                }
            )

        completed_courses.sort(
            key=lambda item: (-item["max_direct_cpa_gain"], item["course_code"])
        )

        uncompleted_courses: list[dict[str, Any]] = []
        for code in structure_order:
            if code in passed_by_course:
                continue
            meta = course_meta_map[code]
            if (meta.get("credits") or 0) <= 0:
                continue
            uncompleted_courses.append(
                {
                    "course_code": code,
                    "course_name": meta.get("course_name"),
                    "credits": int(meta["credits"]),
                    "block_id": meta.get("block_id"),
                    "block_name_vi": meta.get("block_name_vi"),
                    "recommended_semester": meta.get("recommended_semester"),
                }
            )

        if is_graduated:
            is_eligible = False
            ineligible_reason = "Sinh viên đã hoàn thành đồ án tốt nghiệp (CO4337) và đủ điều kiện tốt nghiệp."
        elif accumulated_graded_credits <= 0:
            is_eligible = False
            ineligible_reason = (
                "Sinh viên chưa có học phần tích lũy có tính điểm để giả lập lộ trình tốt nghiệp."
            )
        else:
            is_eligible = True
            ineligible_reason = None

        return {
            "student_id": student_id,
            "curriculum_id": curriculum.curriculum_id if curriculum else None,
            "is_eligible": is_eligible,
            "ineligible_reason": ineligible_reason,
            "current_cpa": current_cpa,
            "accumulated_graded_credits": accumulated_graded_credits,
            "total_passed_credits": total_passed_credits,
            "exempted_credits": exempted_credits,
            "curriculum_total_credits": curriculum_total_credits,
            "graded_curriculum_total_credits": graded_curriculum_total_credits,
            "remaining_new_credits": remaining_new_credits,
            "past_retake_credits": past_retake_credits,
            "is_graduated": is_graduated,
            "estimated_remaining_semesters": estimated_remaining_semesters,
            "block_completed_credits": block_completed_credits,
            "completed_courses": completed_courses,
            "uncompleted_courses": uncompleted_courses,
            "exempted_course_codes": exempted_course_codes,
            "course_meta_map": course_meta_map,
            "block_meta_map": block_meta_map,
        }


academic_service = AcademicService()

