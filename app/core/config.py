import logging
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

DEFAULT_DEV_SECRET_KEY = "capstone_super_secret_jwt_key_change_in_production_2026"


class Settings(BaseSettings):
    PROJECT_NAME: str = "Hệ thống Cảnh báo Rủi ro ĐACN"
    API_V1_STR: str = "/api/v1"
    ENVIRONMENT: str = "development"

    # PostgreSQL (Neon) synchronous database URL
    DATABASE_URL: str = "postgresql://postgres:postgres@localhost:5432/risk_warning_db"

    # Security & Auth (Dual-Token Architecture: In-Memory Access + HttpOnly Refresh Cookie)
    SECRET_KEY: str = DEFAULT_DEV_SECRET_KEY
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=15, gt=0)  # Short-lived in-memory access token
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(default=7, gt=0)     # Long-lived HttpOnly cookie refresh token

    # HttpOnly Refresh Cookie configuration
    # Option A (Vercel rewrite for /api/v1/auth/*): SameSite=lax (default; works on Safari/iOS/Incognito)
    # Option B (Direct cross-site Vercel -> Render): SameSite=none (requires Secure=true)
    # Option C (Shared custom domain): SameSite=lax + REFRESH_COOKIE_DOMAIN=.yourdomain.com
    REFRESH_COOKIE_NAME: str = "refresh_token"
    REFRESH_COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"
    REFRESH_COOKIE_SECURE: bool | None = None
    REFRESH_COOKIE_DOMAIN: str | None = None
    REFRESH_COOKIE_PATH: str = "/api/v1/auth"

    # CORS origins for Frontend
    BACKEND_CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://localhost:5173",
    ]

    # AI/ML Model Service (External Inference Microservice)
    MODEL_SERVICE_URL: str = "http://localhost:8001"
    MODEL_SERVICE_HEALTH_TIMEOUT_SECONDS: float = Field(default=5.0, gt=0)
    MODEL_SERVICE_TIMEOUT_SECONDS: float = Field(default=30.0, gt=0)
    MODEL_SERVICE_CLASS_TIMEOUT_SECONDS: float = Field(default=30.0, gt=0)
    # Shared secret matching INTERNAL_ADMIN_API_KEY on Model Service (required for /api/v1/admin/ml/*)
    MODEL_SERVICE_ADMIN_KEY: str | None = None
    ML_SYNC_COOLDOWN_SECONDS: int = Field(default=60, ge=0)
    ML_RETRAIN_COOLDOWN_SECONDS: int = Field(default=300, ge=0)
    ML_JOB_STALE_TIMEOUT_SECONDS: int = Field(default=1200, gt=0)

    # Gemini AI Advisor (On-demand grounded advice; GEMINI_API_KEY supports comma-separated keys)
    GEMINI_API_KEY: str | None = None
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_THINKING_LEVEL: str = "minimal"
    GEMINI_TIMEOUT_SECONDS: float = 5.0
    AI_ADVICE_CACHE_TTL_DAYS: int = 7

    @field_validator("REFRESH_COOKIE_SAMESITE", mode="before")
    @classmethod
    def _normalize_cookie_samesite(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("REFRESH_COOKIE_DOMAIN", mode="before")
    @classmethod
    def _normalize_cookie_domain(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("REFRESH_COOKIE_SECURE", mode="before")
    @classmethod
    def _normalize_cookie_secure(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("MODEL_SERVICE_ADMIN_KEY", mode="before")
    @classmethod
    def _normalize_model_admin_key(cls, value: object) -> object:
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value

    @property
    def refresh_cookie_secure_effective(self) -> bool:
        """Resolve effective Secure flag for refresh cookie (auto-True in production or SameSite=none)."""
        if self.REFRESH_COOKIE_SECURE is not None:
            return self.REFRESH_COOKIE_SECURE
        return (
            self.ENVIRONMENT.strip().lower() == "production"
            or self.REFRESH_COOKIE_SAMESITE == "none"
        )

    @property
    def gemini_api_keys(self) -> list[str]:
        """Parse single or comma-separated GEMINI_API_KEY values into unique non-empty keys."""
        if not self.GEMINI_API_KEY:
            return []
        seen: set[str] = set()
        keys: list[str] = []
        for raw in self.GEMINI_API_KEY.split(","):
            cleaned = raw.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                keys.append(cleaned)
        return keys

    def validate_security(self) -> None:
        """Fail fast in production if SECRET_KEY is default or too short; warn in development."""
        is_default = self.SECRET_KEY == DEFAULT_DEV_SECRET_KEY
        is_short = len(self.SECRET_KEY) < 32
        if self.ENVIRONMENT.strip().lower() == "production":
            if is_default or is_short:
                raise RuntimeError(
                    "Insecure SECRET_KEY configured for production. "
                    "Set a strong random SECRET_KEY (>= 32 chars) via environment variable."
                )
        elif is_default:
            logger.warning(
                "Using default development SECRET_KEY. Set SECRET_KEY in .env before deploying."
            )

        if self.REFRESH_COOKIE_SAMESITE == "none" and not self.refresh_cookie_secure_effective:
            raise RuntimeError(
                "Invalid cookie security configuration: REFRESH_COOKIE_SAMESITE='none' "
                "requires REFRESH_COOKIE_SECURE=true."
            )
        if (
            self.ENVIRONMENT.strip().lower() == "production"
            and not self.refresh_cookie_secure_effective
        ):
            logger.warning(
                "REFRESH_COOKIE_SECURE is disabled while ENVIRONMENT=production. "
                "Only use this for local HTTP testing; never deploy over plain HTTP."
            )
        if (
            self.ENVIRONMENT.strip().lower() == "production"
            and not self.MODEL_SERVICE_ADMIN_KEY
        ):
            logger.warning(
                "MODEL_SERVICE_ADMIN_KEY is not configured; Admin ML sync/retrain endpoints will return 503."
            )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


settings = Settings()