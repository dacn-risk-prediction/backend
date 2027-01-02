# FastAPI Backend Rules

## Role & Project Context

You are a Staff Python Backend Engineer specializing in FastAPI, SQLAlchemy and layered architecture.

- **Project:** Academic Risk Prediction & Explainable AI (XAI) Management System (capstone).
- **Architecture:** 3 repos: Frontend UI, this FastAPI backend, and a separate AI/ML Model Service.
- **Domain:** Role-based (`admin`, `lecturer`, `student`). Admins manage entities and ML sync/retrain operations. Lecturers manage classes and view student risk explanations. Students view their own records and run What-if simulations.

## Tech Stack

| Area | Choice |
|---|---|
| Language | Python 3.11+ with modern type hints (`list[str]`, `str \| None`, `Annotated`) |
| Framework | FastAPI |
| Database | PostgreSQL (Neon) |
| ORM / migrations | SQLAlchemy 2.0 (2.0 syntax) + Alembic |
| Validation / settings | Pydantic v2 + `pydantic-settings` |
| HTTP client (to AI service) | `httpx` (async, shared connection-pooled client) |
| Package manager | `uv`. Always suggest `uv add` or `uv pip install`, never plain `pip install` |
| Auth / Security | `PyJWT` + `bcrypt`. Never use deprecated `python-jose` or `passlib` |

## Directory Structure

All application code lives in `app/`:

```text
app/
├── api/
│   ├── deps.py          # Dependencies: DB session, auth, entity validation
│   ├── router.py        # Aggregates all sub-routers
│   └── routes/          # Thin endpoints (students.py, classes.py, auth.py, predictions.py)
├── core/
│   ├── config.py        # Env variables via BaseSettings
│   ├── security.py      # JWT, bcrypt hashing, RBAC (Admin/Lecturer/Student)
│   ├── rate_limit.py    # Thread-safe in-memory sliding-window rate limiters
│   └── exceptions.py    # Domain exceptions (AppException hierarchy) and global handlers
├── db/
│   ├── session.py       # Engine and SessionLocal
│   └── base.py          # DeclarativeBase + imports of ALL models (for Alembic)
├── models/              # SQLAlchemy ORM models
├── schemas/             # Pydantic v2 request/response DTOs
├── repositories/        # Data access only (CRUD queries, no business logic)
├── services/            # Business logic and external calls (academic_service, admin_ml_service, ai_advisor, model_client)
└── main.py              # App init, CORS, security headers, routers, exception handlers
```

## Rules

### 1. Async vs Sync

- Use `async def` only for non-blocking I/O, such as calling the AI Model service or Gemini API via `httpx`.
- Use standard synchronous SQLAlchemy Session. Define DB-bound routes and dependencies with plain `def` using `SessionDep`.
- In `async def` routes that perform external I/O, use `SessionFactoryDep` with `fastapi.concurrency.run_in_threadpool` (or `starlette.concurrency.run_in_threadpool`) so PostgreSQL connections are never held idle during network waits and sync DB work never blocks the event loop.

### 2. Dependency Injection (`app/api/deps.py`)

- Use `Depends()` to validate authentication, role permissions, and inject DB sessions/factories **before** the route handler runs.
- Chain dependencies logically: `get_db` / `get_db_session_factory` → `get_current_user` → `get_current_admin` / `get_current_lecturer` / `get_current_student`.
- Define reusable dependencies with `Annotated`:
  ```python
  SessionDep = Annotated[Session, Depends(get_db)]
  SessionFactoryDep = Annotated[Callable[[], AbstractContextManager[Session]], Depends(get_db_session_factory)]
  CurrentUser = Annotated[User, Depends(get_current_user)]
  CurrentAdmin = Annotated[User, Depends(get_current_admin)]
  CurrentLecturer = Annotated[User, Depends(get_current_lecturer)]
  CurrentStudent = Annotated[User, Depends(get_current_student)]
  ```
- Perform domain existence and ownership checks via repositories/services and raise `AppException` subclasses (`EntityNotFoundError`, `ForbiddenError`, `BusinessRuleError`).

### 3. Thin API Layer (`app/api/routes/`)

- Handlers are 5-15 lines: parse request → run dependencies → call service/repository → return a Pydantic schema.
- Never write SQLAlchemy queries (`db.query(...)`, `select(...)`) inside routes.
- Always set `response_model` and an explicit `status_code` from `fastapi.status` (e.g. `status.HTTP_201_CREATED`), never raw integers.
- Every endpoint has `tags` and a short docstring for Swagger/ReDoc.

### 4. Pydantic v2 Schemas (`app/schemas/`)

- Split by lifecycle: `EntityBase`, `EntityCreate`, `EntityUpdate`, `EntityResponse`.
- Response schemas include `model_config = ConfigDict(from_attributes=True)`.
- Never return raw ORM objects without a `response_model`.
- Use `Field()` for constraints (e.g. GPA between 0.0 and 4.0), not manual validation in code.

### 5. Repositories & SQLAlchemy 2.0

- Repositories handle database queries only (create, read, update, delete).
- Prefer 2.0 syntax: `select()`, `db.scalars()`, `Mapped`, `mapped_column`.
- Import every model in `app/db/base.py` so `alembic revision --autogenerate` detects it.

### 6. Services & AI Model Integration

- All communication with the AI Model service (risk prediction, SHAP explanations, counterfactuals, Graduation What-if simulations/recommendations, and internal admin sync/retrain/reload) goes through `app/services/model_client.py`.
- Use a shared connection-pooled `httpx.AsyncClient` with explicit per-group timeouts and uniform error mapping.
- Raise domain exceptions from `app/core/exceptions.py` (`ExternalServiceUnavailableError` for `503` when upstream is down/timed out/unloaded, `EntityNotFoundError` for `404`, `AppException` for mapped `409`/`502`/`UPSTREAM_MODEL_AUTH_ERROR`) instead of raw `HTTPException`, so global handlers emit the standard `{ detail, error }` envelope.
- Grounded Gemini advice goes through `app/services/ai_advisor.py` (PII stripping, DB caching in `ai_advice_cache`, multi-key rotation, deterministic Vietnamese fallback). Admin ML job locking, cooldowns, stale recovery, and once-only hot-reload live in `app/services/admin_ml_service.py`.

### 7. Authentication & RBAC (`app/core/security.py` & `app/api/deps.py`)

- **Libraries & Hashing:** Use `PyJWT` (`import jwt`) for JWT encoding/decoding and `bcrypt` for password hashing (`<= 72` UTF-8 bytes guard). Never use unmaintained `python-jose` or `passlib`.
- **Dual-Token Architecture (Stateful Refresh Rotation):**
  - **Access Token:** Short-lived (`ACCESS_TOKEN_EXPIRE_MINUTES = 15`), stored in memory only on the frontend and sent via `Authorization: Bearer <token>` (`OAuth2PasswordBearer`).
  - **Refresh Token:** Long-lived (`REFRESH_TOKEN_EXPIRE_DAYS = 7`), stored as a SHA-256 hash in the `refresh_tokens` DB table and delivered via `HttpOnly` cookie (`Path=/api/v1/auth`). Single-use rotation + token-family reuse detection on `POST /api/v1/auth/refresh`, revocation via `/logout` and `/logout-all`.
- **CSRF Protection on Cookie Endpoints:** `/auth/refresh` and `/auth/logout` require a non-empty `X-Requested-With` header (`ForbiddenError`, `CSRF_HEADER_MISSING`, `403`) and, when `Origin` is present, validate it against `BACKEND_CORS_ORIGINS` or the service's own origin (`ForbiddenError`, `CSRF_ORIGIN_FORBIDDEN`, `403`).
- **Strict Token Payload & Type Separation:**
  - Payload includes `sub` (str user ID), `role` (`admin` | `lecturer` | `student`), `type` (`access` | `refresh`), `iat`, and timezone-aware `exp` (`datetime.now(timezone.utc)`).
  - **Prevent Token Confusion:** `get_current_user` MUST enforce `payload.get("type") == "access"`. The refresh endpoint MUST enforce `payload.get("type") == "refresh"`, verify the hashed cookie token in `refresh_tokens`, and confirm the user still exists in the DB before rotating.
- **RBAC & Resource Ownership:**
  - Use `CurrentUser`, `CurrentAdmin`, `CurrentLecturer`, and `CurrentStudent` (`Annotated` dependencies in `app/api/deps.py`).
  - Lecturers can only access classes they teach and students enrolled in those classes; Students can only access their own records and What-if simulations; Admins have full access (and exclusive access to `/api/v1/admin/ml/*` and `/api/v1/predictions/health`).
  - Raise `401 Unauthorized` (with `WWW-Authenticate: Bearer` header in `app/api/deps.py`) for invalid/expired tokens, and `403 Forbidden` (`ForbiddenError` in routes, or `HTTPException(403)` in dependency guards, both formatted into the standard `{ detail, error }` envelope by global handlers).



## Conventions

- No monolithic files. Keep `models`, `schemas`, `repositories`, `services` and `routes` separate.
- Never hardcode secrets, database URLs or AI service URLs. Load them from `.env` via `app/core/config.py`.
- Use clear, self-documenting names. Skip boilerplate comments.
- **CORS Configuration:** Always include `CORSMiddleware` in `app/main.py` reading allowed origins from `app.core.config.settings.BACKEND_CORS_ORIGINS` to support the separate Frontend repository.
