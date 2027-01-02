# API Specification & Frontend Integration Guide

> **System**: Student Academic Performance & Dropout Early Warning System (*Hệ thống Cảnh báo Rủi ro ĐACN*)
> **API Version**: `0.1.0`
> **Base URL**: `http://localhost:8000/api/v1`
> **Swagger UI (Interactive Docs)**: [http://localhost:8000/docs](http://localhost:8000/docs)
> **ReDoc**: [http://localhost:8000/redoc](http://localhost:8000/redoc)

---

## Table of Contents

1. [General Conventions &amp; Guidelines](#1-general-conventions--guidelines)
2. [Authentication &amp; Authorization](#2-authentication--authorization)
3. [Error Handling &amp; Status Codes](#3-error-handling--status-codes)
4. [Endpoint Reference by Module](#4-endpoint-reference-by-module)
   - [Authentication](#authentication)
   - [Users](#users)
   - [Admins](#admins)
   - [Students](#students)
   - [Lecturers](#lecturers)
   - [Courses &amp; Prerequisites](#courses--prerequisites)
   - [Curriculums &amp; Program Structures](#curriculums--program-structures)
   - [Semesters](#semesters)
   - [Academic Classes](#academic-classes)
   - [Enrollments &amp; Grades](#enrollments--grades)
   - [Predictions &amp; Explainable AI (XAI)](#predictions--explainable-ai-xai)
   - [Academic Advising &amp; Two-Way Messaging](#academic-advising--two-way-messaging)
   - [Admin ML Operations](#admin-ml-operations-apiv1adminml)
   - [System Health](#system-health)
5. [TypeScript Interfaces &amp; DTOs](#5-typescript-interfaces--dtos)
6. [Frontend Auth Architecture (In-Memory Access Token + HttpOnly Refresh Cookie)](#6-frontend-auth-architecture-in-memory-access-token--httponly-refresh-cookie)

---

## 1. General Conventions & Guidelines

- **Base Path**: All domain routes are prefixed with `/api/v1`.
- **Content-Type**: Requests with a JSON body must include header `'Content-Type': 'application/json'`.
- **Response Format**: All API responses return standard JSON objects or arrays.
- **Pagination Standard**:
  All listing endpoints support uniform pagination query parameters:
  - `skip` (*integer*, optional, default: `0`, minimum: `0`): Number of records to skip.
  - `limit` (*integer*, optional, default: `100`, range: `1` to `500`): Maximum number of records to return.

---

## 2. Authentication & Authorization

The system utilizes **JWT (JSON Web Token)** authentication with token separation (Access Token & Refresh Token).

### Token Types & Storage

| Token Type              | Lifespan             | Storage Mechanism                              | Purpose                                                                |
| ----------------------- | -------------------- | ---------------------------------------------- | ---------------------------------------------------------------------- |
| **Access Token**  | Short-lived (15 min) | **In-Memory RAM only** (never `localStorage`)  | Sent in `Authorization: Bearer <token>` header for protected endpoints |
| **Refresh Token** | Long-lived (7 days)  | **`HttpOnly; Secure; SameSite=Lax` Cookie** (`Path=/api/v1/auth`) | Managed by browser only; single-use rotation + DB reuse detection |

> [!IMPORTANT]
> **Allowlist RBAC & CSRF**: Only `POST /api/v1/auth/login`, `POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout`, and `GET /health` do not require a Bearer Access Token. Cookie-authenticated endpoints (`/auth/refresh`, `/auth/logout`) require a non-empty `X-Requested-With` CSRF header (e.g. `XMLHttpRequest`); if the `Origin` header is present, it must match `BACKEND_CORS_ORIGINS` or this service's own origin (`{scheme}://{host}`). Every other endpoint under `/api/v1/*` requires a valid Bearer Access Token and enforces strict role + resource-ownership checks (`student` self-only, `lecturer` teaching-scope only, `admin` full access).

### Authorization Header

For endpoints requiring authentication, send the access token in the HTTP header:

```http
Authorization: Bearer <access_token>
```

### Roles (`role`)

- `admin`: Full administrative access.
- `lecturer`: Academic staff / instructor.
- `student`: Enrolled student.

---

## 3. Error Handling & Status Codes

### Standard HTTP Status Codes

| Status                                  | Meaning           | Scenario                                                                                                           |
| --------------------------------------- | ----------------- | ------------------------------------------------------------------------------------------------------------------ |
| **`200 OK`**                    | Success           | Request succeeded and returned data                                                                                |
| **`201 Created`**               | Created           | Resource successfully created (POST)                                                                               |
| **`204 No Content`**            | Deleted           | Resource successfully deleted (DELETE)                                                                             |
| **`400 Bad Request`**           | Client Error      | Malformed business logic or invalid domain rule (`BUSINESS_RULE_VIOLATION`)                                        |
| **`401 Unauthorized`**          | Auth Error        | Missing token, invalid token, or expired credentials                                                               |
| **`403 Forbidden`**             | Permission Denied | Authenticated user lacks required role or resource ownership (`FORBIDDEN`)                                         |
| **`404 Not Found`**             | Resource Missing  | Entity with requested ID does not exist (`ENTITY_NOT_FOUND`)                                                       |
| **`409 Conflict`**              | Conflict          | Duplicate key (`ENTITY_ALREADY_EXISTS`), DB constraint (`DATABASE_INTEGRITY_ERROR`), or invalid state transition   |
| **`422 Unprocessable Content`** | Validation Error  | Pydantic schema validation failed (`VALIDATION_ERROR`)                                                             |
| **`429 Too Many Requests`**     | Rate Limited      | Sliding-window rate limit exceeded (Login, Refresh, AI Force Refresh)                                              |
| **`500 Internal Server Error`** | Server Error      | Unhandled backend exception (`INTERNAL_SERVER_ERROR`)                                                              |
| **`502 Bad Gateway`**           | Upstream Error    | AI Model Service returned an unexpected HTTP error (`5xx`, `401`, `403` mapped to `UPSTREAM_MODEL_ERROR`)           |
| **`503 Service Unavailable`**     | Upstream Down     | AI Model Service (`:8001`) is unreachable, timed out, or models not loaded (`EXTERNAL_SERVICE_UNAVAILABLE`)        |

### Error Response Schemas

All error responses from global exception handlers (`app/core/exceptions.py`) preserve top-level `detail` for backward compatibility while attaching a structured `error` envelope (`code`, `message`, `status`, `path`, `timestamp`, `details`).

#### Standard Business & Domain Error (`400`, `401`, `403`, `404`, `409`, `429`, `502`, `503`)

```json
{
  "detail": "Student 'SV617037' not found",
  "error": {
    "code": "ENTITY_NOT_FOUND",
    "message": "Student 'SV617037' not found",
    "status": 404,
    "path": "/api/v1/students/SV617037",
    "timestamp": "2026-12-03T03:00:00.000000+00:00",
    "details": null
  }
}
```

Common machine-readable `error.code` values:
- `UNAUTHORIZED` (`401`), `FORBIDDEN` (`403`), `CSRF_HEADER_MISSING` (`403`), `CSRF_ORIGIN_FORBIDDEN` (`403`), `BUSINESS_RULE_VIOLATION` (`400`), `GRADED_ENROLLMENTS_EXIST` (`400`)
- `ENTITY_NOT_FOUND` (`404`), `ENTITY_ALREADY_EXISTS` (`409`), `DATABASE_INTEGRITY_ERROR` (`409`), `INVALID_APPOINTMENT_STATE` (`409`), `ML_JOB_CONFLICT` (`409`)
- `VALIDATION_ERROR` (`422`), `RATE_LIMIT_EXCEEDED` (`429`), `ML_COOLDOWN_ACTIVE` (`429`, with `Retry-After` header and `error.details.retry_after_seconds`)
- `UPSTREAM_MODEL_ERROR` (`502`, or `400`/`422` forwarded from Model Service), `UPSTREAM_MODEL_AUTH_ERROR` (`502` on internal admin secret mismatch), `EXTERNAL_SERVICE_UNAVAILABLE` (`503`), `INTERNAL_SERVER_ERROR` (`500`)

#### Validation Error (`422 Unprocessable Content`)

Returned when payload fails Pydantic validation (e.g. invalid email format, missing required body field):

```json
{
  "detail": [
    {
      "type": "missing",
      "loc": ["body", "email"],
      "msg": "Field required",
      "input": {}
    }
  ],
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request validation failed",
    "status": 422,
    "path": "/api/v1/users/",
    "timestamp": "2026-12-03T03:00:00.000000+00:00",
    "details": [
      {
        "field": "body.email",
        "message": "Field required",
        "type": "missing"
      }
    ]
  }
}
```

---

## 4. Endpoint Reference by Module

---

### Authentication

#### 1. User Login

- **Endpoint**: `POST /api/v1/auth/login`
- **Auth Required**: No
- **Headers**: `Content-Type: application/json` (Frontend) or `application/x-www-form-urlencoded` (Swagger OAuth2 Authorize)
- **Request Body**:

  ```json
  {
    "email": "user@university.edu.vn",
    "password": "mySecurePassword123"
  }
  ```

  > [!NOTE]
  > Frontend clients should send JSON with `email` and `password`. For Swagger UI OAuth2 convenience, `application/x-www-form-urlencoded` with `username` (or `email`) and `password` is also accepted.
  >
- **Response (`200 OK`)**:

  Sets `Set-Cookie: refresh_token=<jwt>; HttpOnly; Secure; SameSite=Lax; Path=/api/v1/auth; Max-Age=604800` and returns only the short-lived access token in JSON:

  ```json
  {
    "access_token": "eyJhbGciOiJIUzI1NiIsIn...",
    "token_type": "bearer",
    "expires_in": 900
  }
  ```
- **Error Codes**: `401 Unauthorized` (incorrect credentials), `422 Unprocessable Content` (invalid JSON, email, or missing body), `429 Too Many Requests` (rate limit: 10 requests / 60s per IP).

---

#### 2. Rotate Refresh Token (Silent Refresh)

- **Endpoint**: `POST /api/v1/auth/refresh`
- **Auth Required**: `HttpOnly` cookie `refresh_token` (`withCredentials: true`, no JSON body)
- **Required Headers**: `X-Requested-With: XMLHttpRequest` (CSRF protection)
- **Behavior**: Enforces stateful single-use rotation in DB (`refresh_tokens`). Replaying an already-rotated or revoked refresh token immediately revokes the entire session `family_id`, clears the cookie, and returns `401 Unauthorized`.
- **Response (`200 OK`)**:
  Sets a rotated `Set-Cookie: refresh_token=<new_jwt>; ...` and returns:
  ```json
  {
    "access_token": "eyJhbGciOiJIUzI1NiIsIn...",
    "token_type": "bearer",
    "expires_in": 900
  }
  ```
- **Error Codes**: `401 Unauthorized` (missing/expired/revoked/reused refresh cookie; server clears stale cookie), `403 Forbidden` (missing `X-Requested-With` or disallowed `Origin`), `429 Too Many Requests` (rate limit: 20 requests / 60s per IP).

---

#### 3. Logout Current Session

- **Endpoint**: `POST /api/v1/auth/logout`
- **Auth Required**: `HttpOnly` cookie `refresh_token` (`withCredentials: true`)
- **Required Headers**: `X-Requested-With: XMLHttpRequest` (CSRF protection)
- **Response (`200 OK`)**: Revokes the current session `family_id` in DB, clears the `HttpOnly` cookie, and returns:
  ```json
  {
    "message": "Logged out successfully",
    "revoked_sessions": null
  }
  ```

---

#### 4. Logout All Devices

- **Endpoint**: `POST /api/v1/auth/logout-all`
- **Auth Required**: Yes (`Bearer <access_token>`)
- **Response (`200 OK`)**: Revokes every active refresh token family for the authenticated user across all devices and clears the current browser cookie:
  ```json
  {
    "message": "Logged out from all sessions",
    "revoked_sessions": 2
  }
  ```

---

### Users

#### 1. Get Current User Profile

- **Endpoint**: `GET /api/v1/users/me`
- **Auth Required**: Yes (`Bearer <access_token>`)
- **Response (`200 OK`)**:
  ```json
  {
    "id": "123e4567-e89b-12d3-a456-426614174000",
    "user_code": "SV617037",
    "name": "Nguyen Van A",
    "email": "vana@university.edu.vn",
    "role": "student",
    "title": null
  }
  ```

---

#### 2. List Users

- **Endpoint**: `GET /api/v1/users/`
- **Auth Required**: Yes (`Admin` only)
- **Query Parameters**:
  - `skip` (*integer*, default: `0`): Offset.
  - `limit` (*integer*, default: `100`): Maximum count.
  - `role` (*string*, optional): Filter by role (`admin`, `lecturer`, `student`).
  - `search` (*string*, optional): Keyword search across name, user_code, or email.
- **Response (`200 OK`)**: Array of `UserResponse`.

---

#### 3. Create User Account

- **Endpoint**: `POST /api/v1/users/`
- **Auth Required**: Yes (`Admin` only)
- **Validation Rules**: `role` must be `'student' | 'lecturer' | 'admin'`; `email` is normalized to lowercase; `password` must be `6..72` UTF-8 bytes (`bcrypt` limit).
- **Request Body**:
  ```json
  {
    "user_code": "SV617037",
    "name": "Nguyen Van A",
    "email": "vana@university.edu.vn",
    "role": "student",
    "title": null,
    "password": "Password123!"
  }
  ```
- **Response (`201 Created`)**: `UserResponse`
- **Error Codes**: `403 Forbidden` (non-admin), `409 Conflict` (user_code or email already exists).

---

#### 4. Get User by ID

- **Endpoint**: `GET /api/v1/users/{user_id}`
- **Auth Required**: Yes (`Admin` or self `current_user.id == user_id`)
- **Path Parameters**: `user_id` (*UUID string*)
- **Response (`200 OK`)**: `UserResponse`
- **Error Codes**: `403 Forbidden`, `404 Not Found`

---

#### 5. Update User Profile

- **Endpoint**: `PUT /api/v1/users/{user_id}`
- **Auth Required**: Yes (`Admin` or self `current_user.id == user_id`)
- **Authorization Rules**: Non-admins cannot change `role` or `email` (`403 Forbidden`). Admins cannot downgrade their own `role` (`400 Bad Request`). Duplicate normalized `email` returns `409 Conflict`.
- **Path Parameters**: `user_id` (*UUID string*)
- **Request Body** (all fields optional):
  ```json
  {
    "name": "Nguyen Van B",
    "email": "vanb@university.edu.vn",
    "role": "lecturer",
    "title": "ThS",
    "password": "NewPassword456"
  }
  ```
- **Response (`200 OK`)**: Updated `UserResponse`

---

#### 6. Delete User Account

- **Endpoint**: `DELETE /api/v1/users/{user_id}`
- **Auth Required**: Yes (`Admin` only; admins cannot delete their own account → `400 Bad Request`)
- **Path Parameters**: `user_id` (*UUID string*)
- **Response (`204 No Content`)**: Empty response body

---

### Admins

#### 1. Get System-Wide Statistics (Admin Dashboard)

- **Endpoint**: `GET /api/v1/admins/stats`
- **Auth Required**: Yes (`Admin` only)
- **Description**: Returns exact SQL `COUNT(*)` totals across core entities without pagination truncation.
- **Response (`200 OK`)**: `AdminSystemStatsResponse`
  ```json
  {
    "users_count": 12450,
    "students_count": 11051,
    "lecturers_count": 180,
    "admins_count": 5,
    "courses_count": 210,
    "active_classes_count": 340,
    "semesters_count": 16,
    "curriculums_count": 12,
    "active_semester_code": "S61"
  }
  ```

---

#### 2. List Administrators

- **Endpoint**: `GET /api/v1/admins/`
- **Auth Required**: Yes (`Admin` only)
- **Query Parameters**: `skip` (`0`), `limit` (`100`), `department` (*string*, optional), `search` (*string*, optional)
- **Response (`200 OK`)**: Array of `AdminResponse`.

---

#### 3. Create Administrator

- **Endpoint**: `POST /api/v1/admins/`
- **Auth Required**: Yes (`Admin` only)
- **Request Body**:
  ```json
  {
    "admin_id": "AD00001",
    "department": "Phong Dao Tao",
    "user_id": "123e4567-e89b-12d3-a456-426614174000"
  }
  ```
- **Response (`201 Created`)**: `AdminResponse`

---

#### 4. Get Administrator Details

- **Endpoint**: `GET /api/v1/admins/{admin_id}`
- **Auth Required**: Yes (`Admin` only)
- **Response (`200 OK`)**: `AdminDetailResponse` (includes nested `user`).

---

#### 5. Update Administrator

- **Endpoint**: `PUT /api/v1/admins/{admin_id}`
- **Auth Required**: Yes (`Admin` only)
- **Request Body** (optional fields): `department`, `user_id`
- **Response (`200 OK`)**: `AdminResponse`

---

#### 6. Delete Administrator

- **Endpoint**: `DELETE /api/v1/admins/{admin_id}`
- **Auth Required**: Yes (`Admin` only; admins cannot delete their own admin profile → `400 Bad Request`)
- **Response (`204 No Content`)**

---

### Students

#### 1. List Students

- **Endpoint**: `GET /api/v1/students/`
- **Auth Required**: Yes (`Admin` only)
- **Query Parameters**:
  - `skip`, `limit`
  - `cohort` (*string*, optional): e.g. `K26`, `2022`
  - `major` (*string*, optional): e.g. `Khoa hoc May tinh`
  - `search` (*string*, optional): Search keyword
- **Response (`200 OK`)**: Array of `StudentResponse`:
  ```json
  [
    {
      "student_id": "SV617037",
      "cohort": "K26",
      "major": "Khoa hoc May tinh",
      "program": "Dai tra",
      "specialization": "Cong nghe phan mem",
      "english_pass": true,
      "ctxh_days": 15,
      "user_id": "123e4567-e89b-12d3-a456-426614174000"
    }
  ]
  ```

---

#### 2. Create Student Record

- **Endpoint**: `POST /api/v1/students/`
- **Auth Required**: Yes (`Admin` only)
- **Request Body**:
  ```json
  {
    "student_id": "SV617037",
    "cohort": "K26",
    "major": "Khoa hoc May tinh",
    "program": "Dai tra",
    "specialization": "Cong nghe phan mem",
    "english_pass": true,
    "ctxh_days": 15,
    "user_id": "123e4567-e89b-12d3-a456-426614174000"
  }
  ```
- **Response (`201 Created`)**: `StudentResponse`

---

#### 3. Get Student Details (with Linked User Profile)

- **Endpoint**: `GET /api/v1/students/{student_id}`
- **Auth Required**: Yes (`Admin`, student self, or `Lecturer` teaching this student)
- **Path Parameters**: `student_id` (*string*)
- **Response (`200 OK`)**:
  ```json
  {
    "student_id": "SV617037",
    "cohort": "K26",
    "major": "Khoa hoc May tinh",
    "program": "Dai tra",
    "specialization": "Cong nghe phan mem",
    "english_pass": true,
    "ctxh_days": 15,
    "user_id": "123e4567-e89b-12d3-a456-426614174000",
    "user": {
      "id": "123e4567-e89b-12d3-a456-426614174000",
      "user_code": "SV617037",
      "name": "Nguyen Van A",
      "email": "vana@university.edu.vn",
      "role": "student",
      "title": null
    }
  }
  ```

---

#### 4. Get Student Academic Summary & Semester GPA History

- **Endpoint**: `GET /api/v1/students/{student_id}/summary`
- **Auth Required**: Yes (`Admin`, student self, or `Lecturer` teaching this student)
- **Path Parameters**: `student_id` (*string*)
- **Description**: Returns the student's overall Cumulative GPA (deduplicated per `course_code`, keeping highest GPA on retaken/improved courses, excluding `dropped`/`withdrawn`), total degree credits accumulated (including exempted courses such as `LA1003`..`LA1009` with `final_score = 12.0`), total attempted credits, and chronological term GPA breakdown for each semester studied.

> [!NOTE]
> **Exempted Courses (`final_score = 12.0`)**: In university business rules, English exemption courses grant full academic credits towards graduation (`total_passed_credits`), but are excluded from the denominator in GPA weighted calculations to preserve numeric scale integrity.

- **Response (`200 OK`)**:
  ```json
  {
    "student_id": "SV316593",
    "cumulative_gpa": 2.38,
    "total_passed_credits": 127,
    "total_attempted_credits": 127,
    "passed_courses_count": 44,
    "failed_courses_count": 0,
    "is_graduated": true,
    "semester_gpas": [
      {
        "semester_code": "S01",
        "gpa": 2.09,
        "semester_gpa": 2.09,
        "attempted_credits": 16,
        "passed_credits": 16,
        "courses_count": 6
      },
      {
        "semester_code": "S02",
        "gpa": 2.38,
        "semester_gpa": 2.38,
        "attempted_credits": 17,
        "passed_credits": 17,
        "courses_count": 8
      }
    ]
  }
  ```
- **Error Codes**: `403 Forbidden`, `404 Not Found` (student with ID does not exist).

---

#### 5. Get Enrolled Courses in Current Active Semester

- **Endpoint**: `GET /api/v1/students/{student_id}/current`
- **Auth Required**: Yes (`Admin`, student self, or `Lecturer` teaching this student)
- **Path Parameters**: `student_id` (*string*)
- **Description**: Returns all courses registered by the student in the current active academic term (dynamically resolved from active semester, currently `S61`), including class code, section group, credit weight, and lecturer details.
- **Response (`200 OK`)**:
  ```json
  [
    {
      "course_code": "CO4029",
      "course_name": "Đồ án Chuyên ngành",
      "credits": 2,
      "class_id": "S61_CO4029_L01",
      "class_group": "L01",
      "lecturer_id": "GV00026",
      "lecturer_name": "Ngô Quốc An",
      "retaken": false,
      "status": null
    },
    {
      "course_code": "SP1037",
      "course_name": "Tư tưởng Hồ Chí Minh",
      "credits": 2,
      "class_id": "S61_SP1037_L03",
      "class_group": "L03",
      "lecturer_id": "GV00027",
      "lecturer_name": "Huỳnh Ngọc Khôi",
      "retaken": false,
      "status": null
    }
  ]
  ```
- **Error Codes**:
  - `403 Forbidden`: Insufficient permissions.
  - `404 Not Found`:
    - Student does not exist: `{"detail": "Student 'SV617037' not found"}`
    - Student already graduated: `{"detail": "Student 'SV316593' has already graduated and has no registered classes in semester S61"}`
    - Student not registered in current semester: `{"detail": "Student 'SV664698' has not registered for any classes in semester S61"}`

---

#### 6. Update Student Record

- **Endpoint**: `PUT /api/v1/students/{student_id}`
- **Auth Required**: Yes (`Admin` only)
- **Request Body** (all fields optional):
  ```json
  {
    "cohort": "K26",
    "major": "Khoa hoc May tinh",
    "program": "Dai tra",
    "specialization": "He thong thong tin",
    "english_pass": true,
    "ctxh_days": 18,
    "user_id": "123e4567-e89b-12d3-a456-426614174000"
  }
  ```
- **Response (`200 OK`)**: `StudentResponse`

---

#### 7. Delete Student Record

- **Endpoint**: `DELETE /api/v1/students/{student_id}`
- **Auth Required**: Yes (`Admin` only)
- **Response (`204 No Content`)**
- **Error Codes**: `400 Bad Request` (`GRADED_ENROLLMENTS_EXIST` — blocked if official graded enrollment records exist), `403 Forbidden`, `404 Not Found`.

---

### Lecturers

#### 1. List Lecturers

- **Endpoint**: `GET /api/v1/lecturers/`
- **Auth Required**: Yes (`Admin` only)
- **Query Parameters**:
  - `skip`, `limit`
  - `department` (*string*, optional): Filter by department name
  - `search` (*string*, optional): Search keyword
- **Response (`200 OK`)**: Array of `LecturerResponse`.

---

#### 2. Create Lecturer Record

- **Endpoint**: `POST /api/v1/lecturers/`
- **Auth Required**: Yes (`Admin` only)
- **Request Body**:
  ```json
  {
    "lecturer_id": "GV00001",
    "departments": "Khoa Khoa học & Kỹ thuật Máy tính",
    "user_id": "123e4567-e89b-12d3-a456-426614174000"
  }
  ```
- **Response (`201 Created`)**: `LecturerResponse`

---

#### 3. Get Lecturer Details (with Linked User Profile)

- **Endpoint**: `GET /api/v1/lecturers/{lecturer_id}`
- **Auth Required**: Yes (`Admin` or self `lecturer_id == current_user.user_code`)
- **Response (`200 OK`)**: `LecturerDetailResponse` (includes nested `user` object).

---

#### 4. Get Classes Taught by Lecturer in Current Active Semester

- **Endpoint**: `GET /api/v1/lecturers/{lecturer_id}/current`
- **Auth Required**: Yes (`Admin` or self `lecturer_id == current_user.user_code`)
- **Path Parameters**: `lecturer_id` (*string*)
- **Description**: Returns all academic classes assigned to this lecturer for the currently active semester (dynamically resolved from `semesters.is_active = true`, e.g. `S61`), including course details and enrolled student count.
- **Response (`200 OK`)**:
  ```json
  [
    {
      "class_id": "S61_CO1005_L01",
      "class_group": "L01",
      "course_code": "CO1005",
      "course_name": "Nhập môn Điện toán",
      "credits": 3,
      "semester_code": "S61",
      "academic_year": "2026-2027",
      "term": 1,
      "total_students": 116
    },
    {
      "class_id": "S61_CO3139_L01",
      "class_group": "L01",
      "course_code": "CO3139",
      "course_name": "Chuyển đổi số",
      "credits": 3,
      "semester_code": "S61",
      "academic_year": "2026-2027",
      "term": 1,
      "total_students": 70
    }
  ]
  ```
- **Error Codes**:
  - `403 Forbidden`: Lecturer accessing another lecturer's classes, or student role.
  - `404 Not Found`: Lecturer with ID does not exist (`{"detail": "Lecturer 'GV99999' not found"}`).

---

#### 5. Update Lecturer

- **Endpoint**: `PUT /api/v1/lecturers/{lecturer_id}`
- **Auth Required**: Yes (`Admin` or self; non-admin lecturers cannot reassign `user_id` → `403 Forbidden`)
- **Request Body**: `departments`, `user_id`
- **Response (`200 OK`)**: `LecturerResponse`

---

#### 6. Delete Lecturer

- **Endpoint**: `DELETE /api/v1/lecturers/{lecturer_id}`
- **Auth Required**: Yes (`Admin` only)
- **Response (`204 No Content`)**

---

### Courses & Prerequisites

#### 1. List Courses

- **Endpoint**: `GET /api/v1/courses/`
- **Auth Required**: Yes (Any authenticated user)
- **Query Parameters**: `skip`, `limit`, `search`
- **Response (`200 OK`)**:
  ```json
  [
    {
      "course_code": "CS101",
      "course_name": "Nhập môn Lập trình",
      "credits": 4
    }
  ]
  ```

---

#### 2. Create Course

- **Endpoint**: `POST /api/v1/courses/`
- **Auth Required**: Yes (Admin only)
- **Request Body**:
  ```json
  {
    "course_code": "CS102",
    "course_name": "Cấu trúc dữ liệu & Giải thuật",
    "credits": 4
  }
  ```
- **Response (`201 Created`)**: `CourseResponse`

---

#### 3. Get Course with Prerequisites & Assessment Weights

- **Endpoint**: `GET /api/v1/courses/{course_code}`
- **Auth Required**: Yes (Any authenticated user)
- **Response (`200 OK`)**:
  ```json
  {
    "course_code": "CO2003",
    "course_name": "Cấu trúc dữ liệu và Giải thuật",
    "credits": 4,
    "prerequisites": [
      {
        "course_prerequisite_id": 1,
        "course_code": "CO2003",
        "related_course_code": "CO1005",
        "relation_type": "PREREQ"
      }
    ],
    "assessment": {
      "course_code": "CO2003",
      "course_category": "Core",
      "quiz": 0,
      "lab": 20,
      "btl": 30,
      "giua_ky": 0,
      "cuoi_ky": 50
    }
  }
  ```

---

#### 4. Update Course

- **Endpoint**: `PUT /api/v1/courses/{course_code}`
- **Auth Required**: Yes (Admin only)
- **Request Body**: `course_name`, `credits`
- **Response (`200 OK`)**: `CourseResponse`

---

#### 5. Delete Course

- **Endpoint**: `DELETE /api/v1/courses/{course_code}`
- **Auth Required**: Yes (Admin only)
- **Response (`204 No Content`)**

---

#### 6. Add Prerequisite Relation

- **Endpoint**: `POST /api/v1/courses/{course_code}/prerequisites`
- **Auth Required**: Yes (Admin only)
- **Business Rules & Error Codes**:
  - `400 Bad Request`: Self-prerequisite (`course_code == related_course_code`) or URL/body `course_code` mismatch.
  - `409 Conflict`: Duplicate prerequisite relation already exists.
- **Request Body**:
  ```json
  {
    "course_code": "CS102",
    "related_course_code": "CS101",
    "relation_type": "PREREQ"
  }
  ```
- **Response (`201 Created`)**: `CoursePrerequisiteResponse`

---

#### 7. Delete Prerequisite Relation

- **Endpoint**: `DELETE /api/v1/courses/prerequisites/{prerequisite_id}`
- **Auth Required**: Yes (Admin only)
- **Path Parameters**: `prerequisite_id` (*integer*)
- **Response (`204 No Content`)**

---

#### 8. Get Course Assessment Weights

- **Endpoint**: `GET /api/v1/courses/{course_code}/assessment`
- **Auth Required**: Yes (Any authenticated user)
- **Path Parameters**: `course_code` (*string*, e.g. `CO2003`)
- **Description**: Returns the percentage breakdown of assessment components (quiz, lab, btl, giua_ky, cuoi_ky) and the course category.
- **Response (`200 OK`)**:
  ```json
  {
    "course_code": "CO2003",
    "course_category": "Core",
    "quiz": 0,
    "lab": 20,
    "btl": 30,
    "giua_ky": 0,
    "cuoi_ky": 50
  }
  ```
- **Error Codes**: `404 Not Found` (if no assessment scheme is registered for this course).

---

### Curriculums & Program Structures

#### 1. List Curriculums

- **Endpoint**: `GET /api/v1/curriculums/`
- **Auth Required**: Yes (Any authenticated user)
- **Query Parameters**:
  - `cohort` (*string*, optional): Filter by cohort (e.g. `K20`, `K21`)
  - `major_code` (*string*, optional): Filter by major code (e.g. `7480201`)
  - `skip` (*integer*, optional, default: `0`)
  - `limit` (*integer*, optional, default: `100`)
- **Response (`200 OK`)**: Array of `CurriculumResponse`:
  ```json
  [
    {
      "curriculum_id": "KHMT_K20",
      "curriculum_name": "Chương trình Đào tạo Cử nhân Khoa học Máy tính K20",
      "major_code": "7480201",
      "major_name": "Khoa học Máy tính",
      "cohort": "K20",
      "academic_year_start": 2020,
      "total_credits": 128.0,
      "base_curriculum_id": null,
      "faculty": "Khoa Khoa học và Kỹ thuật Máy tính"
    }
  ]
  ```

---

#### 2. Get Curriculum Details & Knowledge Blocks

- **Endpoint**: `GET /api/v1/curriculums/{curriculum_id}`
- **Auth Required**: Yes (Any authenticated user)
- **Path Parameters**: `curriculum_id` (*string*, e.g. `KHMT_K20`)
- **Description**: Returns curriculum master data along with the grouped knowledge blocks and mapped course structures.
- **Response (`200 OK`)**:
  ```json
  {
    "curriculum_id": "KHMT_K20",
    "curriculum_name": "Chương trình Đào tạo Cử nhân Khoa học Máy tính K20",
    "major_code": "7480201",
    "major_name": "Khoa học Máy tính",
    "cohort": "K20",
    "academic_year_start": 2020,
    "total_credits": 128.0,
    "base_curriculum_id": null,
    "faculty": "Khoa Khoa học và Kỹ thuật Máy tính",
    "structures": [
      {
        "structure_id": 1,
        "curriculum_id": "KHMT_K20",
        "course_code": "CO2003",
        "block_id": "KB_CS_CORE",
        "course_type": "BB",
        "elective_group": null,
        "specialization": null,
        "credits": 4,
        "recommended_semester": "HK3",
        "prerequisites": "CO1005",
        "knowledge_block": {
          "block_id": "KB_CS_CORE",
          "block_code": "CS_CORE",
          "block_name_vi": "Khối kiến thức Cơ sở nhóm ngành",
          "block_name_en": "Computer Science Core",
          "category": "Core",
          "required_credits": 32.0,
          "description": "Bắt buộc đối với toàn ngành KHMT"
        }
      }
    ]
  }
  ```
- **Error Codes**: `404 Not Found` (curriculum does not exist).

---

#### 3. Get Curriculum Course Structures

- **Endpoint**: `GET /api/v1/curriculums/{curriculum_id}/structures`
- **Auth Required**: Yes (Any authenticated user)
- **Path Parameters**: `curriculum_id` (*string*)
- **Description**: Returns all mapped course allocations in the curriculum, including recommended semester, compulsory/elective designation (`BB`/`TC`), credits, and knowledge block metadata.
- **Response (`200 OK`)**: Array of `CurriculumStructureItem` (includes `knowledge_block` without nested `curriculum`).

---

#### 4. List Knowledge Blocks

- **Endpoint**: `GET /api/v1/curriculums/knowledge-blocks`
- **Auth Required**: Yes (Any authenticated user)
- **Query Parameters**:
  - `category` (*string*, optional): Filter by category (e.g. `General`, `Core`, `Specialized`)
  - `skip` (*integer*, optional, default: `0`)
  - `limit` (*integer*, optional, default: `100`)
- **Response (`200 OK`)**: Array of `KnowledgeBlockResponse`:
  ```json
  [
    {
      "block_id": "KB_GENERAL",
      "block_code": "GENERAL",
      "block_name_vi": "Khối kiến thức Giáo dục đại cương",
      "block_name_en": "General Education",
      "category": "General",
      "required_credits": 28.0,
      "description": "Các môn lý luận chính trị, toán, khoa học tự nhiên"
    },
    {
      "block_id": "KB_CS_CORE",
      "block_code": "CS_CORE",
      "block_name_vi": "Khối kiến thức Cơ sở nhóm ngành",
      "block_name_en": "Computer Science Core",
      "category": "Core",
      "required_credits": 32.0,
      "description": "Bắt buộc đối với toàn ngành KHMT"
    }
  ]
  ```

---

### Semesters

#### 1. List Semesters

- **Endpoint**: `GET /api/v1/semesters/`
- **Auth Required**: Yes (Any authenticated user)
- **Query Parameters**:
  - `skip`, `limit`
  - `academic_year` (*string*, optional): e.g. `2023-2024`
  - `is_active` (*boolean*, optional): Filter by active status (`true` / `false`)
- **Response (`200 OK`)**:
  ```json
  [
    {
      "semester_code": "S61",
      "academic_year": "2026-2027",
      "term": 1,
      "is_active": true,
      "withdraw_deadline": null
    },
    {
      "semester_code": "S52",
      "academic_year": "2025-2026",
      "term": 2,
      "is_active": false,
      "withdraw_deadline": null
    }
  ]
  ```

---

#### 2. Get Current Active Semester

- **Endpoint**: `GET /api/v1/semesters/active`
- **Auth Required**: Yes (Any authenticated user)
- **Response (`200 OK`)**:
  ```json
  {
    "semester_code": "S61",
    "academic_year": "2026-2027",
    "term": 1,
    "is_active": true,
    "withdraw_deadline": null
  }
  ```
- **Error Codes**: `404 Not Found` (when no active semester is configured).

---

#### 3. Create Semester

- **Endpoint**: `POST /api/v1/semesters/`
- **Auth Required**: Yes (Admin only)
- **Request Body** (`is_active` and `withdraw_deadline` optional):
  ```json
  {
    "semester_code": "S31",
    "academic_year": "2023-2024",
    "term": 1,
    "is_active": false,
    "withdraw_deadline": null
  }
  ```
- **Notes**: Setting `"is_active": true` atomically deactivates all other active semesters.
- **Response (`201 Created`)**: `SemesterResponse`

---

#### 4. Get Semester by Code

- **Endpoint**: `GET /api/v1/semesters/{semester_code}`
- **Auth Required**: Yes (Any authenticated user)
- **Response (`200 OK`)**: `SemesterResponse`

---

#### 5. Update Semester

- **Endpoint**: `PUT /api/v1/semesters/{semester_code}`
- **Auth Required**: Yes (Admin only)
- **Request Body** (optional fields): `academic_year`, `term`, `is_active`, `withdraw_deadline` (setting `"is_active": true` atomically deactivates other semesters)
- **Response (`200 OK`)**: `SemesterResponse`

---

#### 6. Delete Semester

- **Endpoint**: `DELETE /api/v1/semesters/{semester_code}`
- **Auth Required**: Yes (Admin only)
- **Response (`204 No Content`)**

---

### Academic Classes

#### 1. List Classes

- **Endpoint**: `GET /api/v1/classes/`
- **Auth Required**: Yes (Any authenticated user)
- **Query Parameters**:
  - `skip`, `limit`
  - `course_code` (*string*, optional)
  - `semester_code` (*string*, optional)
  - `lecturer_id` (*string*, optional)
  - `search` (*string*, optional)
- **Response (`200 OK`)**: Array of `AcademicClassResponse`.

---

#### 2. Create Class

- **Endpoint**: `POST /api/v1/classes/`
- **Auth Required**: Yes (Admin only)
- **Request Body**:
  ```json
  {
    "class_id": "S31_CS101_L01",
    "class_group": "L01",
    "course_code": "CS101",
    "semester_code": "S31",
    "lecturer_id": "GV00001"
  }
  ```
- **Response (`201 Created`)**: `AcademicClassResponse`

---

#### 3. Get Class Details (with Course, Semester, & Lecturer)

- **Endpoint**: `GET /api/v1/classes/{class_id}`
- **Auth Required**: Yes (Any authenticated user)
- **Response (`200 OK`)**:
  ```json
  {
    "class_id": "S31_CS101_L01",
    "class_group": "L01",
    "course_code": "CS101",
    "semester_code": "S31",
    "lecturer_id": "GV00001",
    "course": {
      "course_code": "CS101",
      "course_name": "Nhập môn Lập trình",
      "credits": 4
    },
    "semester": {
      "semester_code": "S31",
      "academic_year": "2023-2024",
      "term": 1
    },
    "lecturer": {
      "lecturer_id": "GV00001",
      "departments": "Khoa Khoa học & Kỹ thuật Máy tính",
      "user_id": "123e4567-e89b-12d3-a456-426614174000"
    }
  }
  ```

---

#### 4. Update Class

- **Endpoint**: `PUT /api/v1/classes/{class_id}`
- **Auth Required**: Yes (Admin only)
- **Request Body**: `class_group`, `course_code`, `semester_code`, `lecturer_id`
- **Response (`200 OK`)**: `AcademicClassResponse`

---

#### 5. Delete Class

- **Endpoint**: `DELETE /api/v1/classes/{class_id}`
- **Auth Required**: Yes (Admin only)
- **Response (`204 No Content`)**
- **Error Codes**: `400 Bad Request` (`GRADED_ENROLLMENTS_EXIST` — blocked if graded enrollment records already exist), `403 Forbidden`, `404 Not Found`.

---

### Enrollments & Grades

#### 1. List Enrollments

- **Endpoint**: `GET /api/v1/enrollments/`
- **Auth Required**: Yes (Admin only)
- **Query Parameters**:
  - `skip`, `limit`
  - `student_id` (*string*, optional)
  - `class_id` (*string*, optional)
  - `course_code` (*string*, optional)
  - `semester_code` (*string*, optional)
  - `status` (*string*, optional): e.g. `enrolled`, `completed`, `dropped`
- **Response (`200 OK`)**: Array of `EnrollmentResponse`.

---

#### 2. Register Student into Class

- **Endpoint**: `POST /api/v1/enrollments/`
- **Auth Required**: Yes (Admin only)
- **Request Body**:
  ```json
  {
    "student_id": "SV617037",
    "class_id": "S31_CS101_L01",
    "course_code": "CS101",
    "semester_code": "S31",
    "retaken": false,
    "status": "enrolled"
  }
  ```
- **Response (`201 Created`)**: `EnrollmentResponse`

---

#### 3. Get Student Transcript / Enrollments

- **Endpoint**: `GET /api/v1/enrollments/students/{student_id}`
- **Auth Required**: Yes (Admin, student self, or Lecturer teaching this student)
- **Query Parameters**: `semester_code` (optional), `skip`, `limit`
- **Response (`200 OK`)**: Array of all enrollment & grade records for this student.

---

#### 4. Get Class Grade Roster

- **Endpoint**: `GET /api/v1/enrollments/classes/{class_id}`
- **Auth Required**: Yes (Admin, or Lecturer assigned to this class)
- **Query Parameters**: `skip`, `limit`
- **Response (`200 OK`)**: Array of all student grade entries in this class.

---

#### 5. Get Enrollment Record by ID

- **Endpoint**: `GET /api/v1/enrollments/{enrollment_id}`
- **Auth Required**: Yes (Admin, owning student, or Lecturer assigned to the class)
- **Path Parameters**: `enrollment_id` (*UUID string*)
- **Response (`200 OK`)**: `EnrollmentResponse`
- **Error Codes**: `403 Forbidden`, `404 Not Found`

---

#### 6. Update Grades and Status

- **Endpoint**: `PUT /api/v1/enrollments/{enrollment_id}`
- **Auth Required**: Yes (Admin only)
- **Path Parameters**: `enrollment_id` (*UUID string*)
- **Request Body** (all fields optional):
  ```json
  {
    "quiz": 8.5,
    "lab": 9.0,
    "btl": 8.0,
    "giua_ky": 7.5,
    "cuoi_ky": 8.5,
    "final_score": 8.3,
    "letter_grade": "B+",
    "gpa_4": 3.5,
    "passed": true,
    "semester_gpa_4": 3.42,
    "final_gpa_4": 3.38,
    "status": "completed"
  }
  ```
- **Response (`200 OK`)**: `EnrollmentResponse`

---

#### 7. Delete Enrollment Record

- **Endpoint**: `DELETE /api/v1/enrollments/{enrollment_id}`
- **Auth Required**: Yes (Admin only)
- **Response (`204 No Content`)**

---

### Predictions & Explainable AI (XAI)

#### 1. Check AI Model Service Health

- **Endpoint**: `GET /api/v1/predictions/health`
- **Auth Required**: Yes (Admin only)
- **Response (`200 OK`)**:
  ```json
  {
    "status": "ok",
    "service": "dacn-model-service",
    "model_status": "loaded",
    "fail_threshold": 0.403846,
    "total_records_cached": 394788,
    "metrics": {
      "threshold": 0.796518,
      "calibrated_threshold": 0.403846,
      "calibration_method": "isotonic",
      "brier_score": 0.034508,
      "calibrated_f1": 0.8268,
      "roc_auc": 0.9835,
      "average_precision": 0.9207,
      "f1": 0.8268
    }
  }
  ```
- **Error Codes**: `403 Forbidden` (non-admin), `502 Bad Gateway` (`UPSTREAM_MODEL_ERROR`), `503 Service Unavailable` (`EXTERNAL_SERVICE_UNAVAILABLE` if `:8001/health` returns `503` or times out).

---

#### 2. Predict All Enrolled Courses for a Student (Term Dashboard)

- **Endpoint**: `GET /api/v1/predictions/students/{student_id}`
- **Alternative POST**: `POST /api/v1/predictions/student` with body `{"student_id": "SV100512", "semester_code": "S61"}`
- **Auth Required**: Yes (`student` can only access own MSSV; `lecturer` teaching this student or `admin`)
- **Query Parameters**:
  - `semester_code` (*string*, optional): Defaults to currently active semester (e.g. `S61`)
- **Response (`200 OK`)**: `StudentPredictionResponse`
  ```json
  {
    "student_id": "SV100512",
    "semester_code": "S61",
    "total_courses": 2,
    "at_risk_count": 0,
    "predicted_semester_gpa4": 2.5,
    "courses": [
      {
        "course_code": "CO2017",
        "course_name": "Hệ điều hành",
        "credits": 3,
        "class_id": "S61_CO2017_L01",
        "class_group": "L01",
        "lecturer_name": "Nguyễn Văn B",
        "semester_code": "S61",
        "record_status": null,
        "fail_probability": 0.0207,
        "predicted_course_fail": 0,
        "is_at_risk": false,
        "risk_level": "LOW",
        "predicted_score10": 6.15,
        "predicted_gpa4": 2.0,
        "predicted_letter_grade": "C",
        "current_marks": {
          "quiz": null,
          "lab": null,
          "btl": null,
          "giua_ky": 5.5
        },
        "top_shap_factors": [
          {
            "feature": "giua_ky",
            "shap_value": -1.7865,
            "impact": "DECREASE_RISK",
            "description": "Điểm giữa kỳ (5.5) góp phần giảm nguy cơ rớt môn",
            "category": "IN_TERM_MARKS",
            "label": "Điểm giữa kỳ",
            "evidence": "5.5/10",
            "contribution_pct": 100.0,
            "severity": "HIGH"
          },
          {
            "feature": "term_registered_credits",
            "shap_value": 0.8421,
            "impact": "INCREASE_RISK",
            "description": "Quá tải học kỳ (đang đăng ký 21 tín chỉ / 7 môn) làm tăng nguy cơ rớt môn",
            "category": "WORKLOAD",
            "label": "Quá tải học kỳ",
            "evidence": "21 tín chỉ / 7 môn",
            "contribution_pct": 100.0,
            "severity": "HIGH"
          }
        ]
      }
    ]
  }
  ```

---

#### 3. Predict Single Course Outcome

- **Endpoint**: `POST /api/v1/predictions/course`
- **Auth Required**: Yes (`student` own ID; `lecturer` teaching this student; or `admin`)
- **Request Body**:
  ```json
  {
    "student_id": "SV100512",
    "course_code": "CO2017",
    "semester_code": "S61"
  }
  ```
- **Response (`200 OK`)**: `CoursePredictionResponse`
  ```json
  {
    "course_code": "CO2017",
    "course_name": "Hệ điều hành",
    "credits": 3,
    "class_id": "S61_CO2017_L01",
    "class_group": "L01",
    "lecturer_name": "Nguyễn Văn B",
    "semester_code": "S61",
    "record_status": null,
    "fail_probability": 0.0207,
    "predicted_course_fail": 0,
    "is_at_risk": false,
    "risk_level": "LOW",
    "predicted_score10": 6.15,
    "predicted_gpa4": 2.0,
    "predicted_letter_grade": "C",
    "current_marks": {
      "quiz": null,
      "lab": null,
      "btl": null,
      "giua_ky": 5.5
    },
    "top_shap_factors": [
      {
        "feature": "giua_ky",
        "shap_value": -1.7865,
        "impact": "DECREASE_RISK",
        "description": "Điểm giữa kỳ (5.5) góp phần giảm nguy cơ rớt môn",
        "category": "IN_TERM_MARKS",
        "label": "Điểm giữa kỳ",
        "evidence": "5.5/10",
        "contribution_pct": 100.0,
        "severity": "HIGH"
      }
    ]
  }
  ```

---

#### 4. Predict Risk & Batch Analytics for an Entire Class (Lecturer / Admin)

- **Endpoint**: `GET /api/v1/predictions/classes/{class_id}`
- **Alternative POST**: `POST /api/v1/predictions/class` with body `{"class_id": "S61_CO1023_L02", "include_shap": true}`
- **Auth Required**: Yes (`ROLE_LECTURER` who teaches the class, or `ROLE_ADMIN`. `ROLE_STUDENT` receives `403 Forbidden`)
- **Query Parameters**:
  - `include_shap` (*boolean*, optional, default: `true`): Whether to include top SHAP explanatory risk factors per student
- **Description**: Vectorized high-speed batch prediction for an entire class (40–120 students in ~0.08s). Returns aggregated class risk analytics, predicted grade distribution, common class-level risk drivers, and student rankings sorted descending by `fail_probability` (highest risk first), enriched with course metadata, section, lecturer name, and student names from the database.
- **Response (`200 OK`)**: `ClassPredictionResponse`
  ```json
  {
    "class_id": "S61_CO1023_L02",
    "course_code": "CO1023",
    "course_name": "Hệ thống số",
    "credits": 3,
    "class_group": "L02",
    "lecturer_name": "Đặng Anh Phúc",
    "semester_code": "S61",
    "inference_time_ms": 78.78,
    "analytics": {
      "total_students": 40,
      "high_risk_count": 2,
      "medium_risk_count": 5,
      "low_risk_count": 33,
      "high_risk_rate": 0.05,
      "average_predicted_score10": 7.82,
      "average_predicted_gpa4": 3.21,
      "grade_distribution": {
        "A": 11,
        "B+": 6,
        "B": 15,
        "C+": 6,
        "C": 2,
        "D+": 0,
        "D": 0,
        "F": 0
      },
      "top_class_risk_factors": [
        {
          "feature": "lab",
          "mean_shap": 0.1716,
          "impact": "INCREASE_RISK",
          "description": "Điểm bài tập thực hành/thí nghiệm (lab) dưới mức trung bình là yếu tố rủi ro cao nhất đối với sinh viên lớp này."
        }
      ]
    },
    "students": [
      {
        "student_id": "SV642009",
        "student_name": "Nguyễn Văn C",
        "fail_probability": 0.952,
        "predicted_course_fail": 1,
        "is_at_risk": true,
        "risk_level": "HIGH",
        "predicted_score10": 3.5,
        "predicted_gpa4": 1.0,
        "predicted_letter_grade": "D",
        "current_marks": {
          "quiz": 3.0,
          "lab": 2.5,
          "btl": null,
          "giua_ky": 4.0,
          "cuoi_ky": null
        },
        "top_shap_factors": [
          {
            "feature": "lab",
            "shap_value": 0.42,
            "impact": "INCREASE_RISK",
            "description": "Điểm lab (2.5) thấp làm tăng nguy cơ rớt môn.",
            "category": "IN_TERM_MARKS",
            "label": "Điểm thực hành / Lab",
            "evidence": "2.5/10",
            "contribution_pct": 100.0,
            "severity": "MEDIUM"
          }
        ]
      }
    ]
  }
  ```
- **Error Codes**:
  - `401 Unauthorized`: Token invalid or expired.
  - `403 Forbidden`: Authenticated user is a student, or a lecturer attempting to view a class they do not teach (`{"detail": "Access forbidden: lecturers can only access predictions for classes they teach"}`).
  - `404 Not Found`: Class ID not found in database or model cache (`{"detail": "Class 'S61_CO1023_L99' not found in database"}`).
  - `502 Bad Gateway`: Model Service returned an unexpected HTTP status (`UPSTREAM_MODEL_ERROR`).
  - `503 Service Unavailable`: AI Model Service is unreachable or timed out (`EXTERNAL_SERVICE_UNAVAILABLE`).

---

#### 5. Course Counterfactual Recourse & 19-Scenario Advice

- **Endpoint**: `POST /api/v1/predictions/course/counterfactual`
- **Auth Required**: Yes (`ROLE_STUDENT` own MSSV; `ROLE_LECTURER` teaching this student; or `ROLE_ADMIN`)
- **Request Body**: `PredictCourseCounterfactualRequest`
  ```json
  {
    "student_id": "SV642009",
    "course_code": "CO1023",
    "semester_code": "S61",
    "target_goal": "GRADE_B",
    "locked_components": null,
    "allow_improve_recorded_process": true,
    "what_if_marks": null
  }
  ```
- **Response (`200 OK`)**: `CourseCounterfactualResponse`
  - Returns `baseline`, minimal-effort feasible `plans`, exact `final_exam_targets`, Dual-XAI `recommendations` (up to 4 recommendations across 19 pedagogical scenarios including `SEMESTER_OVERLOAD_RISK`, `KNOWLEDGE_BLOCK_WEAKNESS`, `PERFORMANCE_SLUMP_RECOVERY`, `BACKLOG_DEBT_PRESSURE`; `can_withdraw_hint` is automatically forced to `false` if the semester is inactive, has no active withdraw deadline, or the deadline has passed), and up to 6 `top_shap_factors` (with `category`, `label`, `evidence`, `contribution_pct`, `severity`), enriched with DB `course_name`, `credits`, `class_id`, `class_group`, `lecturer_name`.
- **Error Codes**: `400 Bad Request` (student has already graduated via `CO4337`), `403 Forbidden`, `404 Not Found`, `502 Bad Gateway`, `503 Service Unavailable`.

---

#### 6. On-Demand Grounded Natural-Language AI Advice (`advise-ai`)

- **Endpoint**: `POST /api/v1/predictions/course/advise-ai`
- **Auth Required**: Yes (`ROLE_STUDENT` own MSSV; `ROLE_LECTURER` teaching this student; or `ROLE_ADMIN`)
- **Request Body**: `CourseAdviseAIRequest` (extends counterfactual payload with optional `"force_refresh": false`)
- **Description**: Computes ground-truth counterfactual recourse from `:8001`, checks the `ai_advice_cache` table by SHA-256 input state hash (including `GEMINI_MODEL`, `GEMINI_THINKING_LEVEL`, and `SYSTEM_INSTRUCTION` digest so config/prompt changes invalidate old cache automatically), and strips all PII before calling Gemini Interactions API (`gemini-3.5-flash-lite` with `thinking_level="minimal"` by default). Supports round-robin multi-key failover (`GEMINI_API_KEY` comma-separated, retrying only `401`/`403`/`429`/`5xx` or network/timeout/parse errors, aborting rotation immediately on `400`, capped at 3 attempts and `max(GEMINI_TIMEOUT_SECONDS * 2.0, 10.0)` seconds). If cache persistence fails, still returns the live Gemini text (`source: "gemini"`, `cached_at: null`); if Gemini is unavailable, returns deterministic Vietnamese Markdown fallback (`HTTP 200` with `source: "fallback"`) using friendly Vietnamese score-component labels (`Quiz`, `Thực hành / Lab`, `Bài tập lớn`, `Giữa kỳ`, `Cuối kỳ`, `Cuối kỳ tối thiểu`).
- **Rate Limit**: When `force_refresh: true`, limited to **3 requests per 300 seconds per user** (`429 Too Many Requests` when exceeded).
- **Response (`200 OK`)**: `CourseAdviseAIResponse`
  ```json
  {
    "course_code": "CO1023",
    "course_name": "Hệ thống số",
    "semester_code": "S61",
    "target_goal": "GRADE_B",
    "scenario_code": "EARLY_WEAK_START_RECOVERABLE",
    "advice_markdown": "- Tập trung cải thiện điểm **Thực hành / Lab** lên **7.2**...\n- Mục tiêu **Cuối kỳ tối thiểu** **6.9**...",
    "source": "gemini",
    "model_name": "gemini-3.5-flash-lite",
    "cached_at": "2026-11-25T09:50:00Z"
  }
  ```
- **Error Codes**: `400 Bad Request` (student has already graduated via `CO4337`), `403 Forbidden`, `404 Not Found`, `429 Too Many Requests` (rate limit on `force_refresh: true`), `502 Bad Gateway`, `503 Service Unavailable`.

---

#### 7. Get Graduation What-If Context

- **Endpoint**: `GET /api/v1/predictions/students/{student_id}/what-if/context`
- **Auth Required**: Yes (`ROLE_STUDENT` own MSSV; `ROLE_LECTURER` teaching this student; or `ROLE_ADMIN`)
- **Path Parameters**: `student_id` (*string*, e.g. `SV252401`)
- **Description**: Aggregates live transcript CPA (deduplicated per course and excluding `dropped`/`withdrawn`, ungraded `passed=None`, and exempted `final_score=12.0` from GPA/CPA while counting exempted credits in `total_passed_credits`), past retake credits, curriculum credit blocks, sorted improvable/completed courses, uncompleted course count, and optional baseline ML simulation (`course_improvements=[]`) if eligible.
- **Response (`200 OK`)**: `StudentWhatIfContextResponse`
  - Returns `is_eligible: false` with a Vietnamese `ineligible_reason` and `baseline_simulation: null` cleanly (without throwing `400`) if the student has already graduated (`CO4337` passed) or has `accumulated_graded_credits == 0`.
- **Error Codes**: `403 Forbidden`, `404 Not Found` (`Student '<student_id>' not found`), `502 Bad Gateway`, `503 Service Unavailable`.

---

#### 8. Simulate Graduation Trajectory What-If

- **Endpoint**: `POST /api/v1/predictions/student/what-if`
- **Auth Required**: Yes (`ROLE_STUDENT` own MSSV; `ROLE_LECTURER` teaching this student; or `ROLE_ADMIN`)
- **Request Body**: `StudentWhatIfSimulateRequest`
  ```json
  {
    "student_id": "SV252401",
    "target_degree_gpa": 3.2,
    "remaining_semesters": 4,
    "course_improvements": [
      { "course_code": "CO1007", "new_gpa4": 3.5 }
    ],
    "expected_remaining_gpa": null
  }
  ```
- **Notes**: Backend loads live `current_cpa`, `accumulated_graded_credits`, `block_completed_credits`, `past_retake_credits`, and `uncompleted_courses` directly from DB (never trusts client CPA/credits), validates each `course_code` (not duplicated, not exempted `12.0`, already passed with grade, and `new_gpa4 > old_gpa4`), calls `:8001/predict/student/what-if`, and enriches `spillover_details` with `course_name`, `block_name_vi`, and `source_course_names`.
- **Response (`200 OK`)**: `StudentWhatIfSimulateResponse`
- **Error Codes**: `400 Bad Request` (ineligible student, uncompleted/exempted/duplicate course, or `new_gpa4 <= old_gpa4`), `403 Forbidden`, `404 Not Found`, `422 Unprocessable Content`, `502 Bad Gateway`, `503 Service Unavailable`.

---

#### 9. Recommend Optimal Graduation Retake Plan (Goal-Seeking)

- **Endpoint**: `POST /api/v1/predictions/student/what-if/recommend`
- **Auth Required**: Yes (`ROLE_STUDENT` own MSSV; `ROLE_LECTURER` teaching this student; or `ROLE_ADMIN`)
- **Request Body**: `StudentWhatIfRecommendRequest`
  ```json
  {
    "student_id": "SV252401",
    "target_degree_gpa": 3.2,
    "remaining_semesters": 4,
    "desired_max_remaining_gpa": null,
    "assumed_retake_target_gpa4": 3.5,
    "include_all_completed": false
  }
  ```
- **Response (`200 OK`)**: `StudentWhatIfRecommendResponse` (contains `desired_max_remaining_gpa`, DB-enriched `selected_courses`, and full enriched `simulation` with `spillover_details` + `ml_assessment`).
- **Error Codes**: `400 Bad Request` (ineligible student), `403 Forbidden`, `404 Not Found`, `422 Unprocessable Content`, `502 Bad Gateway`, `503 Service Unavailable`.

---

### Academic Advising & Two-Way Messaging

#### 1. Get Unread Notification Count
- **Endpoint**: `GET /api/v1/advising/unread-count`
- **Auth Required**: Yes (Student or Lecturer; `Admin` returns `0` without altering student/lecturer unread counts)
- **Response (`200 OK`)**:
  ```json
  {
    "unread_count": 2
  }
  ```

---

#### 2. List Cross-Session Advising Notifications
- **Endpoint**: `GET /api/v1/advising/notifications`
- **Auth Required**: Yes (Any authenticated user; returns empty counts for `Admin`)
- **Query Parameters**:
  - `direction` (*string*, optional, default: `"all"`): Filter notifications by `"all"`, `"received"`, or `"sent"`
  - `limit` (*integer*, optional, default: `20`, max: `100`)
  - `offset` (*integer*, optional, default: `0`)
- **Response (`200 OK`)**: `AdvisingNotificationListResponse`
  ```json
  {
    "items": [
      {
        "id": "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11",
        "session_id": "3a9cbc45-0811-4655-9486-0873774e3a7b",
        "course_code": "CO1005",
        "course_name": "Nhập môn Điện toán",
        "semester_code": "S61",
        "student_id": "SV028899",
        "student_name": "Trần Quang Hiếu",
        "lecturer_id": "GV00001",
        "lecturer_name": "Ngô Quốc An",
        "sender_id": "GV00001",
        "sender_role": "lecturer",
        "sender_name": "Ngô Quốc An",
        "message_type": "NOTICE",
        "content": "Em cần chú ý ôn tập kỹ phần bài tập lớn và lý thuyết giữa kỳ nhé.",
        "is_read": false,
        "read_at": null,
        "created_at": "2026-11-19T14:30:00Z",
        "direction": "received"
      }
    ],
    "total": 12,
    "unread_count": 2,
    "received_count": 8,
    "sent_count": 4,
    "has_more": false
  }
  ```

---

#### 3. List Advising Sessions
- **Endpoint**: `GET /api/v1/advising/sessions`
- **Auth Required**: Yes (Returns sessions involving the authenticated user; Admin sees all)
- **Response (`200 OK`)**: Array of `AdvisingSessionResponse`
  ```json
  [
    {
      "id": "3a9cbc45-0811-4655-9486-0873774e3a7b",
      "student_id": "SV028899",
      "student_name": "Trần Quang Hiếu",
      "lecturer_id": "GV00001",
      "lecturer_name": "Ngô Quốc An",
      "course_code": "CO1005",
      "course_name": "Nhập môn Điện toán",
      "semester_code": "S61",
      "topic": "Cố vấn can thiệp rủi ro giữa kỳ",
      "risk_level": "CRITICAL",
      "status": "ACTIVE",
      "unread_count": 1,
      "last_message": {
        "id": "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11",
        "session_id": "3a9cbc45-0811-4655-9486-0873774e3a7b",
        "sender_id": "GV00001",
        "sender_role": "lecturer",
        "sender_name": "Ngô Quốc An",
        "message_type": "NOTICE",
        "content": "Em cần chú ý ôn tập kỹ phần bài tập lớn và lý thuyết giữa kỳ nhé.",
        "attachments": null,
        "is_read": false,
        "read_at": null,
        "created_at": "2026-11-19T14:30:00Z"
      },
      "last_message_at": "2026-11-19T14:30:00Z",
      "created_at": "2026-11-19T14:00:00Z",
      "updated_at": "2026-11-19T14:30:00Z"
    }
  ]
  ```

---

#### 4. Create or Retrieve Advising Session (`get_or_create`)
- **Endpoint**: `POST /api/v1/advising/sessions`
- **Auth Required**: Yes (Student, Lecturer, or Admin)
- **Notes**:
  - When called by a `student`, `student_id` is always resolved from the authenticated token.
  - The lecturer and student must share an active/recorded enrollment relationship for the class/course (`403 Forbidden` otherwise).
- **Request Body**:
  ```json
  {
    "student_id": "SV028899",
    "course_code": "CO1005",
    "semester_code": "S61",
    "topic": "Cố vấn can thiệp rủi ro giữa kỳ",
    "risk_level": "CRITICAL",
    "lecturer_id": "GV00001"
  }
  ```
- **Response (`201 Created`)**: `AdvisingSessionResponse`

---

#### 5. Get Advising Session Details
- **Endpoint**: `GET /api/v1/advising/sessions/{session_id}`
- **Auth Required**: Yes (Session participant or Admin)
- **Path Parameters**: `session_id` (*UUID string*)
- **Response (`200 OK`)**: `AdvisingSessionResponse`

---

#### 6. List Messages in Session
- **Endpoint**: `GET /api/v1/advising/sessions/{session_id}/messages`
- **Auth Required**: Yes (Session participant or Admin)
- **Query Parameters**:
  - `mark_read` (*boolean*, optional, default: `false`): When `true`, marks incoming unread messages in this session as read (skipped for `Admin`).
  - `limit` (*integer*, optional, default: `50`, max: `100`)
  - `offset` (*integer*, optional, default: `0`)
- **Response (`200 OK`)**: Array of `AdvisingMessageResponse`

---

#### 7. Mark Session Messages as Read
- **Endpoint**: `POST /api/v1/advising/sessions/{session_id}/read`
- **Auth Required**: Yes (Session participant; `Admin` returns `marked_count: 0` without mutating student/lecturer read state)
- **Response (`200 OK`)**: `MarkReadResponse`
  ```json
  {
    "marked_count": 2,
    "unread_count": 0
  }
  ```

---

#### 8. Mark All Advising Messages as Read
- **Endpoint**: `POST /api/v1/advising/read-all`
- **Auth Required**: Yes (Student or Lecturer; `Admin` returns `marked_count: 0` without mutating student/lecturer read state)
- **Response (`200 OK`)**: `MarkReadResponse`

---

#### 9. Send Message / Notice inside Session
- **Endpoint**: `POST /api/v1/advising/sessions/{session_id}/messages`
- **Auth Required**: Yes (Session participant or Admin)
- **Request Body**:
  ```json
  {
    "content": "Dạ Thầy cho em xin tài liệu tham khảo thêm với ạ!",
    "message_type": "REPLY",
    "attachments": null
  }
  ```
- **Response (`201 Created`)**: `AdvisingMessageResponse`

---

#### 10. List Appointments in Session
- **Endpoint**: `GET /api/v1/advising/sessions/{session_id}/appointments`
- **Auth Required**: Yes (Session participant or Admin)
- **Response (`200 OK`)**: Array of `AdvisingAppointmentResponse`

---

#### 11. Create Appointment
- **Endpoint**: `POST /api/v1/advising/sessions/{session_id}/appointments`
- **Auth Required**: Yes (Session participant or Admin)
- **Request Body**:
  ```json
  {
    "subject": "Gặp trực tiếp tư vấn phương án ôn thi",
    "time_slot": "Thứ Năm: 14:00 - 15:00",
    "meeting_type": "OFFICE",
    "location": "P.503 Nhà H6",
    "notes": "Mang theo đề cương chi tiết"
  }
  ```
- **Response (`201 Created`)**: `AdvisingAppointmentResponse` (records `created_by_id` and `created_by_role`)

---

#### 12. Update Appointment Status
- **Endpoint**: `PATCH /api/v1/advising/appointments/{appointment_id}/status`
- **Auth Required**: Yes (Session participant or Admin)
- **Request Body**:
  ```json
  {
    "status": "CONFIRMED"
  }
  ```
- **Response (`200 OK`)**: `AdvisingAppointmentResponse`
- **State Machine & Error Codes**:
  - `400 Bad Request`: Cannot revert an appointment back to `PENDING` (`BUSINESS_RULE_VIOLATION`).
  - `403 Forbidden`: Appointment creator cannot self-confirm their own appointment (`CONFIRMED`); students can only transition to `CONFIRMED` or `CANCELLED`.
  - `409 Conflict`: Invalid transition (`INVALID_APPOINTMENT_STATE` — already confirmed, already `CANCELLED` or `COMPLETED`, or trying to mark `COMPLETED` before `CONFIRMED`).

---

#### 13. List Action Tasks in Session
- **Endpoint**: `GET /api/v1/advising/sessions/{session_id}/tasks`
- **Auth Required**: Yes (Session participant or Admin)
- **Response (`200 OK`)**: Array of `AdvisingActionTaskResponse`

---

#### 14. Assign Action Task
- **Endpoint**: `POST /api/v1/advising/sessions/{session_id}/tasks`
- **Auth Required**: Yes (Lecturer or Admin in session; students receive `403 Forbidden`)
- **Request Body**:
  ```json
  {
    "title": "Hoàn thành bài tập tuần 10",
    "description": "Nộp bài lên hệ thống BKeL",
    "deadline": "30/11/2026",
    "priority": "HIGH"
  }
  ```
- **Response (`201 Created`)**: `AdvisingActionTaskResponse`

---

#### 15. Toggle Action Task Completion
- **Endpoint**: `PATCH /api/v1/advising/tasks/{task_id}/toggle`
- **Auth Required**: Yes (Session participant or Admin)
- **Request Body**:
  ```json
  {
    "completed": true
  }
  ```
- **Response (`200 OK`)**: `AdvisingActionTaskResponse`

---

### Admin ML Operations (`/api/v1/admin/ml`)

> **Role Required**: All endpoints in this section require an authenticated **`ROLE_ADMIN`** JWT (`401 Unauthorized` if unauthenticated, `403 Forbidden` for Student/Lecturer).

These endpoints act as the Backend control plane for the Modal-hosted Model Service (`dacn-risk-prediction/model@1cb92cdb`). Only **one** sync or retrain job may run at a time (enforced by PostgreSQL partial unique index `uq_ml_jobs_single_active`), and completed jobs are protected by configurable cooldowns (`ML_SYNC_COOLDOWN_SECONDS=60`, `ML_RETRAIN_COOLDOWN_SECONDS=300`; stale timeout `ML_JOB_STALE_TIMEOUT_SECONDS=1200`).

#### 1. Get Model Service Status & Active Job
- **Endpoint**: `GET /api/v1/admin/ml/status`
- **Auth Required**: Yes (`ROLE_ADMIN`)
- **Behavior**: Lazy-syncs any active job in `ml_jobs`, queries Model Service `/health` (returns `200 OK` with `service_online: false` and `health: null` if unreachable), and computes remaining cooldown seconds.
- **Response (`200 OK`)**: `AdminMlStatusResponse`
  ```json
  {
    "service_online": true,
    "health": {
      "status": "ok",
      "service": "dacn-model-service",
      "model_status": "loaded",
      "fail_threshold": 0.403846,
      "total_records_cached": 394788,
      "metrics": { "roc_auc": 0.9835, "average_precision": 0.9207, "f1": 0.8268, "brier_score": 0.034508 },
      "student_snapshots_cached": 75596,
      "artifact_source": "volume",
      "data_version": "2026-12-26T16:40:12Z",
      "data_updated_at": "2026-12-26T16:40:12Z",
      "model_version": "2026-12-26T16:43:05Z",
      "model_updated_at": "2026-12-26T16:43:05Z",
      "student_tier_metrics": {
        "dropout_roc_auc": 0.9653,
        "interval_80_coverage": 0.7943,
        "median_mae": 0.3879,
        "overload_pct_inverse_increase": 0.0
      },
      "active_job": null
    },
    "active_job": null,
    "cooldowns": {
      "sync_retry_after_s": 0,
      "retrain_retry_after_s": 0
    }
  }
  ```

#### 2. Trigger Neon Data Sync
- **Endpoint**: `POST /api/v1/admin/ml/sync`
- **Auth Required**: Yes (`ROLE_ADMIN`)
- **Request Body**: None
- **Response (`202 Accepted`)**: `MlJobResponse` (`job_type: "SYNC_DATA"`, `status: "PENDING"`)
- **Error Codes**:
  - `409 Conflict` (`ML_JOB_CONFLICT`): another `SYNC_DATA` or `RETRAIN_MODELS` job is active.
  - `429 Too Many Requests` (`ML_COOLDOWN_ACTIVE`): within `ML_SYNC_COOLDOWN_SECONDS`; includes `Retry-After` header and `error.details.retry_after_seconds`.
  - `502 Bad Gateway` (`UPSTREAM_MODEL_AUTH_ERROR`): `MODEL_SERVICE_ADMIN_KEY` does not match Model Service `INTERNAL_ADMIN_API_KEY` (job row compensated to `FAILED` immediately if already inserted).
  - `502 Bad Gateway` (`UPSTREAM_MODEL_ERROR`): Model Service returned an unexpected HTTP error while spawning the job (job row compensated to `FAILED` immediately if already inserted).
  - `503 Service Unavailable` (`EXTERNAL_SERVICE_UNAVAILABLE`): `MODEL_SERVICE_ADMIN_KEY` unset or Model Service unreachable (job row compensated to `FAILED` immediately if already inserted).

#### 3. Trigger Production Model Retraining
- **Endpoint**: `POST /api/v1/admin/ml/retrain`
- **Auth Required**: Yes (`ROLE_ADMIN`)
- **Request Body** *(optional; defaults to `{"sync_before_retrain": true}` when omitted or `{}`)*:
  ```json
  {
    "sync_before_retrain": true
  }
  ```
- **Response (`202 Accepted`)**: `MlJobResponse` (`job_type: "RETRAIN_MODELS"`, `status: "PENDING"`)
- **Error Codes**: Same as `POST /api/v1/admin/ml/sync` (uses `ML_RETRAIN_COOLDOWN_SECONDS`; CORS exposes `Retry-After` header).

#### 4. List Recent Admin ML Jobs
- **Endpoint**: `GET /api/v1/admin/ml/jobs`
- **Auth Required**: Yes (`ROLE_ADMIN`)
- **Query Params**: `limit` (default `10`, `1..50`), `offset` (default `0`, `>= 0`)
- **Response (`200 OK`)**: `MlJobListResponse` (`{ "items": MlJobResponse[], "total": number }`), ordered newest-first, including `triggered_by_name`.

#### 5. Get & Lazy-Sync Single Admin ML Job
- **Endpoint**: `GET /api/v1/admin/ml/jobs/{job_id}`
- **Auth Required**: Yes (`ROLE_ADMIN`)
- **Behavior**: Polls Model Service while job is `PENDING`/`RUNNING` (recommended Frontend poll interval: **5s**). On first transition to `SUCCEEDED`, triggers best-effort `POST /internal/admin/reload` (`scope: "data"` for `SYNC_DATA`, `"all"` for `RETRAIN_MODELS`). Transient poll errors leave active jobs untouched until `ML_JOB_STALE_TIMEOUT_SECONDS`; missing remote job (`404`) marks the job `FAILED` and releases the lock.
- **Step Codes & Progress**: `PENDING` (`0%`), `SYNCING_DATA` (`25%` / `15%`), `TRAINING_TIER1` (`45%`), `TRAINING_TIER2` (`75%`), `VALIDATING` (`88%`), `PUBLISHING` (`80%` / `95%`), `SUCCEEDED` (`100%`), `FAILED`.
- **Error Codes**: `404 Not Found` (`ENTITY_NOT_FOUND`), `422 Unprocessable Content` (non-UUID `job_id`).

---

### System Health

#### Health Check

- **Endpoint**: `GET /health`
- **Auth Required**: No
- **Response (`200 OK`)**:
  ```json
  {
    "status": "ok"
  }
  ```

---

## 5. TypeScript Interfaces & DTOs

Save the following definitions into `src/types/api.ts` in your frontend project:

```typescript
// ==========================================
// Standardized Error Response Types
// ==========================================
export interface ApiValidationFieldError {
  field: string;
  message: string;
  type: string;
}

export interface ApiErrorEnvelope {
  code: string;
  message: string;
  status: number;
  path: string;
  timestamp: string;
  details: ApiValidationFieldError[] | Record<string, any> | null;
}

export interface ApiErrorResponse {
  detail: string | Array<Record<string, any>>;
  error: ApiErrorEnvelope;
}

// ==========================================
// Authentication Types
// ==========================================
export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
}

export interface LogoutResponse {
  message: string;
  revoked_sessions?: number | null;
}

export interface LoginPayload {
  email: string;
  password: string;
}

// ==========================================
// User Types
// ==========================================
export type UserRole = 'admin' | 'lecturer' | 'student';

export interface User {
  id: string; // UUID
  user_code: string;
  name: string;
  email: string;
  role: UserRole;
  title: string | null;
}

export interface UserCreatePayload {
  user_code: string;
  name: string;
  email: string;
  role: UserRole;
  title?: string | null;
  password: string;
}

export interface UserUpdatePayload {
  name?: string;
  email?: string;
  role?: UserRole;
  title?: string | null;
  password?: string;
}

// ==========================================
// Admin Types
// ==========================================
export interface Admin {
  admin_id: string;
  department: string;
  user_id: string | null;
}

export interface AdminDetail extends Admin {
  user: User | null;
}

export interface AdminCreatePayload {
  admin_id: string;
  department?: string;
  user_id?: string | null;
}

export interface AdminUpdatePayload {
  department?: string;
  user_id?: string | null;
}

export interface AdminSystemStats {
  users_count: number;
  students_count: number;
  lecturers_count: number;
  admins_count: number;
  courses_count: number;
  active_classes_count: number;
  semesters_count: number;
  curriculums_count: number;
  active_semester_code: string | null;
}

// ==========================================
// Student Types
// ==========================================
export interface Student {
  student_id: string;
  cohort: string;
  major: string;
  program: string | null;
  specialization: string | null;
  english_pass: boolean | null;
  ctxh_days: number | null;
  user_id: string | null;
}

export interface StudentDetail extends Student {
  user: User | null;
}

export interface StudentCreatePayload {
  student_id: string;
  cohort: string;
  major: string;
  program?: string | null;
  specialization?: string | null;
  english_pass?: boolean | null;
  ctxh_days?: number | null;
  user_id?: string | null;
}

export interface StudentUpdatePayload {
  cohort?: string;
  major?: string;
  program?: string | null;
  specialization?: string | null;
  english_pass?: boolean | null;
  ctxh_days?: number | null;
  user_id?: string | null;
}

export interface SemesterGpaItem {
  semester_code: string;
  gpa: number;
  semester_gpa: number;
  attempted_credits: number;
  passed_credits: number;
  courses_count: number;
}

export interface StudentAcademicSummary {
  student_id: string;
  cumulative_gpa: number;
  total_passed_credits: number;
  total_attempted_credits: number;
  passed_courses_count: number;
  failed_courses_count: number;
  is_graduated: boolean;
  semester_gpas: SemesterGpaItem[];
}

export interface StudentCurrentCourseItem {
  course_code: string;
  course_name: string;
  credits: number;
  class_id: string | null;
  class_group: string | null;
  lecturer_id: string | null;
  lecturer_name: string | null;
  retaken: boolean;
  status: string | null;
}

// ==========================================
// Lecturer Types
// ==========================================
export interface Lecturer {
  lecturer_id: string;
  departments: string;
  user_id: string | null;
}

export interface LecturerDetail extends Lecturer {
  user: User | null;
}

export interface LecturerCreatePayload {
  lecturer_id: string;
  departments: string;
  user_id?: string | null;
}

export interface LecturerUpdatePayload {
  departments?: string | null;
  user_id?: string | null;
}

export interface LecturerCurrentClassItem {
  class_id: string;
  class_group: string;
  course_code: string;
  course_name: string;
  credits: number;
  semester_code: string;
  academic_year: string | null;
  term: number | null;
  total_students: number;
}

// ==========================================
// Course, Assessment & Prerequisite Types
// ==========================================
export interface CourseAssessment {
  course_code: string;
  course_category: string | null;
  quiz: number;
  lab: number;
  btl: number;
  giua_ky: number;
  cuoi_ky: number;
}

export interface CourseAssessmentPayload {
  course_code: string;
  course_category?: string | null;
  quiz?: number;
  lab?: number;
  btl?: number;
  giua_ky?: number;
  cuoi_ky?: number;
}

export interface Course {
  course_code: string;
  course_name: string;
  credits: number;
}

export interface CoursePrerequisite {
  course_prerequisite_id: number;
  course_code: string;
  related_course_code: string;
  relation_type: string; // 'PREREQ', 'COREQ'
}

export interface CourseDetail extends Course {
  prerequisites: CoursePrerequisite[];
  assessment: CourseAssessment | null;
}

export interface CourseCreatePayload {
  course_code: string;
  course_name: string;
  credits: number;
}

export interface CourseUpdatePayload {
  course_name?: string | null;
  credits?: number | null;
}

export interface CoursePrerequisiteCreatePayload {
  course_code: string;
  related_course_code: string;
  relation_type: string;
}

// ==========================================
// Curriculum & Knowledge Block Types
// ==========================================
export interface Curriculum {
  curriculum_id: string;
  curriculum_name: string;
  major_code: string;
  major_name: string;
  cohort: string;
  academic_year_start: number | null;
  total_credits: number | null;
  base_curriculum_id: string | null;
  faculty: string | null;
}

export interface KnowledgeBlock {
  block_id: string;
  block_code: string | null;
  block_name_vi: string;
  block_name_en: string | null;
  category: string | null;
  required_credits: number | null;
  description: string | null;
}

export interface ProgramStructure {
  structure_id: number;
  curriculum_id: string | null;
  course_code: string | null;
  block_id: string | null;
  course_type: string | null; // 'BB', 'TC'
  elective_group: string | null;
  specialization: string | null;
  credits: number | null;
  recommended_semester: string | null;
  prerequisites: string | null;
}

export interface CurriculumStructureItem extends ProgramStructure {
  knowledge_block?: KnowledgeBlock | null;
}

export interface ProgramStructureDetail extends ProgramStructure {
  curriculum?: Curriculum | null;
  knowledge_block?: KnowledgeBlock | null;
}

export interface CurriculumDetail extends Curriculum {
  structures: CurriculumStructureItem[];
}

export interface CurriculumCreatePayload {
  curriculum_id: string;
  curriculum_name: string;
  major_code: string;
  major_name: string;
  cohort: string;
  academic_year_start?: number | null;
  total_credits?: number | null;
  base_curriculum_id?: string | null;
  faculty?: string | null;
}

export interface KnowledgeBlockCreatePayload {
  block_id: string;
  block_code?: string | null;
  block_name_vi: string;
  block_name_en?: string | null;
  category?: string | null;
  required_credits?: number | null;
  description?: string | null;
}

// ==========================================
// Semester Types
// ==========================================
export interface Semester {
  semester_code: string;
  academic_year: string;
  term: number;
  is_active: boolean;
  withdraw_deadline?: string | null;
}

export interface SemesterCreatePayload {
  semester_code: string;
  academic_year: string;
  term: number;
  is_active?: boolean;
  withdraw_deadline?: string | null;
}

export interface SemesterUpdatePayload {
  academic_year?: string;
  term?: number;
  is_active?: boolean;
  withdraw_deadline?: string | null;
}

// ==========================================
// Academic Class Types
// ==========================================
export interface AcademicClass {
  class_id: string;
  class_group: string;
  course_code: string | null;
  semester_code: string | null;
  lecturer_id: string | null;
}

export interface AcademicClassDetail extends AcademicClass {
  course: Course | null;
  semester: Semester | null;
  lecturer: Lecturer | null;
}

export interface AcademicClassCreatePayload {
  class_id: string;
  class_group: string;
  course_code?: string | null;
  semester_code?: string | null;
  lecturer_id?: string | null;
}

export interface AcademicClassUpdatePayload {
  class_group?: string | null;
  course_code?: string | null;
  semester_code?: string | null;
  lecturer_id?: string | null;
}

// ==========================================
// Enrollment & Grade Types
// ==========================================
export interface Enrollment {
  id: string; // UUID
  student_id: string;
  class_id: string;
  course_code: string;
  semester_code: string;
  retaken: boolean;
  quiz: number | null;
  lab: number | null;
  btl: number | null;
  giua_ky: number | null;
  cuoi_ky: number | null;
  final_score: number | null; // Standard 0.0-10.0, or 12.0 for English exemption (Exempted)
  letter_grade: string | null;
  gpa_4: number | null;
  passed: boolean | null;
  semester_gpa_4: number | null;
  final_gpa_4: number | null;
  status: string | null;
}

export interface EnrollmentCreatePayload {
  student_id: string;
  class_id: string;
  course_code: string;
  semester_code: string;
  retaken?: boolean | null;
  quiz?: number | null;
  lab?: number | null;
  btl?: number | null;
  giua_ky?: number | null;
  cuoi_ky?: number | null;
  final_score?: number | null;
  letter_grade?: string | null;
  gpa_4?: number | null;
  passed?: boolean | null;
  semester_gpa_4?: number | null;
  final_gpa_4?: number | null;
  status?: string | null;
}

export interface EnrollmentUpdatePayload {
  retaken?: boolean;
  quiz?: number | null;
  lab?: number | null;
  btl?: number | null;
  giua_ky?: number | null;
  cuoi_ky?: number | null;
  final_score?: number | null;
  letter_grade?: string | null;
  gpa_4?: number | null;
  passed?: boolean | null;
  semester_gpa_4?: number | null;
  final_gpa_4?: number | null;
  status?: string | null;
}

// ==========================================
// Prediction & Explainable AI (XAI) Types
// ==========================================
export type RiskLevel = 'LOW' | 'MEDIUM' | 'HIGH';
export type FeatureImpact = 'INCREASE_RISK' | 'DECREASE_RISK';
export type ShapCategory =
  | 'IN_TERM_MARKS'
  | 'PREREQUISITE'
  | 'KNOWLEDGE_BLOCK'
  | 'WORKLOAD'
  | 'PERFORMANCE_TREND'
  | 'BACKLOG_DEBT'
  | 'HISTORY'
  | 'COURSE_STRUCTURE';
export type ShapSeverity = 'HIGH' | 'MEDIUM' | 'LOW';

export interface ShapFactor {
  feature: string;
  shap_value: number;
  impact: FeatureImpact;
  description: string;
  category: ShapCategory;
  label: string;
  evidence: string;
  contribution_pct: number;
  severity: ShapSeverity;
}

export interface CoursePrediction {
  course_code: string;
  course_name: string | null;
  credits: number | null;
  class_id: string | null;
  class_group: string | null;
  lecturer_name: string | null;
  semester_code: string;
  record_status: string | null;
  fail_probability: number;
  predicted_course_fail: number; // 0 (Pass) or 1 (Fail)
  is_at_risk: boolean;
  risk_level: RiskLevel;
  predicted_score10: number;
  predicted_gpa4: number;
  predicted_letter_grade: string | null;
  current_marks: {
    quiz: number | null;
    lab: number | null;
    btl: number | null;
    giua_ky: number | null;
  };
  top_shap_factors: ShapFactor[];
}

export interface StudentPrediction {
  student_id: string;
  semester_code: string;
  total_courses: number;
  at_risk_count: number;
  predicted_semester_gpa4: number;
  courses: CoursePrediction[];
}

export interface PredictCoursePayload {
  student_id: string;
  course_code: string;
  semester_code?: string | null;
}

export interface PredictStudentPayload {
  student_id: string;
  semester_code?: string | null;
}

export interface ModelHealth {
  status: string;
  service: string;
  model_status: 'loaded' | 'not_loaded';
  fail_threshold: number;
  total_records_cached: number;
  metrics: Record<string, any>;
}

export interface ClassRiskFactor {
  feature: string;
  mean_shap: number;
  impact: FeatureImpact;
  description: string;
}

export interface ClassRiskAnalytics {
  total_students: number;
  high_risk_count: number;
  medium_risk_count: number;
  low_risk_count: number;
  high_risk_rate: number;
  average_predicted_score10: number;
  average_predicted_gpa4: number;
  grade_distribution: Record<string, number>;
  top_class_risk_factors: ClassRiskFactor[];
}

export interface ClassStudentPrediction {
  student_id: string;
  student_name: string | null;
  fail_probability: number;
  predicted_course_fail: number;
  is_at_risk: boolean;
  risk_level: RiskLevel;
  predicted_score10: number;
  predicted_gpa4: number;
  predicted_letter_grade: string;
  current_marks: Record<string, number | null>;
  top_shap_factors: ShapFactor[];
}

export interface ClassPrediction {
  class_id: string;
  course_code: string;
  course_name: string | null;
  credits: number | null;
  class_group: string | null;
  lecturer_name: string | null;
  semester_code: string;
  inference_time_ms: number;
  analytics: ClassRiskAnalytics;
  students: ClassStudentPrediction[];
}

export interface PredictClassPayload {
  class_id: string;
  include_shap?: boolean;
}

export type TargetGoal = 'PASS' | 'GRADE_C' | 'GRADE_B' | 'GRADE_A';
export type AdviceSource = 'cache' | 'gemini' | 'fallback';

export interface PredictCourseCounterfactualPayload {
  student_id: string;
  course_code: string;
  semester_code?: string | null;
  target_goal?: TargetGoal;
  locked_components?: string[] | null;
  allow_improve_recorded_process?: boolean;
  what_if_marks?: Record<string, number | null> | null;
}

export interface CounterfactualPlan {
  plan_id: string;
  title: string;
  changes: Record<string, number | null>;
  projected_fail_probability: number;
  projected_score10: number;
  projected_letter_grade: string;
  effort_score: number;
  is_feasible: boolean;
}

export interface FinalExamTargetSummary {
  pass_score: number | null;
  grade_c_score: number | null;
  grade_b_score: number | null;
  grade_a_score: number | null;
  is_pass_feasible: boolean;
  used_exact_marks: boolean;
  final_exam_weight: number;
}

export interface PedagogicalRecommendation {
  scenario_code: string;
  category: string;
  priority: string;
  title: string;
  message: string;
  targets: Record<string, any>;
  linked_shap_features: string[];
  can_withdraw_hint: boolean;
}

export interface CourseCounterfactualBaseline {
  fail_probability: number;
  is_calibrated: boolean;
  predicted_course_fail: number;
  is_at_risk: boolean;
  risk_level: RiskLevel;
  predicted_score10: number;
  predicted_gpa4: number;
  predicted_letter_grade: string;
  current_marks: Record<string, number | null>;
  weights: Record<string, number>;
}

export interface CourseCounterfactual {
  student_id: string;
  course_code: string;
  course_name: string | null;
  credits: number | null;
  class_id: string | null;
  class_group: string | null;
  lecturer_name: string | null;
  semester_code: string;
  target_goal: TargetGoal | string;
  already_at_target: boolean;
  is_feasible: boolean;
  editable_components: string[];
  inference_time_ms: number;
  baseline: CourseCounterfactualBaseline;
  plans: CounterfactualPlan[];
  final_exam_targets: FinalExamTargetSummary;
  recommendations: PedagogicalRecommendation[];
  top_shap_factors: ShapFactor[];
}

export interface CourseAdviseAIPayload extends PredictCourseCounterfactualPayload {
  force_refresh?: boolean;
}

export interface CourseAdviseAI {
  course_code: string;
  course_name: string | null;
  semester_code: string;
  target_goal: string;
  scenario_code: string | null;
  advice_markdown: string;
  source: AdviceSource;
  model_name: string | null;
  cached_at: string | null;
}

export interface WhatIfCourseImprovementPayload {
  course_code: string;
  new_gpa4: number; // 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0
}

export interface StudentWhatIfSimulatePayload {
  student_id: string;
  target_degree_gpa: number;
  remaining_semesters: number;
  course_improvements: WhatIfCourseImprovementPayload[];
  expected_remaining_gpa?: number | null;
}

export interface StudentWhatIfRecommendPayload {
  student_id: string;
  target_degree_gpa: number;
  remaining_semesters: number;
  desired_max_remaining_gpa?: number | null;
  assumed_retake_target_gpa4?: number;
  include_all_completed?: boolean;
}

export interface WhatIfCompletedCourseItem {
  course_code: string;
  course_name: string | null;
  credits: number;
  old_gpa4: number;
  letter_grade: string | null;
  block_id: string | null;
  block_name_vi: string | null;
  recommended_semester: number | null;
  is_improvable: boolean;
  max_direct_cpa_gain: number;
}

export interface SpilloverDetail {
  course_code: string;
  course_name: string | null;
  credits: number;
  block_id: string | null;
  block_name_vi: string | null;
  recommended_semester: number | null;
  trigger_type: string;
  source_courses: string[];
  source_course_names: string[];
  weight_used: number;
  baseline_gpa4: number;
  gpa_delta: number;
  projected_course_gpa: number;
}

export interface StudentWhatIfSimulation {
  student_id: string;
  inference_time_ms: number;
  current_cpa: number;
  cpa_after_retake: number;
  delta_cpa: number;
  direct_cpa_delta: number;
  spillover_cpa_delta: number;
  projected_graduation_cpa: number;
  max_achievable_cpa: number;
  remaining_new_credits: number;
  improve_credits: number;
  total_credits_to_take: number;
  credits_per_semester: number;
  required_gpa_remaining: number;
  feasibility_status: string;
  total_retake_credits: number;
  retake_ratio: number;
  exceeds_credit_cap: boolean;
  exceeds_retake_cap: boolean;
  spillover_details: SpilloverDetail[];
  ml_assessment: Record<string, any> | null;
}

export interface StudentWhatIfContext {
  student_id: string;
  is_eligible: boolean;
  ineligible_reason: string | null;
  current_cpa: number;
  accumulated_graded_credits: number;
  total_passed_credits: number;
  curriculum_total_credits: number;
  remaining_new_credits: number;
  past_retake_credits: number;
  is_graduated: boolean;
  estimated_remaining_semesters: number;
  completed_courses: WhatIfCompletedCourseItem[];
  uncompleted_courses_count: number;
  baseline_simulation: StudentWhatIfSimulation | null;
}

export interface RecommendedWhatIfCourseItem {
  course_code: string;
  course_name: string | null;
  credits: number;
  old_gpa4: number;
  new_gpa4: number;
  block_id: string | null;
  block_name_vi: string | null;
}

export interface StudentWhatIfRecommend {
  student_id: string;
  inference_time_ms: number;
  desired_max_remaining_gpa: number;
  selected_courses: RecommendedWhatIfCourseItem[];
  simulation: StudentWhatIfSimulation;
}

// ==========================================
// Admin ML Operations Types
// ==========================================
export type MlJobType = 'SYNC_DATA' | 'RETRAIN_MODELS';
export type MlJobStatus = 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'FAILED';

export interface AdminMlHealthSnapshot {
  status: string;
  service: string;
  model_status: string;
  fail_threshold: number;
  total_records_cached: number;
  metrics: Record<string, any>;
  student_snapshots_cached: number;
  artifact_source: 'volume' | 'image' | string;
  data_version: string | null;
  data_updated_at: string | null;
  model_version: string | null;
  model_updated_at: string | null;
  student_tier_metrics: {
    dropout_roc_auc?: number | null;
    interval_80_coverage?: number | null;
    median_mae?: number | null;
    overload_pct_inverse_increase?: number | null;
    [key: string]: any;
  };
  active_job: Record<string, any> | null;
}

export interface AdminMlCooldowns {
  sync_retry_after_s: number;
  retrain_retry_after_s: number;
}

export interface MlTier1Metrics {
  roc_auc?: number | null;
  average_precision?: number | null;
  calibrated_threshold?: number | null;
  f1?: number | null;
  score10_mae?: number | null;
  [key: string]: any;
}

export interface MlTier2Metrics {
  dropout_roc_auc?: number | null;
  interval_80_coverage?: number | null;
  median_mae?: number | null;
  raw_quantile_crossing_rate?: number | null;
  overload_pct_inverse_increase?: number | null;
  [key: string]: any;
}

/**
 * Snapshot stored in `metrics_before` and `metrics_after`:
 * - `metrics_before`: `/health` snapshot enriched with normalized `tier1` & `tier2` summaries.
 * - `metrics_after` (`RETRAIN_MODELS`): `{ tier1, tier2 }` produced by Model Service Quality Gate.
 * - `metrics_after` (`SYNC_DATA`): enriched post-reload `/health` snapshot, or `{ data_stats }` if reload timed out.
 */
export interface MlJobMetricsSnapshot {
  tier1?: MlTier1Metrics;
  tier2?: MlTier2Metrics;
  total_records_cached?: number;
  student_snapshots_cached?: number;
  artifact_source?: string;
  data_updated_at?: string | null;
  model_updated_at?: string | null;
  data_stats?: {
    course_records?: number;
    student_snapshots?: number;
    [key: string]: any;
  };
  [key: string]: any;
}

export interface MlJob {
  id: string;
  job_type: MlJobType;
  status: MlJobStatus;
  step: string | null;
  step_label: string | null;
  progress_pct: number;
  sync_before_retrain: boolean;
  modal_call_id: string | null;
  triggered_by: string;
  triggered_by_name: string | null;
  metrics_before: MlJobMetricsSnapshot | null;
  metrics_after: MlJobMetricsSnapshot | null;
  data_stats: {
    course_records?: number;
    student_snapshots?: number;
    [key: string]: any;
  } | null;
  error_message: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
}

export interface MlJobListResponse {
  items: MlJob[];
  total: number;
}

export interface AdminMlRetrainRequest {
  sync_before_retrain?: boolean;
}

export interface AdminMlStatusResponse {
  service_online: boolean;
  health: AdminMlHealthSnapshot | null;
  active_job: MlJob | null;
  cooldowns: AdminMlCooldowns;
}

// ==========================================
// Academic Advising & Messaging Types
// ==========================================
export type AdvisingRiskLevel = 'CRITICAL' | 'WARNING' | 'SAFE';
export type AdvisingSessionStatus = 'ACTIVE' | 'RESOLVED' | 'CLOSED';
export type AdvisingMessageType = 'NOTICE' | 'REPLY' | 'TASK_NOTICE' | 'APPOINTMENT_NOTICE';
export type AppointmentStatus = 'PENDING' | 'CONFIRMED' | 'CANCELLED' | 'COMPLETED';
export type TaskPriority = 'HIGH' | 'MEDIUM' | 'NORMAL';

export interface AdvisingMessage {
  id: string; // UUID
  session_id: string; // UUID
  sender_id: string;
  sender_role: 'student' | 'lecturer' | 'admin' | string;
  sender_name: string;
  message_type: AdvisingMessageType;
  content: string;
  attachments?: any | null;
  is_read: boolean;
  read_at?: string | null;
  created_at: string;
}

export interface AdvisingSession {
  id: string; // UUID
  student_id: string;
  student_name?: string | null;
  lecturer_id: string;
  lecturer_name?: string | null;
  course_code: string;
  course_name?: string | null;
  semester_code: string;
  topic: string;
  risk_level: AdvisingRiskLevel;
  status: AdvisingSessionStatus;
  unread_count: number;
  last_message?: AdvisingMessage | null;
  last_message_at: string;
  created_at: string;
  updated_at: string;
}

export interface AdvisingSessionCreatePayload {
  student_id: string;
  course_code: string;
  semester_code?: string;
  topic: string;
  risk_level?: AdvisingRiskLevel;
  lecturer_id?: string;
}

export interface AdvisingMessageCreatePayload {
  content: string;
  message_type?: AdvisingMessageType;
  attachments?: any | null;
}

export interface AdvisingAppointment {
  id: string; // UUID
  session_id: string; // UUID
  student_id: string;
  lecturer_id: string;
  course_code: string;
  created_by_id?: string | null;
  created_by_role?: string | null;
  subject: string;
  time_slot: string;
  meeting_type: 'OFFICE' | 'ONLINE';
  location: string;
  notes?: string | null;
  status: AppointmentStatus;
  created_at: string;
  updated_at: string;
}

export interface AdvisingAppointmentCreatePayload {
  subject: string;
  time_slot: string;
  meeting_type?: 'OFFICE' | 'ONLINE';
  location: string;
  notes?: string | null;
}

export interface AdvisingAppointmentStatusUpdatePayload {
  status: AppointmentStatus;
}

export interface AdvisingActionTask {
  id: string; // UUID
  session_id: string; // UUID
  student_id: string;
  lecturer_id: string;
  course_code: string;
  title: string;
  description?: string | null;
  deadline: string;
  priority: TaskPriority;
  completed: boolean;
  completed_at?: string | null;
  created_at: string;
}

export interface AdvisingActionTaskCreatePayload {
  title: string;
  description?: string | null;
  deadline: string;
  priority?: TaskPriority;
}

export interface AdvisingActionTaskTogglePayload {
  completed: boolean;
}

export interface UnreadCountResponse {
  unread_count: number;
}

export type AdvisingNotificationDirection = 'all' | 'received' | 'sent';

export interface AdvisingNotificationItem {
  id: string; // UUID
  session_id: string; // UUID
  course_code: string;
  course_name?: string | null;
  semester_code: string;
  student_id: string;
  student_name?: string | null;
  lecturer_id: string;
  lecturer_name?: string | null;
  sender_id: string;
  sender_role: string;
  sender_name: string;
  message_type: string;
  content: string;
  is_read: boolean;
  read_at?: string | null;
  created_at: string;
  direction: 'received' | 'sent';
}

export interface AdvisingNotificationListResponse {
  items: AdvisingNotificationItem[];
  total: number;
  unread_count: number;
  received_count: number;
  sent_count: number;
  has_more: boolean;
}

export interface MarkReadResponse {
  marked_count: number;
  unread_count: number;
}
```

---

## 6. Frontend Auth Architecture (In-Memory Access Token + HttpOnly Refresh Cookie)

No tokens are ever stored in `localStorage` or `sessionStorage`.

### Option A Proxy Setup (Vercel Rewrite + Vite Dev Proxy)

Proxy only `/api/v1/auth/*` through the Frontend origin so the `HttpOnly` refresh cookie is **First-Party (`SameSite=Lax`)** and works across Chrome, Safari, iOS, and Incognito, while heavy ML/AI endpoints call Render directly with the in-memory Bearer token:

```json
// vercel.json (Frontend repo root)
{
  "rewrites": [
    {
      "source": "/api/v1/auth/:path*",
      "destination": "https://backend-tfin.onrender.com/api/v1/auth/:path*"
    }
  ]
}
```

```typescript
// vite.config.ts (local dev proxy)
export default defineConfig({
  server: {
    proxy: {
      '/api/v1/auth': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
});
```

### In-Memory Token Store & Axios Client

```typescript
// src/services/tokenStore.ts (RAM only — never persisted to localStorage)
let accessToken: string | null = null;

export const getAccessToken = (): string | null => accessToken;
export const setAccessToken = (token: string | null): void => {
  accessToken = token;
};
export const clearAccessToken = (): void => {
  accessToken = null;
};
```

```typescript
// src/services/apiClient.ts
import axios, { AxiosError, InternalAxiosRequestConfig } from 'axios';
import type { LogoutResponse, TokenResponse } from '../types/api';
import { clearAccessToken, getAccessToken, setAccessToken } from './tokenStore';

// Heavy APIs call Render directly with Bearer token; auth calls go through same-origin rewrite
const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1';
const AUTH_BASE_URL = '/api/v1/auth';

export const authClient = axios.create({
  baseURL: AUTH_BASE_URL,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
    'X-Requested-With': 'XMLHttpRequest',
  },
});

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  headers: {
    'Content-Type': 'application/json',
  },
});

// Multi-tab logout synchronization
const authChannel = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('auth') : null;
authChannel?.addEventListener('message', (event) => {
  if (event.data === 'LOGOUT') {
    clearAccessToken();
    window.location.href = '/login';
  }
});

// Singleton refresh promise prevents duplicate rotation races (including React StrictMode double-mount)
let refreshPromise: Promise<string> | null = null;

export async function silentRefresh(): Promise<string> {
  if (!refreshPromise) {
    refreshPromise = authClient
      .post<TokenResponse>('/refresh')
      .then(({ data }) => {
        setAccessToken(data.access_token);
        return data.access_token;
      })
      .finally(() => {
        refreshPromise = null;
      });
  }
  return refreshPromise;
}

export async function logout(): Promise<void> {
  try {
    await authClient.post<LogoutResponse>('/logout');
  } finally {
    clearAccessToken();
    authChannel?.postMessage('LOGOUT');
  }
}

// Request Interceptor: Attach in-memory Access Token
apiClient.interceptors.request.use(
  (config: InternalAxiosRequestConfig) => {
    const token = getAccessToken();
    if (token && config.headers) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => Promise.reject(error)
);

// Response Interceptor: Handle 401 via singleton silentRefresh()
apiClient.interceptors.response.use(
  (response) => response,
  async (error: AxiosError) => {
    const originalRequest = error.config as InternalAxiosRequestConfig & { _retry?: boolean };

    if (
      error.response?.status === 401 &&
      originalRequest &&
      !originalRequest._retry &&
      !originalRequest.url?.includes('/auth/login') &&
      !originalRequest.url?.includes('/auth/refresh') &&
      !originalRequest.url?.includes('/auth/logout')
    ) {
      originalRequest._retry = true;
      try {
        const newToken = await silentRefresh();
        if (originalRequest.headers) {
          originalRequest.headers.Authorization = `Bearer ${newToken}`;
        }
        return apiClient(originalRequest);
      } catch (refreshError) {
        clearAccessToken();
        window.location.href = '/login';
        return Promise.reject(refreshError);
      }
    }

    return Promise.reject(error);
  }
);
```
