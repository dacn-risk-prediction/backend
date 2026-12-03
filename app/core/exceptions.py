"""Domain exceptions and standardized enterprise global FastAPI exception handlers.

Follows .agent/rules/fastapi-backend.md (Directory Structure: app/core/exceptions.py).
Preserves top-level `detail` for backward compatibility while attaching a structured
`error` envelope (`code`, `message`, `status`, `path`, `timestamp`, `details`).
"""

from datetime import datetime, timezone
import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

_HTTP_STATUS_ERROR_CODES: dict[int, str] = {
    status.HTTP_400_BAD_REQUEST: "BAD_REQUEST",
    status.HTTP_401_UNAUTHORIZED: "UNAUTHORIZED",
    status.HTTP_403_FORBIDDEN: "FORBIDDEN",
    status.HTTP_404_NOT_FOUND: "NOT_FOUND",
    status.HTTP_405_METHOD_NOT_ALLOWED: "METHOD_NOT_ALLOWED",
    status.HTTP_409_CONFLICT: "CONFLICT",
    status.HTTP_422_UNPROCESSABLE_CONTENT: "VALIDATION_ERROR",
    status.HTTP_429_TOO_MANY_REQUESTS: "RATE_LIMIT_EXCEEDED",
    status.HTTP_503_SERVICE_UNAVAILABLE: "SERVICE_UNAVAILABLE",
}


class AppException(Exception):
    """Base domain exception with HTTP status code, machine-readable error_code, and optional details."""

    default_error_code: str = "APP_ERROR"

    def __init__(
        self,
        detail: str,
        *,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        error_code: str | None = None,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.detail = detail
        self.status_code = status_code
        self.error_code = error_code or self.default_error_code
        self.details = details
        self.headers = headers
        super().__init__(detail)


class EntityNotFoundError(AppException):
    """Raised when a requested domain entity does not exist."""

    default_error_code = "ENTITY_NOT_FOUND"

    def __init__(
        self,
        detail: str = "Requested resource not found",
        *,
        error_code: str | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(
            detail=detail,
            status_code=status.HTTP_404_NOT_FOUND,
            error_code=error_code,
            details=details,
        )


class EntityAlreadyExistsError(AppException):
    """Raised when creating an entity violates a uniqueness constraint."""

    default_error_code = "ENTITY_ALREADY_EXISTS"

    def __init__(
        self,
        detail: str = "Resource already exists",
        *,
        error_code: str | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(
            detail=detail,
            status_code=status.HTTP_409_CONFLICT,
            error_code=error_code,
            details=details,
        )


class ForbiddenError(AppException):
    """Raised when an authenticated user lacks role or resource ownership rights."""

    default_error_code = "FORBIDDEN"

    def __init__(
        self,
        detail: str = "Access forbidden",
        *,
        error_code: str | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(
            detail=detail,
            status_code=status.HTTP_403_FORBIDDEN,
            error_code=error_code,
            details=details,
        )


class BusinessRuleError(AppException):
    """Raised when a request violates an academic or domain business rule."""

    default_error_code = "BUSINESS_RULE_VIOLATION"

    def __init__(
        self,
        detail: str = "Invalid operation",
        *,
        error_code: str | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(
            detail=detail,
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code=error_code,
            details=details,
        )


class ExternalServiceUnavailableError(AppException):
    """Raised when an upstream microservice (e.g. AI Model Service) is unavailable."""

    default_error_code = "EXTERNAL_SERVICE_UNAVAILABLE"

    def __init__(
        self,
        detail: str = "Upstream service unavailable",
        *,
        error_code: str | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(
            detail=detail,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code=error_code,
            details=details,
        )


def _build_error_payload(
    request: Request,
    *,
    status_code: int,
    error_code: str,
    message: str,
    detail: Any,
    details: Any = None,
) -> dict[str, Any]:
    """Build unified error JSON keeping `detail` compatible with FastAPI/Frontend clients."""
    return {
        "detail": detail,
        "error": {
            "code": error_code,
            "message": message,
            "status": status_code,
            "path": request.url.path,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "details": details,
        },
    }


def register_exception_handlers(app: FastAPI) -> None:
    """Attach global handlers converting domain, HTTP, validation, and DB exceptions into JSON."""

    @app.exception_handler(AppException)
    async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_build_error_payload(
                request,
                status_code=exc.status_code,
                error_code=exc.error_code,
                message=exc.detail,
                detail=exc.detail,
                details=exc.details,
            ),
            headers=exc.headers,
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        error_code = _HTTP_STATUS_ERROR_CODES.get(exc.status_code, f"HTTP_{exc.status_code}")
        message = exc.detail if isinstance(exc.detail, str) else "HTTP error"
        return JSONResponse(
            status_code=exc.status_code,
            content=_build_error_payload(
                request,
                status_code=exc.status_code,
                error_code=error_code,
                message=message,
                detail=exc.detail,
            ),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        raw_errors = jsonable_encoder(exc.errors())
        field_details = [
            {
                "field": ".".join(str(loc) for loc in err.get("loc", ())),
                "message": err.get("msg", "Invalid value"),
                "type": err.get("type", "validation_error"),
            }
            for err in raw_errors
        ]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=_build_error_payload(
                request,
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="VALIDATION_ERROR",
                message="Request validation failed",
                detail=raw_errors,
                details=field_details,
            ),
        )

    @app.exception_handler(IntegrityError)
    async def integrity_error_handler(request: Request, exc: IntegrityError) -> JSONResponse:
        logger.warning(
            "Database integrity error on %s %s: %s",
            request.method,
            request.url.path,
            exc.orig or exc,
        )
        message = "Database constraint violation: duplicate or referenced record conflict"
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=_build_error_payload(
                request,
                status_code=status.HTTP_409_CONFLICT,
                error_code="DATABASE_INTEGRITY_ERROR",
                message=message,
                detail=message,
            ),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        logger.exception(
            "Unhandled exception on %s %s: %s",
            request.method,
            request.url.path,
            exc,
        )
        message = "Internal server error"
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=_build_error_payload(
                request,
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="INTERNAL_SERVER_ERROR",
                message=message,
                detail=message,
            ),
        )
