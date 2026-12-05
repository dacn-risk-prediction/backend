from datetime import datetime, timezone
import hmac
import json
import logging
import uuid
from urllib.parse import parse_qs

import jwt
from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from app.api.deps import CurrentUser, SessionDep, SessionFactoryDep
from app.core.config import settings
from app.core.exceptions import ForbiddenError
from app.core.rate_limit import (
    get_client_ip,
    login_rate_limiter,
    refresh_rate_limiter,
)
from app.core.security import (
    TOKEN_TYPE_REFRESH,
    create_access_token,
    decode_token,
    hash_token,
    issue_refresh_token,
    verify_password,
)
from app.repositories import refresh_token_repo, user_repo
from app.schemas.user import LogoutResponse, Token, UserLogin

logger = logging.getLogger(__name__)

router = APIRouter()


def _ensure_utc(dt: datetime) -> datetime:
    """Normalize naive timestamps (e.g. SQLite in tests) to timezone-aware UTC."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _set_refresh_cookie(response: Response, refresh_token: str) -> None:
    """Attach the refresh token as a strict HttpOnly cookie scoped to auth endpoints."""
    cookie_kwargs: dict[str, object] = {
        "key": settings.REFRESH_COOKIE_NAME,
        "value": refresh_token,
        "max_age": settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        "path": settings.REFRESH_COOKIE_PATH,
        "httponly": True,
        "secure": settings.refresh_cookie_secure_effective,
        "samesite": settings.REFRESH_COOKIE_SAMESITE,
    }
    if settings.REFRESH_COOKIE_DOMAIN:
        cookie_kwargs["domain"] = settings.REFRESH_COOKIE_DOMAIN
    response.set_cookie(**cookie_kwargs)


def _clear_refresh_cookie(response: Response) -> None:
    """Expire and remove the refresh token cookie using identical scope attributes."""
    delete_kwargs: dict[str, object] = {
        "key": settings.REFRESH_COOKIE_NAME,
        "path": settings.REFRESH_COOKIE_PATH,
        "httponly": True,
        "secure": settings.refresh_cookie_secure_effective,
        "samesite": settings.REFRESH_COOKIE_SAMESITE,
    }
    if settings.REFRESH_COOKIE_DOMAIN:
        delete_kwargs["domain"] = settings.REFRESH_COOKIE_DOMAIN
    response.delete_cookie(**delete_kwargs)


def _unauthorized_and_clear_cookie(detail: str) -> HTTPException:
    """Build a 401 HTTPException whose response headers also purge any stale refresh cookie."""
    tmp = Response()
    _clear_refresh_cookie(tmp)
    headers: dict[str, str] = {"WWW-Authenticate": "Bearer"}
    set_cookie_header = tmp.headers.get("set-cookie")
    if set_cookie_header:
        headers["Set-Cookie"] = set_cookie_header
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers=headers,
    )


def _verify_csrf(request: Request) -> None:
    """Protect cookie-authenticated endpoints against cross-site request forgery.

    Requires:
    1. Non-empty `X-Requested-With` custom header (cannot be forged by cross-site forms).
    2. If `Origin` header is present, it must match `BACKEND_CORS_ORIGINS` or this service's origin.
    """
    if not (request.headers.get("x-requested-with") or "").strip():
        raise ForbiddenError(
            "Missing required CSRF protection header (X-Requested-With).",
            error_code="CSRF_HEADER_MISSING",
        )

    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin:
        return

    allowed_origins = {o.strip().rstrip("/") for o in settings.BACKEND_CORS_ORIGINS if o.strip()}
    host = (request.headers.get("host") or "").strip()
    if host:
        forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        scheme = forwarded_proto or request.url.scheme
        allowed_origins.add(f"{scheme}://{host}")

    if origin not in allowed_origins:
        logger.warning("Blocked cookie-auth request from disallowed origin=%s", origin)
        raise ForbiddenError(
            "Origin not allowed for cookie-authenticated endpoint.",
            error_code="CSRF_ORIGIN_FORBIDDEN",
        )


async def _parse_login_credentials(request: Request) -> UserLogin:
    """Accept both JSON (UserLogin) and OAuth2 form-urlencoded (Swagger Authorize)."""
    content_type = (request.headers.get("content-type") or "").lower()
    raw_body = await request.body()

    if "application/x-www-form-urlencoded" in content_type:
        parsed = parse_qs(raw_body.decode("utf-8", errors="replace"), keep_blank_values=True)
        email = (parsed.get("username") or parsed.get("email") or [""])[0]
        password = (parsed.get("password") or [""])[0]
        data = {"email": email, "password": password}
    else:
        try:
            data = json.loads(raw_body) if raw_body else {}
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid JSON request body",
            ) from exc

    try:
        return UserLogin.model_validate(data)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc


def _authenticate_and_create_session(
    db_session_factory,
    login_in: UserLogin,
    *,
    user_agent: str | None,
    ip_address: str | None,
) -> tuple[str, str]:
    """Verify credentials, persist a new refresh token family in DB, and return (access, refresh)."""
    with db_session_factory() as db:
        user = user_repo.get_by_email(db, login_in.email)
        if not user or not verify_password(login_in.password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect email or password",
                headers={"WWW-Authenticate": "Bearer"},
            )

        access_token = create_access_token(subject=user.id, role=user.role)
        issued_refresh = issue_refresh_token(subject=user.id, role=user.role)
        refresh_token_repo.create(
            db,
            jti=issued_refresh.jti,
            family_id=issued_refresh.family_id,
            user_id=user.id,
            token_hash=issued_refresh.token_hash,
            expires_at=issued_refresh.expires_at,
            user_agent=user_agent,
            ip_address=ip_address,
        )
        return access_token, issued_refresh.token


@router.post(
    "/login",
    response_model=Token,
    status_code=status.HTTP_200_OK,
    summary="User login with email and password",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": UserLogin.model_json_schema(),
                }
            },
        }
    },
)
async def login(
    request: Request,
    response: Response,
    db_session_factory: SessionFactoryDep,
):
    """Authenticate credentials, set HttpOnly refresh cookie, and return short-lived access token."""
    client_ip = get_client_ip(request)
    login_rate_limiter.check(client_ip)
    login_in = await _parse_login_credentials(request)
    user_agent = request.headers.get("user-agent")

    access_token, refresh_token = await run_in_threadpool(
        _authenticate_and_create_session,
        db_session_factory,
        login_in,
        user_agent=user_agent,
        ip_address=client_ip,
    )

    _set_refresh_cookie(response, refresh_token)
    return Token(
        access_token=access_token,
        token_type="bearer",
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.post(
    "/refresh",
    response_model=Token,
    status_code=status.HTTP_200_OK,
    summary="Rotate HttpOnly refresh cookie and issue a fresh in-memory access token",
)
def refresh_token(
    request: Request,
    response: Response,
    db: SessionDep,
):
    """Validate stateful HttpOnly refresh cookie, enforce single-use rotation, and detect reuse."""
    client_ip = get_client_ip(request)
    refresh_rate_limiter.check(client_ip)
    _verify_csrf(request)

    raw_refresh_token = request.cookies.get(settings.REFRESH_COOKIE_NAME)
    if not raw_refresh_token:
        raise _unauthorized_and_clear_cookie("Missing refresh token cookie")

    try:
        payload = decode_token(raw_refresh_token)
    except jwt.PyJWTError:
        raise _unauthorized_and_clear_cookie("Could not validate refresh token")

    # Strictly enforce token type (Prevent Token Confusion)
    if payload.get("type") != TOKEN_TYPE_REFRESH:
        raise _unauthorized_and_clear_cookie("Invalid token type: expected refresh token")

    try:
        user_uuid = uuid.UUID(str(payload.get("sub") or ""))
        jti_uuid = uuid.UUID(str(payload.get("jti") or ""))
        family_uuid = uuid.UUID(str(payload.get("fid") or ""))
    except (ValueError, TypeError):
        raise _unauthorized_and_clear_cookie("Could not validate refresh token")

    stored = refresh_token_repo.get_by_jti(db, jti_uuid)
    if not stored:
        raise _unauthorized_and_clear_cookie("Refresh token session not found")

    if (
        stored.user_id != user_uuid
        or stored.family_id != family_uuid
        or not hmac.compare_digest(stored.token_hash, hash_token(raw_refresh_token))
    ):
        logger.warning(
            "Refresh token integrity mismatch for user=%s family=%s jti=%s; revoking family",
            stored.user_id,
            stored.family_id,
            stored.jti,
        )
        refresh_token_repo.revoke_family(db, stored.family_id)
        raise _unauthorized_and_clear_cookie("Could not validate refresh token")

    # Reuse detection: an already rotated or revoked token was replayed -> revoke entire family
    if stored.revoked_at is not None or stored.replaced_by_jti is not None:
        logger.warning(
            "Refresh token reuse detected for user=%s family=%s jti=%s; revoking entire family",
            stored.user_id,
            stored.family_id,
            stored.jti,
        )
        refresh_token_repo.revoke_family(db, stored.family_id)
        raise _unauthorized_and_clear_cookie(
            "Refresh token reuse detected. Session revoked; please sign in again."
        )

    now = datetime.now(timezone.utc)
    if _ensure_utc(stored.expires_at) <= now:
        refresh_token_repo.revoke_family(db, stored.family_id, now=now)
        raise _unauthorized_and_clear_cookie("Refresh token has expired")

    # Verify user still exists in the database
    user = user_repo.get_by_id(db, user_uuid)
    if not user:
        refresh_token_repo.revoke_family(db, stored.family_id, now=now)
        raise _unauthorized_and_clear_cookie("User no longer exists or is inactive")

    new_access_token = create_access_token(subject=user.id, role=user.role)
    issued_refresh = issue_refresh_token(
        subject=user.id,
        role=user.role,
        family_id=stored.family_id,
    )

    rotated = refresh_token_repo.rotate(
        db,
        current_token=stored,
        new_jti=issued_refresh.jti,
        new_token_hash=issued_refresh.token_hash,
        new_expires_at=issued_refresh.expires_at,
        user_agent=request.headers.get("user-agent"),
        ip_address=client_ip,
        now=now,
    )
    if rotated is None:
        # Concurrent rotation race -> treat as reuse and revoke entire session family
        logger.warning(
            "Concurrent refresh token rotation race for user=%s family=%s jti=%s; revoking family",
            stored.user_id,
            stored.family_id,
            stored.jti,
        )
        refresh_token_repo.revoke_family(db, stored.family_id, now=now)
        raise _unauthorized_and_clear_cookie(
            "Refresh token reuse detected. Session revoked; please sign in again."
        )

    _set_refresh_cookie(response, issued_refresh.token)
    return Token(
        access_token=new_access_token,
        token_type="bearer",
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.post(
    "/logout",
    response_model=LogoutResponse,
    status_code=status.HTTP_200_OK,
    summary="Revoke current refresh token family and clear HttpOnly cookie",
)
def logout(
    request: Request,
    response: Response,
    db: SessionDep,
):
    """Revoke the current browser session's refresh token family in DB and clear the cookie."""
    _verify_csrf(request)

    raw_refresh_token = request.cookies.get(settings.REFRESH_COOKIE_NAME)
    if raw_refresh_token:
        try:
            payload = decode_token(raw_refresh_token)
            if payload.get("type") == TOKEN_TYPE_REFRESH and payload.get("jti"):
                jti_uuid = uuid.UUID(str(payload["jti"]))
                stored = refresh_token_repo.get_by_jti(db, jti_uuid)
                if stored and hmac.compare_digest(stored.token_hash, hash_token(raw_refresh_token)):
                    refresh_token_repo.revoke_family(db, stored.family_id)
        except (jwt.PyJWTError, ValueError, TypeError):
            pass

    _clear_refresh_cookie(response)
    return LogoutResponse(message="Logged out successfully")


@router.post(
    "/logout-all",
    response_model=LogoutResponse,
    status_code=status.HTTP_200_OK,
    summary="Revoke all active refresh token sessions for the current user",
)
def logout_all(
    response: Response,
    current_user: CurrentUser,
    db: SessionDep,
):
    """Revoke every active refresh token session across all devices for the authenticated user."""
    revoked_count = refresh_token_repo.revoke_all_for_user(db, current_user.id)
    _clear_refresh_cookie(response)
    return LogoutResponse(
        message="Logged out from all sessions",
        revoked_sessions=revoked_count,
    )
