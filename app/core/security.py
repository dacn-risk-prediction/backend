from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from typing import Any
import uuid

import bcrypt
import jwt

from app.core.config import settings

ROLE_LECTURER = "lecturer"
ROLE_STUDENT = "student"
ROLE_ADMIN = "admin"

TOKEN_TYPE_ACCESS = "access"
TOKEN_TYPE_REFRESH = "refresh"


@dataclass(frozen=True)
class IssuedRefreshToken:
    """Refresh token JWT alongside its DB tracking metadata."""

    token: str
    jti: uuid.UUID
    family_id: uuid.UUID
    token_hash: str
    expires_at: datetime


def hash_token(token: str) -> str:
    """Compute SHA-256 hex digest of a raw token string for safe database storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify plaintext password against bcrypt hash safely."""
    try:
        plain_bytes = plain_password.encode("utf-8")
        if len(plain_bytes) > 72:
            return False
        return bcrypt.checkpw(
            plain_bytes,
            hashed_password.encode("utf-8"),
        )
    except (ValueError, TypeError):
        return False


def get_password_hash(password: str) -> str:
    """Hash password using bcrypt with salt (enforces bcrypt 72-byte limit)."""
    password_bytes = password.encode("utf-8")
    if len(password_bytes) > 72:
        raise ValueError("Password must not exceed 72 UTF-8 bytes")
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password_bytes, salt).decode("utf-8")


def create_access_token(
    subject: str | Any,
    role: str,
    expires_delta: timedelta | None = None,
) -> str:
    """Generate signed short-lived JWT access token."""
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    to_encode = {
        "sub": str(subject),
        "role": role,
        "type": TOKEN_TYPE_ACCESS,
        "iat": now,
        "exp": expire,
    }
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def create_refresh_token(
    subject: str | Any,
    role: str,
    expires_delta: timedelta | None = None,
    *,
    jti: uuid.UUID | str | None = None,
    family_id: uuid.UUID | str | None = None,
) -> str:
    """Generate signed long-lived JWT refresh token with unique jti and session family_id."""
    issued = issue_refresh_token(
        subject=subject,
        role=role,
        expires_delta=expires_delta,
        jti=jti,
        family_id=family_id,
    )
    return issued.token


def issue_refresh_token(
    subject: str | Any,
    role: str,
    expires_delta: timedelta | None = None,
    *,
    jti: uuid.UUID | str | None = None,
    family_id: uuid.UUID | str | None = None,
) -> IssuedRefreshToken:
    """Generate signed refresh JWT plus its jti, family_id, expires_at, and SHA-256 hash."""
    now = datetime.now(timezone.utc)
    expire = (
        now + expires_delta
        if expires_delta
        else now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    )
    token_jti = uuid.UUID(str(jti)) if jti is not None else uuid.uuid4()
    token_family = uuid.UUID(str(family_id)) if family_id is not None else uuid.uuid4()

    to_encode = {
        "sub": str(subject),
        "role": role,
        "type": TOKEN_TYPE_REFRESH,
        "jti": str(token_jti),
        "fid": str(token_family),
        "iat": now,
        "exp": expire,
    }
    encoded = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return IssuedRefreshToken(
        token=encoded,
        jti=token_jti,
        family_id=token_family,
        token_hash=hash_token(encoded),
        expires_at=expire,
    )


def decode_token(token: str) -> dict[str, Any]:
    """Decode and validate a JWT token."""
    return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
