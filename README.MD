# Academic Risk Prediction & Explainable AI (XAI) Management System — Backend API

A high-performance, layered REST API built with **FastAPI**, **SQLAlchemy 2.0**, and **PostgreSQL (Neon / Docker)**, designed for academic risk evaluation, explainable AI analytics, and role-based student performance management.

---

## 1. System & Architecture Overview

This project serves as the central backend within a 3-repository ecosystem:

1. **Frontend UI**: User interface for lecturers and students.
2. **FastAPI Backend (This repository)**: Core business logic, data persistence, and API orchestration.
3. **AI/ML Model Service**: Microservice performing risk predictions, SHAP/LIME feature explanations, and What-if simulations.

### Architecture Pattern: Layered Architecture with Repository Pattern

The backend follows the principle of **Separation of Concerns (SoC)**:

```mermaid
flowchart TD
    Client([Frontend Client / Next.js / React]) -->|HTTP Request| Middleware[CORS, Security Headers & Global Exception Handlers]
    Middleware --> Router[app/api/router.py\nAggregated API Router]
  
    subgraph APILayer [Presentation Layer]
        Router --> Routes["app/api/routes/\n(Thin Route Handlers: auth, students, predictions, advising, ...)"]
        Routes --> Deps["app/api/deps.py\n(DI: SessionDep, SessionFactoryDep, Auth, RBAC)"]
    end

    subgraph DataValidation [Validation & DTO Layer]
        Routes <--> Schemas["app/schemas/\n(Pydantic v2: Base, Create, Update, Response)"]
    end

    subgraph ServiceLayer [Business & External AI Layer]
        Routes --> Services["app/services/\n- academic_service.py (GPA, CPA, What-If Snapshot)\n- admin_ml_service.py (Sync, Retrain, Lock, Reload)\n- model_client.py (Pooled Async Client -> :8001)\n- ai_advisor.py (Gemini Interactions API & Cache)"]
        Services -->|HTTP| ModelSvc[(AI/ML Model Service :8001)]
        Services -->|HTTPS PII-free| Gemini[(Gemini Interactions API)]
    end

    subgraph RepositoriesLayer [Data Access Layer]
        Routes --> Repos["app/repositories/\n(SQLAlchemy 2.0 CRUD Queries: select, scalars)"]
        Services --> Repos
    end

    subgraph DatabaseLayer [Persistence Layer]
        Repos --> Session["app/db/session.py\n(Engine, Connection Pool, SessionLocal)"]
        Repos --> Models["app/models/\n(SQLAlchemy 2.0 Entities: 20 Tables)"]
        Session --> DB[(PostgreSQL: Neon Cloud / Local Docker)]
    end

    subgraph CoreLayer [Core, Security & Resilience]
        Core["app/core/\n- config.py (Pydantic Settings)\n- security.py (bcrypt, PyJWT, RBAC)\n- exceptions.py (AppException & Error Envelope)\n- rate_limit.py (Sliding-Window Rate Limiters)"]
        Deps -.-> Core
        Routes -.-> Core
        Middleware -.-> Core
    end
```

---

## 2. Directory Structure

```text
backend/
├── alembic/                 # Database migration scripts & environment
│   ├── versions/            # Versioned migration files (12 revisions)
│   ├── env.py               # Migration runner reading settings.DATABASE_URL
│   └── README               # Alembic operational guide
├── app/
│   ├── api/                 # API Presentation Layer
│   │   ├── deps.py          # Dependencies: SessionDep, SessionFactoryDep, CurrentUser/Admin/Lecturer/Student
│   │   ├── router.py        # Central aggregator for all 13 endpoint sub-routers
│   │   └── routes/          # Thin API route handlers (auth, users, admins, admin_ml, students, lecturers, courses, curriculums, semesters, classes, enrollments, predictions, advising)
│   ├── core/                # Core configurations, Security & Resilience
│   │   ├── config.py        # Environment variables via pydantic-settings & production secret validation
│   │   ├── exceptions.py    # Domain exceptions (AppException hierarchy) & global JSON error handlers
│   │   ├── rate_limit.py    # Thread-safe in-memory sliding-window rate limiters (login, refresh, advise-ai)
│   │   └── security.py      # Password hashing (bcrypt 72-byte guard) and dual JWT issuance
│   ├── db/                  # Database connectivity & ORM base
│   │   ├── base.py          # Central registry importing all 20 table models for Alembic
│   │   ├── base_class.py    # DeclarativeBase class
│   │   └── session.py       # Engine with pool_pre_ping=True, TCP keepalives, prepare_threshold=None & SessionLocal
│   ├── models/              # SQLAlchemy 2.0 ORM domain entities (20 tables)
│   │   ├── academic_class.py# AcademicClass model (classes)
│   │   ├── admin.py         # Admin model (admins)
│   │   ├── advising.py      # AdvisingSession, AdvisingMessage, AdvisingAppointment, AdvisingActionTask
│   │   ├── ai_advice_cache.py # AIAdviceCache model (ai_advice_cache)
│   │   ├── course.py        # Course & CoursePrerequisite models
│   │   ├── course_assessment.py # CourseAssessment model (evaluation weights)
│   │   ├── curriculum.py    # Curriculum, KnowledgeBlock, ProgramStructure models
│   │   ├── enrollment.py    # Enrollment model (grades & performance)
│   │   ├── lecturer.py      # Lecturer model (lecturers)
│   │   ├── ml_job.py        # MlJob model (ml_jobs: Admin sync/retrain lock & audit log)
│   │   ├── refresh_token.py # RefreshToken model (stateful HttpOnly cookie rotation & reuse detection)
│   │   ├── semester.py      # Semester model (academic year, term, is_active, withdraw_deadline)
│   │   ├── student.py       # Student model (academic & socio-economic profile)
│   │   └── user.py          # User model (accounts & authentication)
│   ├── repositories/        # Data Access Layer (CRUD queries, GPA calculations, advising, AI cache, auth sessions, ML jobs)
│   │   ├── academic_class.py
│   │   ├── admin.py
│   │   ├── advising.py
│   │   ├── ai_advice_cache.py
│   │   ├── course.py
│   │   ├── course_assessment.py
│   │   ├── curriculum.py
│   │   ├── enrollment.py
│   │   ├── lecturer.py
│   │   ├── ml_job.py
│   │   ├── refresh_token.py
│   │   ├── semester.py
│   │   ├── student.py
│   │   └── user.py
│   ├── schemas/             # Pydantic v2 DTOs (Request / Response validation across all 13 modules)
│   ├── services/            # Business logic & external integrations
│   │   ├── academic_service.py # GPA/CPA, graduation (CO4337), current term, Graduation What-If snapshot
│   │   ├── admin_ml_service.py # Admin ML sync/retrain orchestration, cooldown, stale recovery & auto-reload
│   │   ├── ai_advisor.py    # Grounded Gemini AI advice (PII stripping, key rotation, DB cache, fallback)
│   │   └── model_client.py  # Pooled async httpx client for AI/ML Model Service (:8001)
│   └── main.py              # FastAPI app entrypoint, lifespan hooks, CORS, security headers & exception handlers
├── tests/                   # Automated pytest suite (admin_ml, advising, auth, admins, what-if, migrations, predictions, RBAC)
├── .env.example             # Template for environment variables
├── Dockerfile               # Multi-stage non-root production image powered by uv
├── alembic.ini              # Alembic root configuration
├── pyproject.toml           # Project metadata & declared dependencies
├── uv.lock                  # Deterministic locked dependencies
├── API_SPECIFICATION.MD     # Full frontend API specification & TypeScript DTOs
└── README.MD                # Project documentation
```

---

## 3. Database Schema: Extended Academic, Advising & Operations Architecture (20 Tables)

The database schema extends the 13 core normalized business tables aligned with `synthetic-data` with 4 tables for two-way Academic Advising, 1 table for grounded Gemini AI advice caching, 1 table for stateful refresh token rotation & revocation, and 1 table for Admin ML job tracking & single-active locking (20 tables total):

```mermaid
erDiagram
    users ||--o| admins : "has profile"
    users ||--o| students : "has profile"
    users ||--o| lecturers : "has profile"
  
    curriculums ||--o{ program_structures : "defines"
    knowledge_blocks ||--o{ program_structures : "categorizes"
    courses ||--o{ program_structures : "allocated in"
  
    courses ||--o| course_assessments : "evaluation scheme"
    courses ||--o{ course_prerequisites : "has prereqs"
  
    semesters ||--o{ classes : "schedules"
    courses ||--o{ classes : "offers"
    lecturers ||--o{ classes : "teaches"
  
    students ||--o{ enrollments : "registers"
    classes ||--o{ enrollments : "attends"
    courses ||--o{ enrollments : "graded for"
    semesters ||--o{ enrollments : "in semester"

    students ||--o{ advising_sessions : "participates"
    lecturers ||--o{ advising_sessions : "advises"
    courses ||--o{ advising_sessions : "for course"
    semesters ||--o{ advising_sessions : "in term"
    advising_sessions ||--o{ advising_messages : "contains"
    advising_sessions ||--o{ advising_appointments : "schedules"
    advising_sessions ||--o{ advising_action_tasks : "assigns"
```

### Table Breakdown by Domain

| Domain                            | Table                    | Primary Key                | Description & Core Relationships                                                                                                      |
| --------------------------------- | ------------------------ | -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| **Identity & Access**       | `users`                | `id` (UUID)              | System accounts with role (`admin`, `lecturer`, `student`), email, and credentials                                              |
|                                   | `refresh_tokens`       | `jti` (UUID)             | Stateful HttpOnly refresh token sessions (`family_id`, SHA-256 `token_hash`, rotation chain, revocation & reuse detection)          |
|                                   | `admins`               | `admin_id`               | Administrative staff profiles linked 1-to-1 to `users.id`                                                                           |
|                                   | `students`             | `student_id`             | Enriched student profiles (cohort, major, program, specialization, English exit, CTXH days) linked to `users.id`                  |
|                                   | `lecturers`            | `lecturer_id`            | Academic instructor profiles & faculty department linked to `users.id`                                                              |
| **Curriculum & Program**    | `curriculums`          | `curriculum_id`          | Official degree program curricula (e.g. `KHMT_K20`) with credit requirements                                                        |
|                                   | `knowledge_blocks`     | `block_id`               | Knowledge block classifications (General, Core, Specialized) with credit requirements                                                 |
|                                   | `program_structures`   | `structure_id`           | Course-to-curriculum mapping with course type (`BB`/`TC`), credits, recommended term, and prerequisites                           |
| **Course & Assessment**     | `courses`              | `course_code`            | Master course catalog with official names and credit weights                                                                          |
|                                   | `course_assessments`   | `course_code`            | Course grading weights (`quiz`, `lab`, `btl`, `giua_ky`, `cuoi_ky`)                                                         |
|                                   | `course_prerequisites` | `course_prerequisite_id` | Course prerequisite and co-requisite requirements                                                                                     |
| **Term & Academic Classes** | `semesters`            | `semester_code`          | Academic term calendar (`S01` to `S61`) with `is_active` active term flag and optional `withdraw_deadline`                  |
|                                   | `classes`              | `class_id`               | Course sections per semester (e.g. `S61_CO2003_L01`) linked to lecturers                                                          |
| **Enrollment & Grades**     | `enrollments`          | `id` (UUID)              | Detailed grade records, exam components, GPA 4.0, pass status, and English exemptions (`final_score = 12.0`)                        |
| **Advising & Intervention** | `advising_sessions`    | `id` (UUID)              | Advising channels unique per `(student_id, lecturer_id, course_code, semester_code)`                                                  |
|                                   | `advising_messages`    | `id` (UUID)              | Chronological notices, replies, task notices, and appointment notices with `is_read` / `read_at` tracking                           |
|                                   | `advising_appointments`| `id` (UUID)              | Office or online consultation schedules tracking `created_by_id`, `created_by_role`, and status (`PENDING`/`CONFIRMED`/`CANCELLED`/`COMPLETED`) |
|                                   | `advising_action_tasks`| `id` (UUID)              | Study improvement action tasks assigned to students with priority, deadline, and completion timestamps                                |
| **AI Caching**              | `ai_advice_cache`      | `id` (UUID)              | Grounded Gemini AI Markdown advice cached by SHA-256 `input_hash` (with `expires_at` TTL)                                           |
| **ML Operations**           | `ml_jobs`              | `id` (UUID)              | Audit log, progress, before/after metrics, and partial unique index (`uq_ml_jobs_single_active`) for Admin sync/retrain jobs       |

---

## 4. Tech Stack

| Component                 | Technology       | Description                                                        |
| ------------------------- | ---------------- | ------------------------------------------------------------------ |
| **Language**        | Python 3.11+     | Modern type hinting (`Annotated`, `list[str]`, `str \| None`) |
| **Framework**       | FastAPI          | High-performance API framework with lifespan hooks & OpenAPI docs  |
| **Server**          | Uvicorn          | Lightning-fast ASGI server                                         |
| **Database**        | PostgreSQL       | Serverless Neon PostgreSQL (Cloud) or Local Docker                 |
| **ORM & Driver**    | SQLAlchemy 2.0 + `psycopg` v3 | Synchronous pooled sessions with modern 2.0 `select`/`scalars` syntax |
| **Migrations**      | Alembic          | Automatic schema versioning and change tracking                    |
| **Validation**      | Pydantic v2      | High-speed data serialization and strict DTO validation            |
| **HTTP Client**     | `httpx`          | Shared connection-pooled `AsyncClient` for `:8001` & Gemini API    |
| **Security**        | `bcrypt` & `PyJWT` | Password hashing (`<= 72` UTF-8 bytes) & dual-token JWT auth     |
| **Testing**         | `pytest`         | Automated API, RBAC, migration, and AI integration test suite      |
| **Package Manager** | `uv`             | Modern ultra-fast Python package & project manager                 |

---

## 5. Local Development Guide

### Prerequisites

- **Python 3.11+** (Tested on Python 3.14)
- **uv** (Recommended package and environment manager — [install guide](https://docs.astral.sh/uv/getting-started/installation/))
- **PostgreSQL** (Docker or Neon Cloud instance)
- **Docker Engine** (Optional, for containerized local execution)

---

### Step 1: Clone & Navigate to Backend

```bash
git clone <repository_url>
cd backend
```

---

### Step 2: Environment Setup & Install Dependencies

Using `uv` (recommended):

```bash
# Automatically creates .venv and syncs all locked dependencies from uv.lock
uv sync
```

> [!TIP]
> With `uv`, you don't need to manually activate `.venv`. Prefixing your commands with `uv run` automatically runs them inside the managed virtual environment.
>
> If you prefer manual activation, you can still activate it normally:
>
> ```bash
> source .venv/bin/activate
> ```

---

### Step 3: Configure Environment Variables

Copy the template environment file:

```bash
cp .env.example .env
```

Edit `.env` to configure your database connection string and CORS origins:

```env
# Environment mode (development | production)
ENVIRONMENT=development

# Security & Secret key (must be >= 32 chars and non-default in production; generate via `openssl rand -hex 32`)
SECRET_KEY=your_super_secret_jwt_key_here_min_32_chars

# Database connection string (Neon or Local PostgreSQL; use `-pooler` host for runtime, direct host for migrations)
DATABASE_URL=postgresql://<user>:<password>@<neon-host>/neondb?sslmode=require

# CORS Allowed Origins (MUST be a JSON array, no trailing slash)
BACKEND_CORS_ORIGINS=["http://localhost:3000","http://localhost:5173"]

# AI/ML Model Service
MODEL_SERVICE_URL=http://localhost:8001
MODEL_SERVICE_HEALTH_TIMEOUT_SECONDS=5.0
MODEL_SERVICE_TIMEOUT_SECONDS=30.0
MODEL_SERVICE_CLASS_TIMEOUT_SECONDS=30.0
MODEL_SERVICE_ADMIN_KEY=
ML_SYNC_COOLDOWN_SECONDS=60
ML_RETRAIN_COOLDOWN_SECONDS=300
ML_JOB_STALE_TIMEOUT_SECONDS=1200

# Gemini AI Advisor (Optional - single key or comma-separated keys for round-robin)
GEMINI_API_KEY=
GEMINI_MODEL=gemini-3.5-flash-lite
GEMINI_THINKING_LEVEL=minimal
GEMINI_TIMEOUT_SECONDS=5.0
AI_ADVICE_CACHE_TTL_DAYS=7
```

---

### Step 4: Run Database Migrations

Apply database migrations to sync your database with the current models:

```bash
# Apply migrations to the latest revision
uv run alembic upgrade head

# Verify current database migration state
uv run alembic current
```

> [!NOTE]
> If using a fresh local Docker PostgreSQL container:
>
> ```bash
> docker run --name local-postgres -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=risk_warning_db -p 5432:5432 -d postgres:16
> uv run alembic upgrade head
> ```

---

### Step 5: Start the Development Server

Start the application with hot-reloading:

```bash
uv run uvicorn app.main:app --reload --port 8000
```

The server will start at `http://127.0.0.1:8000`.

---

### Step 6: Run Automated Tests (`pytest`)

Run the automated test suite covering RBAC, auth, advising workflows, graduation What-If, predictions, Gemini fallback, and Alembic migrations:

```bash
uv run pytest
```

---

### Alternative: Run with Docker (Containerized Setup)

If you prefer to run the application entirely in a container without configuring Python or virtual environments locally:

#### 1. Build the Docker Image

Build the optimized multi-stage image using the provided `Dockerfile`:

```bash
docker build -t dacn-backend:latest .
```

> [!NOTE]
> The build process leverages Astral `uv` with multi-stage caching (`python:3.12-slim`), excludes dev dependencies (`--no-dev`), and executes under a secure non-root user (`appuser`).

#### 2. Run the Container

Run the container in detached mode, passing database and secret credentials via `.env`:

```bash
docker run -d \
  --name dacn-backend \
  -p 8000:8000 \
  --env-file .env \
  dacn-backend:latest
```

#### 3. Verify Health Check & Follow Logs

```bash
# Check container status
docker ps

# Verify health status
curl http://localhost:8000/health
# Response: {"status":"ok"}

# Follow application logs
docker logs -f dacn-backend
```

#### 4. Run Migrations inside Container (Local Docker Only)

Apply database schema migrations directly within a running local container (note: interactive shell / `docker exec` is **not** available on Render Free plan — see the Render deployment guide below):

```bash
docker exec -it dacn-backend alembic upgrade head
```

#### 5. Stop and Clean Up Container

```bash
docker stop dacn-backend && docker rm dacn-backend
```

---

### Deploy to Render (Free Plan)

#### 1. Environment Variables on Render

Configure the following environment variables in the Render service dashboard:

| Variable | Recommended Value / Format | Notes |
| --- | --- | --- |
| `ENVIRONMENT` | `production` | Enables strict `SECRET_KEY` validation on startup |
| `SECRET_KEY` | `<64-hex-chars>` | Generate via `openssl rand -hex 32` (>= 32 chars, never reuse dev key) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `15` | Short-lived in-memory access token lifetime (minutes) |
| `REFRESH_COOKIE_SAMESITE` | `lax` | Option A: Vercel rewrites `/api/v1/auth/*` so cookie is first-party (`Secure` auto-enabled in production) |
| `DATABASE_URL` | `postgresql://...@...-pooler.../neondb?sslmode=require` | Prefer Neon pooled host (`-pooler`) for runtime connection limits |
| `MODEL_SERVICE_URL` | `https://thanhnhanqs2005--dacn-model-service-fastapi-app.us-east.modal.run` | Trailing `/` is safely stripped by `ModelServiceClient` |
| `BACKEND_CORS_ORIGINS` | `["https://your-app.vercel.app"]` | Must be a JSON array, **no trailing slash** |
| `MODEL_SERVICE_HEALTH_TIMEOUT_SECONDS` | `30` | Higher than local `5.0` to tolerate Modal cold starts (~15s+) |
| `MODEL_SERVICE_TIMEOUT_SECONDS` | `60` | Covers `/predict/course`, `/counterfactual`, `/predict/student`, `/what-if*` |
| `MODEL_SERVICE_CLASS_TIMEOUT_SECONDS` | `90` | Covers batch `/predict/class` inference under cold start |
| `MODEL_SERVICE_ADMIN_KEY` | `<64-hex-chars>` | Must match `INTERNAL_ADMIN_API_KEY` in Modal Secret `dacn-model-secrets` (required for `/api/v1/admin/ml/*`; returns `503` if unset) |
| `ML_SYNC_COOLDOWN_SECONDS` | `60` | Cooldown between completed `SYNC_DATA` jobs (`0` disables) |
| `ML_RETRAIN_COOLDOWN_SECONDS` | `300` | Cooldown between completed `RETRAIN_MODELS` jobs (`0` disables) |
| `ML_JOB_STALE_TIMEOUT_SECONDS` | `1200` | Auto-recovers stuck `PENDING`/`RUNNING` jobs after 20 minutes |
| `GEMINI_API_KEY` | `key1,key2,...` | Optional; comma-separated keys for round-robin failover |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Or `gemini-4-hydrogen` |
| `GEMINI_THINKING_LEVEL` | `low` | Or `minimal` |
| `GEMINI_TIMEOUT_SECONDS` | `12.0` | Timeout per Gemini HTTP attempt |
| `AI_ADVICE_CACHE_TTL_DAYS` | `7` | Cache TTL in PostgreSQL |

- **Port Binding:** Render injects `PORT` dynamically (default `10000`). The `Dockerfile` `CMD` honors `${PORT:-8000}` and sets `--proxy-headers --forwarded-allow-ips=*` so rate limiters see real client IPs behind Render's proxy.

#### 2. Database Migrations (Option A — Run from Local CLI)

Render Free plan does **not** support Pre-Deploy Commands or interactive Shell (`docker exec`). Run migrations manually from your local machine against the Neon **direct** (non-`-pooler`) URL **before** deploying code that depends on schema changes:

```bash
DATABASE_URL="<neon_direct_url>" uv run alembic upgrade head
DATABASE_URL="<neon_direct_url>" uv run alembic current
```

> [!WARNING]
> If your local `.env` points to the production Neon database, commands like `make migrate` or `uv run alembic upgrade head` will target production directly. Use a separate Neon branch or local PostgreSQL for development schema work.
>
> Cold starts on Render Free (after 15 minutes of inactivity) and Modal scale-to-zero may delay the first request by 30–60s; the increased `MODEL_SERVICE_*_TIMEOUT_SECONDS` values above prevent premature `503` responses during warmup.

---

## 6. API Documentation & Endpoints

FastAPI generates automated, interactive API documentation:

- **Swagger UI (Interactive Docs)**: [http://localhost:8000/docs](http://localhost:8000/docs)
- **ReDoc (Alternative Docs)**: [http://localhost:8000/redoc](http://localhost:8000/redoc)
- **Frontend Integration Guide**: [`API_SPECIFICATION.MD`](API_SPECIFICATION.MD)
- **Health Check Endpoint**: [http://localhost:8000/health](http://localhost:8000/health)

### Summary of Registered Endpoints

| Tag                               | Method                       | Endpoint                                                    | Description                                                               |
| --------------------------------- | ---------------------------- | ----------------------------------------------------------- | ------------------------------------------------------------------------- |
| **Authentication**                | `POST`                       | `/api/v1/auth/login`                                        | Login (`JSON` or OAuth2 form): returns access JWT + sets `HttpOnly` refresh cookie (rate-limited) |
| **Authentication**                | `POST`                       | `/api/v1/auth/refresh`                                      | Rotate stateful `HttpOnly` refresh cookie & issue fresh access JWT (CSRF-protected, reuse-detection, rate-limited) |
| **Authentication**                | `POST`                       | `/api/v1/auth/logout`                                       | Revoke current refresh token family in DB & clear `HttpOnly` cookie (CSRF-protected) |
| **Authentication**                | `POST`                       | `/api/v1/auth/logout-all`                                   | Revoke all active refresh sessions across all devices for the authenticated user |
| **Users**                         | `GET`                        | `/api/v1/users/me`                                          | Get profile of currently authenticated user                               |
| **Users**                         | `GET`, `POST`                | `/api/v1/users/`                                            | List users or register new account (`Admin`)                              |
| **Users**                         | `GET`, `PUT`, `DELETE`       | `/api/v1/users/{user_id}`                                   | Manage single user profile                                                |
| **Admins**                        | `GET`                        | `/api/v1/admins/stats`                                      | Exact system-wide SQL `COUNT(*)` dashboard statistics (`Admin`)           |
| **Admins**                        | `GET`, `POST`                | `/api/v1/admins/`                                           | List administrators or create admin profile (`Admin`)                     |
| **Admins**                        | `GET`, `PUT`, `DELETE`       | `/api/v1/admins/{admin_id}`                                 | Manage single administrator profile (`Admin`)                             |
| **Admin ML Operations**           | `GET`                        | `/api/v1/admin/ml/status`                                   | Model Service health, lazy-synced active job & cooldowns (`Admin`)        |
| **Admin ML Operations**           | `POST`                       | `/api/v1/admin/ml/sync`                                     | Trigger async Neon data sync with lock & cooldown (`Admin`)               |
| **Admin ML Operations**           | `POST`                       | `/api/v1/admin/ml/retrain`                                  | Trigger all-or-nothing Tier 1 XGBoost + Tier 2 retrain (`Admin`)          |
| **Admin ML Operations**           | `GET`                        | `/api/v1/admin/ml/jobs`                                     | Paginated audit log of recent Admin ML jobs (`Admin`)                     |
| **Admin ML Operations**           | `GET`                        | `/api/v1/admin/ml/jobs/{job_id}`                            | Inspect & lazy-sync job progress; auto-reloads on completion (`Admin`)    |
| **Students**                      | `GET`, `POST`                | `/api/v1/students/`                                         | List students (cohort/major filter) or create (`Admin`)                   |
| **Students**                      | `GET`, `PUT`, `DELETE`       | `/api/v1/students/{student_id}`                             | Get detailed profile with linked user account                             |
| **Students**                      | `GET`                        | `/api/v1/students/{student_id}/summary`                     | Cumulative GPA, credits, term history & graduation status (`CO4337`)      |
| **Students**                      | `GET`                        | `/api/v1/students/{student_id}/current`                     | Enrolled courses in current active semester with lecturer details         |
| **Lecturers**                     | `GET`, `POST`                | `/api/v1/lecturers/`                                        | List lecturers (department filter) or create (`Admin`)                    |
| **Lecturers**                     | `GET`, `PUT`, `DELETE`       | `/api/v1/lecturers/{lecturer_id}`                           | Manage lecturer record                                                    |
| **Lecturers**                     | `GET`                        | `/api/v1/lecturers/{lecturer_id}/current`                   | All classes taught by lecturer in current active semester                 |
| **Courses**                       | `GET`, `POST`                | `/api/v1/courses/`                                          | List courses (search/pagination) or create                                |
| **Courses**                       | `GET`, `PUT`, `DELETE`       | `/api/v1/courses/{course_code}`                             | Get course details with prerequisite relations & evaluation scheme        |
| **Courses**                       | `GET`                        | `/api/v1/courses/{course_code}/assessment`                  | Get course evaluation weights (quiz, lab, btl, giua_ky, cuoi_ky)          |
| **Courses**                       | `POST`                       | `/api/v1/courses/{course_code}/prerequisites`               | Attach prerequisite rule                                                  |
| **Courses**                       | `DELETE`                     | `/api/v1/courses/prerequisites/{prerequisite_id}`           | Remove prerequisite relation                                              |
| **Curriculums**                   | `GET`                        | `/api/v1/curriculums/`                                      | List curriculums (cohort, major_code filter)                              |
| **Curriculums**                   | `GET`                        | `/api/v1/curriculums/knowledge-blocks`                      | List knowledge blocks across programs                                     |
| **Curriculums**                   | `GET`                        | `/api/v1/curriculums/{curriculum_id}`                       | Get curriculum details with knowledge blocks and mapped course structures |
| **Curriculums**                   | `GET`                        | `/api/v1/curriculums/{curriculum_id}/structures`            | Get curriculum program course distribution                                |
| **Semesters**                     | `GET`                        | `/api/v1/semesters/active`                                  | Get current active academic semester                                      |
| **Semesters**                     | `GET`, `POST`                | `/api/v1/semesters/`                                        | List (with `is_active` filter) and create academic semesters              |
| **Semesters**                     | `GET`, `PUT`, `DELETE`       | `/api/v1/semesters/{semester_code}`                         | Manage semester record (including `withdraw_deadline`)                    |
| **Classes**                       | `GET`, `POST`                | `/api/v1/classes/`                                          | List and create classes                                                   |
| **Classes**                       | `GET`, `PUT`, `DELETE`       | `/api/v1/classes/{class_id}`                                | Get class details (nested course, lecturer, term)                         |
| **Enrollments**                   | `GET`, `POST`                | `/api/v1/enrollments/`                                      | Register enrollment or search records                                     |
| **Enrollments**                   | `GET`                        | `/api/v1/enrollments/students/{student_id}`                 | Student transcript and grades by semester                                 |
| **Enrollments**                   | `GET`                        | `/api/v1/enrollments/classes/{class_id}`                    | Class grade roster                                                        |
| **Enrollments**                   | `GET`, `PUT`, `DELETE`       | `/api/v1/enrollments/{enrollment_id}`                       | Get, update grades/GPA/status, or delete single enrollment record         |
| **Predictions & XAI**             | `GET`                        | `/api/v1/predictions/health`                                | Health check & metadata for AI inference microservice (`Admin`)           |
| **Predictions & XAI**             | `GET`, `POST`                | `/api/v1/predictions/students/{student_id}` / `/student`    | AI failure prediction, GPA & SHAP explanations for student courses        |
| **Predictions & XAI**             | `POST`                       | `/api/v1/predictions/course`                                | Detailed outcome prediction & XAI factors for single course enrollment    |
| **Predictions & XAI**             | `POST`                       | `/api/v1/predictions/course/counterfactual`                 | Constrained counterfactual recourse plans & pedagogical advice            |
| **Predictions & XAI**             | `POST`                       | `/api/v1/predictions/course/advise-ai`                      | On-demand grounded Gemini AI advice with DB cache & Vietnamese fallback   |
| **Predictions & XAI**             | `GET`                        | `/api/v1/predictions/students/{student_id}/what-if/context` | Live graduation What-If academic snapshot, eligible courses & baseline    |
| **Predictions & XAI**             | `POST`                       | `/api/v1/predictions/student/what-if`                       | Simulate graduation CPA, knowledge-block spillover & regulation limits    |
| **Predictions & XAI**             | `POST`                       | `/api/v1/predictions/student/what-if/recommend`             | Goal-seeking optimal retake course planner within retake/credit caps      |
| **Predictions & XAI**             | `GET`, `POST`                | `/api/v1/predictions/classes/{class_id}` / `/class`         | Class batch risk prediction, analytics & student rankings for lecturers   |
| **Academic Advising & Messaging** | `GET`                        | `/api/v1/advising/unread-count`                             | Unread message badge count for current user                               |
| **Academic Advising & Messaging** | `GET`                        | `/api/v1/advising/notifications`                            | Cross-session advising notification feed (`all` / `received` / `sent`)    |
| **Academic Advising & Messaging** | `POST`                       | `/api/v1/advising/read-all`                                 | Mark all incoming advising notifications as read                          |
| **Academic Advising & Messaging** | `GET`, `POST`                | `/api/v1/advising/sessions`                                 | List or start advising conversations (idempotent `get_or_create`)         |
| **Academic Advising & Messaging** | `GET`                        | `/api/v1/advising/sessions/{session_id}`                    | Get single advising session details                                       |
| **Academic Advising & Messaging** | `GET`, `POST`                | `/api/v1/advising/sessions/{session_id}/messages`           | Chronological messages (`mark_read` optional, default `false`) & replies  |
| **Academic Advising & Messaging** | `POST`                       | `/api/v1/advising/sessions/{session_id}/read`               | Explicitly mark incoming messages in a session as read                    |
| **Academic Advising & Messaging** | `GET`, `POST`                | `/api/v1/advising/sessions/{session_id}/appointments`       | Schedule advising meetings (office/online consultation)                   |
| **Academic Advising & Messaging** | `PATCH`                      | `/api/v1/advising/appointments/{appointment_id}/status`     | Confirm (recipient-only), complete, or cancel advising appointment        |
| **Academic Advising & Messaging** | `GET`, `POST`                | `/api/v1/advising/sessions/{session_id}/tasks`              | Manage learning improvement action tasks for at-risk students             |
| **Academic Advising & Messaging** | `PATCH`                      | `/api/v1/advising/tasks/{task_id}/toggle`                   | Toggle action task completion status                                      |

### Key Academic Analytics & Business Features

1. **Extended Academic, Advising, Auth & ML Ops Schema (20 Tables)**:

   - 13 core academic tables aligned with `synthetic-data` (`users`, `admins`, `students`, `lecturers`, `curriculums`, `knowledge_blocks`, `program_structures`, `courses`, `course_assessments`, `course_prerequisites`, `semesters`, `classes`, `enrollments`), plus 4 advising tables (`advising_sessions`, `advising_messages`, `advising_appointments`, `advising_action_tasks`), `ai_advice_cache`, `refresh_tokens` (stateful HttpOnly cookie rotation & reuse detection), and `ml_jobs` (Admin ML sync/retrain lock & audit log).
2. **English Exemption System (`final_score = 12.0` / `status = Exempted`)**:

   - For recognized language exemptions (`LA1003`..`LA1009`), score `12.0` is registered.
   - It grants full credits towards graduation requirements (`total_passed_credits`).
   - The GPA/CPA calculation engine automatically excludes exempted and ungraded/withdrawn courses from the denominator (`total_graded_passed_credits`), preserving valid 4.0 numeric scale integrity.
3. **Holistic Student Profiles for AI Early Warning**:

   - `students` table incorporates academic and degree requirements context: `program`, `specialization`, `english_pass`, and accumulated social work days `ctxh_days`.
4. **Active Term & Withdraw Deadline Resolution**:

   - Semesters maintain an `is_active` boolean column (`S61` currently active) and optional `withdraw_deadline` used by counterfactual advising (`can_withdraw_hint`).
   - `GET /api/v1/semesters/active`: Fetches the currently running semester.
   - `GET /api/v1/students/{student_id}/current`: Automatically resolves the active term and returns enrolled courses with class code, section group, credit weight, and lecturer names.
5. **Student Academic Performance & Graduation Assessment**:

   - `GET /api/v1/students/{student_id}/summary`: Computes weighted Cumulative GPA (deduplicated per `course_code`, keeping highest grade on retakes), chronological per-semester GPA history, and graduation status (`is_graduated: true` when passing Graduation Thesis `CO4337`).
6. **Graduation Trajectory What-If Simulation & Retake Planner**:

   - `GET /api/v1/predictions/students/{student_id}/what-if/context`, `POST /api/v1/predictions/student/what-if`, and `POST /api/v1/predictions/student/what-if/recommend` compute live CPA, past retake credits, knowledge-block spillover effects, credit/retake regulation caps, and optimal retake course recommendations without trusting client-supplied CPA figures.
7. **On-Demand Grounded Gemini AI Advisor (`POST /api/v1/predictions/course/advise-ai`)**:

   - Strips all PII before calling Gemini Interactions API, supports thread-safe round-robin multi-key rotation (max 3 attempts & bounded elapsed time budget, aborting immediately on non-retryable `400`), caches responses in PostgreSQL (`ai_advice_cache`) keyed by state hash including `GEMINI_MODEL`, `GEMINI_THINKING_LEVEL`, and prompt digest, and safely falls back to deterministic Vietnamese Markdown advice (with Vietnamese score-component labels) when Gemini or cache persistence is unavailable.
8. **Lecturer Active Teaching Load & Two-Way Advising**:

   - `GET /api/v1/lecturers/{lecturer_id}/current` retrieves all classes taught in the active term with enrollment counts, integrated with `/api/v1/advising/*` sessions, notifications, appointments, and action tasks.

---

## 7. Development Rules & Conventions

This codebase strictly adheres to the specifications defined in `.agent/rules/fastapi-backend.md`:

1. **Synchronous Session & Threadpool Isolation**: Standard database-bound routes and repositories are written as synchronous `def` functions using `SessionDep`. `async def` routes calling external I/O (`model_client`, Gemini API) offload synchronous SQLAlchemy queries via `run_in_threadpool` and `SessionFactoryDep` so PostgreSQL connections are never held idle during network waits.
2. **Thin API Layer**: Route handlers delegate queries to `app/repositories/` and analytics/integrations to `app/services/`.
3. **Standardized Error Envelope & Rate Limiting**: Domain exceptions (`AppException` subclasses in `app/core/exceptions.py`) and validation/DB errors are formatted uniformly with top-level `detail` plus a structured `error` object (`code`, `message`, `status`, `path`, `timestamp`, `details`). Sensitive endpoints (`auth/login`, `auth/refresh`, `advise-ai` with `force_refresh`) are protected by `SlidingWindowRateLimiter`.
4. **Data Isolation**: Response schemas enforce `from_attributes=True` and omit sensitive fields (such as `password_hash`).
