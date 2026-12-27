"""HTTP client for communicating with the external AI/ML Model Service.

Adheres strictly to .agent/rules/fastapi-backend.md (Rule 1 & Rule 6):
- Uses async def and a shared pooled httpx.AsyncClient for non-blocking network calls.
- Enforces explicit per-request timeouts and standard 503 Service Unavailable handling on failures.
"""

import logging
from typing import Any

import httpx
from fastapi import status

from app.core.config import settings
from app.core.exceptions import (
    AppException,
    EntityNotFoundError,
    ExternalServiceUnavailableError,
)

logger = logging.getLogger(__name__)


class ModelServiceClient:
    """Async client managing pooled HTTP communication with the ML Inference Service (serve.py)."""

    def __init__(self, base_url: str | None = None):
        self.base_url = (base_url or settings.MODEL_SERVICE_URL).rstrip("/")
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        """Return or lazily initialize a shared connection-pooled httpx.AsyncClient."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
            )
        return self._client

    async def aclose(self) -> None:
        """Close the shared HTTP connection pool gracefully on shutdown."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    @staticmethod
    def _safe_extract_detail(res: httpx.Response, fallback: str) -> str:
        """Safely extract error detail from upstream JSON without crashing on non-JSON bodies."""
        try:
            data = res.json()
            if isinstance(data, dict) and isinstance(data.get("detail"), str):
                return data["detail"]
        except ValueError:
            pass
        return fallback

    def _admin_headers(self) -> dict[str, str]:
        """Build X-Internal-Admin-Key header from current settings; fail closed if unconfigured."""
        admin_key = (settings.MODEL_SERVICE_ADMIN_KEY or "").strip()
        if not admin_key:
            raise ExternalServiceUnavailableError(
                "MODEL_SERVICE_ADMIN_KEY is not configured on backend."
            )
        return {"X-Internal-Admin-Key": admin_key}

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        admin_auth: bool = False,
        timeout: float,
        not_found_detail: str,
        unavailable_detail: str,
    ) -> dict[str, Any]:
        """Execute HTTP request against Model Service with uniform error and status mapping."""
        url = f"{self.base_url}{path}"
        client = self._get_client()
        try:
            request_kwargs: dict[str, Any] = {"json": json, "timeout": timeout}
            if headers is not None:
                request_kwargs["headers"] = headers
            res = await client.request(method, url, **request_kwargs)
            if res.status_code == status.HTTP_404_NOT_FOUND:
                detail = self._safe_extract_detail(res, not_found_detail)
                raise EntityNotFoundError(detail)
            if res.status_code == status.HTTP_409_CONFLICT:
                detail = self._safe_extract_detail(res, "Another ML job is already active.")
                raise AppException(
                    detail,
                    status_code=status.HTTP_409_CONFLICT,
                    error_code="ML_JOB_CONFLICT",
                )
            if res.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
                detail = self._safe_extract_detail(res, "Models not yet loaded into memory.")
                raise ExternalServiceUnavailableError(detail)
            if admin_auth and res.status_code == status.HTTP_401_UNAUTHORIZED:
                logger.critical(
                    "Model Service internal admin auth failed on %s %s; "
                    "verify MODEL_SERVICE_ADMIN_KEY matches INTERNAL_ADMIN_API_KEY.",
                    method,
                    path,
                )
                raise AppException(
                    "Model Service internal admin authentication failed. "
                    "Verify MODEL_SERVICE_ADMIN_KEY.",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    error_code="UPSTREAM_MODEL_AUTH_ERROR",
                )
            res.raise_for_status()
            return res.json()
        except AppException:
            raise
        except httpx.HTTPStatusError as e:
            upstream_status = e.response.status_code
            mapped_status = (
                upstream_status
                if upstream_status
                in {status.HTTP_400_BAD_REQUEST, status.HTTP_422_UNPROCESSABLE_CONTENT}
                else status.HTTP_502_BAD_GATEWAY
            )
            detail = self._safe_extract_detail(
                e.response,
                f"Model Service returned HTTP {upstream_status}",
            )
            logger.warning(
                "Model Service HTTP error on %s %s: upstream_status=%s mapped_status=%s detail=%s",
                method,
                path,
                upstream_status,
                mapped_status,
                detail,
            )
            raise AppException(
                f"Model Service error: {detail}",
                status_code=mapped_status,
                error_code="UPSTREAM_MODEL_ERROR",
            )
        except (httpx.RequestError, httpx.TimeoutException, ValueError) as e:
            logger.warning(
                "Model Service request failure on %s %s: %s (%s)",
                method,
                path,
                type(e).__name__,
                e,
            )
            raise ExternalServiceUnavailableError(unavailable_detail)

    async def _post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        headers: dict[str, str] | None = None,
        admin_auth: bool = False,
        timeout: float,
        not_found_detail: str,
    ) -> dict[str, Any]:
        """Execute POST request against Model Service with uniform error mapping."""
        return await self._request_json(
            "POST",
            path,
            json=payload,
            headers=headers,
            admin_auth=admin_auth,
            timeout=timeout,
            not_found_detail=not_found_detail,
            unavailable_detail=(
                "AI Model Service is unreachable or timed out. Please verify MODEL_SERVICE_URL is reachable."
            ),
        )

    async def check_health(self) -> dict[str, Any]:
        """Query the Model Service /health endpoint."""
        return await self._request_json(
            "GET",
            "/health",
            timeout=settings.MODEL_SERVICE_HEALTH_TIMEOUT_SECONDS,
            not_found_detail="Model Service health endpoint not found.",
            unavailable_detail=(
                "AI Model Service is currently unavailable. Please verify MODEL_SERVICE_URL is reachable."
            ),
        )

    async def predict_course(
        self,
        student_id: str,
        course_code: str,
        semester_code: str | None = None,
    ) -> dict[str, Any]:
        """Call POST /predict/course on Model Service."""
        payload: dict[str, Any] = {
            "student_id": str(student_id).strip(),
            "course_code": str(course_code).strip(),
        }
        if semester_code:
            payload["semester_code"] = str(semester_code).strip()

        return await self._post_json(
            "/predict/course",
            payload,
            timeout=settings.MODEL_SERVICE_TIMEOUT_SECONDS,
            not_found_detail="Student or course not found in model records.",
        )

    async def predict_course_counterfactual(
        self,
        student_id: str,
        course_code: str,
        *,
        semester_code: str | None = None,
        target_goal: str = "PASS",
        locked_components: list[str] | None = None,
        allow_improve_recorded_process: bool = True,
        what_if_marks: dict[str, float | None] | None = None,
    ) -> dict[str, Any]:
        """Call POST /predict/course/counterfactual on Model Service."""
        payload: dict[str, Any] = {
            "student_id": str(student_id).strip(),
            "course_code": str(course_code).strip(),
            "target_goal": target_goal,
            "allow_improve_recorded_process": allow_improve_recorded_process,
        }
        if semester_code:
            payload["semester_code"] = str(semester_code).strip()
        if locked_components is not None:
            payload["locked_components"] = locked_components
        if what_if_marks is not None:
            payload["what_if_marks"] = what_if_marks

        return await self._post_json(
            "/predict/course/counterfactual",
            payload,
            timeout=settings.MODEL_SERVICE_TIMEOUT_SECONDS,
            not_found_detail="Student or course not found in model records.",
        )

    async def predict_student(
        self,
        student_id: str,
        semester_code: str | None = None,
    ) -> dict[str, Any]:
        """Call POST /predict/student on Model Service."""
        payload: dict[str, Any] = {
            "student_id": str(student_id).strip(),
        }
        if semester_code:
            payload["semester_code"] = str(semester_code).strip()

        return await self._post_json(
            "/predict/student",
            payload,
            timeout=settings.MODEL_SERVICE_TIMEOUT_SECONDS,
            not_found_detail=f"Student '{student_id}' has no registered courses in target semester.",
        )

    async def predict_class(
        self,
        class_id: str,
        include_shap: bool = True,
    ) -> dict[str, Any]:
        """Call POST /predict/class on Model Service for batch class prediction and analytics."""
        payload: dict[str, Any] = {
            "class_id": str(class_id).strip(),
            "include_shap": include_shap,
        }
        return await self._post_json(
            "/predict/class",
            payload,
            timeout=settings.MODEL_SERVICE_CLASS_TIMEOUT_SECONDS,
            not_found_detail=f"Class '{class_id}' not found in enrollment records.",
        )

    async def simulate_graduation_what_if(
        self,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Call POST /predict/student/what-if on Model Service."""
        return await self._post_json(
            "/predict/student/what-if",
            payload,
            timeout=settings.MODEL_SERVICE_TIMEOUT_SECONDS,
            not_found_detail="Student graduation What-If context not found in model records.",
        )

    async def recommend_graduation_what_if(
        self,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Call POST /predict/student/what-if/recommend on Model Service."""
        return await self._post_json(
            "/predict/student/what-if/recommend",
            payload,
            timeout=settings.MODEL_SERVICE_TIMEOUT_SECONDS,
            not_found_detail="Student graduation What-If recommendation context not found in model records.",
        )

    async def trigger_sync(self, job_id: str) -> dict[str, Any]:
        """Trigger async Neon data sync via POST /internal/admin/sync."""
        headers = self._admin_headers()
        return await self._post_json(
            "/internal/admin/sync",
            {"job_id": str(job_id)},
            headers=headers,
            admin_auth=True,
            timeout=max(15.0, float(settings.MODEL_SERVICE_HEALTH_TIMEOUT_SECONDS)),
            not_found_detail="Model Service admin sync endpoint not found.",
        )

    async def trigger_retrain(
        self,
        job_id: str,
        *,
        sync_before_retrain: bool = True,
    ) -> dict[str, Any]:
        """Trigger async Tier 1 XGBoost + Tier 2 retrain via POST /internal/admin/retrain."""
        headers = self._admin_headers()
        return await self._post_json(
            "/internal/admin/retrain",
            {
                "job_id": str(job_id),
                "sync_before_retrain": bool(sync_before_retrain),
            },
            headers=headers,
            admin_auth=True,
            timeout=max(15.0, float(settings.MODEL_SERVICE_HEALTH_TIMEOUT_SECONDS)),
            not_found_detail="Model Service admin retrain endpoint not found.",
        )

    async def get_admin_job_status(self, job_id: str) -> dict[str, Any]:
        """Fetch remote job progress via GET /internal/admin/jobs/{job_id}."""
        headers = self._admin_headers()
        return await self._request_json(
            "GET",
            f"/internal/admin/jobs/{job_id}",
            headers=headers,
            admin_auth=True,
            timeout=max(10.0, float(settings.MODEL_SERVICE_HEALTH_TIMEOUT_SECONDS)),
            not_found_detail=f"Admin job '{job_id}' not found on Model Service.",
            unavailable_detail=(
                "AI Model Service is unreachable or timed out while polling job status."
            ),
        )

    async def trigger_reload(
        self,
        scope: str = "all",
        force: bool = False,
    ) -> dict[str, Any]:
        """Trigger zero-downtime hot-reload via POST /internal/admin/reload."""
        headers = self._admin_headers()
        return await self._post_json(
            "/internal/admin/reload",
            {"scope": scope, "force": bool(force)},
            headers=headers,
            admin_auth=True,
            timeout=max(30.0, float(settings.MODEL_SERVICE_TIMEOUT_SECONDS)),
            not_found_detail="Model Service admin reload endpoint not found.",
        )


model_client = ModelServiceClient()
