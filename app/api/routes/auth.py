import json
import uuid
from urllib.parse import parse_qs

import jwt
from fastapi import APIRouter, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from pydantic import ValidationError

from app.api.deps import SessionDep, SessionFactoryDep
from app.core.rate_limit import (
    get_client_ip,
    login_rate_limiter,
    refresh_rate_limiter,
)
from app.core.security import (
    TOKEN_TYPE_REFRESH,
    create_access_token,
    create_refresh_token,
    decode_token,
    verify_password,
)
from app.repositories import user_repo
from app.schemas.user import Token, TokenRefreshRequest, UserLogin

router = APIRouter()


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
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.errors(),
        ) from exc


def _authenticate_user(db_session_factory, login_in: UserLogin) -> tuple[uuid.UUID, str]:
    """Verify credentials in a short-lived DB session and return (user_id, role)."""
    with db_session_factory() as db:
        user = user_repo.get_by_email(db, login_in.email)
        if not user or not verify_password(login_in.password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect email or password",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return user.id, user.role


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
async def login(request: Request, db_session_factory: SessionFactoryDep):
    """Authenticate user credentials (JSON or Swagger OAuth2 form) and issue JWT pair."""
    login_rate_limiter.check(get_client_ip(request))
    login_in = await _parse_login_credentials(request)
    user_id, user_role = await run_in_threadpool(
        _authenticate_user, db_session_factory, login_in
    )

    access_token = create_access_token(subject=user_id, role=user_role)
    refresh_token = create_refresh_token(subject=user_id, role=user_role)

    return Token(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
    )


@router.post(
    "/refresh",
    response_model=Token,
    status_code=status.HTTP_200_OK,
    summary="Rotate tokens using a valid refresh token",
)
def refresh_token(refresh_in: TokenRefreshRequest, request: Request, db: SessionDep):
    """Validate refresh token and issue a fresh pair of access and refresh tokens."""
    refresh_rate_limiter.check(get_client_ip(request))

    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate refresh token",
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        payload = decode_token(refresh_in.refresh_token)
    except jwt.PyJWTError:
        raise credentials_exception

    # Strictly enforce token type (Prevent Token Confusion)
    if payload.get("type") != TOKEN_TYPE_REFRESH:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type: expected refresh token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id_str = payload.get("sub")
    if not user_id_str:
        raise credentials_exception

    try:
        user_uuid = uuid.UUID(user_id_str)
    except (ValueError, TypeError):
        raise credentials_exception

    # Verify user still exists in the database
    user = user_repo.get_by_id(db, user_uuid)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User no longer exists or is inactive",
            headers={"WWW-Authenticate": "Bearer"},
        )

    new_access_token = create_access_token(subject=user.id, role=user.role)
    new_refresh_token = create_refresh_token(subject=user.id, role=user.role)

    return Token(
        access_token=new_access_token,
        refresh_token=new_refresh_token,
        token_type="bearer",
    )
