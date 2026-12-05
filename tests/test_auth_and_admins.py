"""Tests for authentication, HttpOnly refresh cookies, rotation/reuse detection, admin routes, and exceptions."""

from fastapi import status
from fastapi.testclient import TestClient
import pytest

from app.api.deps import get_current_admin
from app.core.config import Settings, settings
from app.core.exceptions import EntityNotFoundError
from app.main import app
from tests.conftest import auth_headers

CSRF_HEADERS = {"X-Requested-With": "XMLHttpRequest"}


def _set_refresh_cookie_on_client(client: TestClient, token_value: str) -> None:
    client.cookies.clear()
    client.cookies.set(
        settings.REFRESH_COOKIE_NAME,
        token_value,
        path=settings.REFRESH_COOKIE_PATH,
    )


def test_login_refresh_and_token_confusion_prevention(
    client: TestClient,
    seeded_entities: dict[str, object],
) -> None:
    student_user = seeded_entities["student_user"]

    # Login succeeds with valid credentials, returns access_token in JSON and refresh_token in HttpOnly cookie
    res = client.post(
        "/api/v1/auth/login",
        json={"email": "student1@hcmut.edu.vn", "password": "Password123!"},
    )
    assert res.status_code == status.HTTP_200_OK
    tokens = res.json()
    assert tokens["token_type"] == "bearer"
    assert tokens["access_token"]
    assert tokens["expires_in"] == settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60
    assert "refresh_token" not in tokens

    set_cookie_header = res.headers.get("set-cookie", "")
    assert f"{settings.REFRESH_COOKIE_NAME}=" in set_cookie_header
    assert "httponly" in set_cookie_header.lower()
    assert f"path={settings.REFRESH_COOKIE_PATH}".lower() in set_cookie_header.lower()
    assert f"samesite={settings.REFRESH_COOKIE_SAMESITE}".lower() in set_cookie_header.lower()

    refresh_cookie_value = res.cookies.get(settings.REFRESH_COOKIE_NAME)
    assert refresh_cookie_value

    # Access token works for /users/me
    me_res = client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    assert me_res.status_code == status.HTTP_200_OK
    assert me_res.json()["user_code"] == student_user.user_code

    # Refresh token MUST be rejected as a Bearer access token
    confused_me = client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {refresh_cookie_value}"},
    )
    assert confused_me.status_code == status.HTTP_401_UNAUTHORIZED

    # Access token stuffed into refresh cookie MUST be rejected at /auth/refresh and cleared
    _set_refresh_cookie_on_client(client, tokens["access_token"])
    confused_refresh = client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS)
    assert confused_refresh.status_code == status.HTTP_401_UNAUTHORIZED
    assert "max-age=0" in confused_refresh.headers.get("set-cookie", "").lower()

    # Valid refresh cookie rotates both access token and refresh cookie
    _set_refresh_cookie_on_client(client, refresh_cookie_value)
    refreshed = client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS)
    assert refreshed.status_code == status.HTTP_200_OK
    refreshed_body = refreshed.json()
    assert refreshed_body["access_token"]
    assert "refresh_token" not in refreshed_body
    rotated_cookie_value = refreshed.cookies.get(settings.REFRESH_COOKIE_NAME)
    assert rotated_cookie_value
    assert rotated_cookie_value != refresh_cookie_value

    # Swagger OAuth2 Authorize form-urlencoded login (username=email, password) also succeeds
    form_res = client.post(
        "/api/v1/auth/login",
        data={"username": "student1@hcmut.edu.vn", "password": "Password123!"},
    )
    assert form_res.status_code == status.HTTP_200_OK
    assert form_res.json()["access_token"]
    assert form_res.cookies.get(settings.REFRESH_COOKIE_NAME)


def test_refresh_cookie_csrf_protection_and_origin_validation(
    client: TestClient,
    seeded_entities: dict[str, object],
) -> None:
    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": "student1@hcmut.edu.vn", "password": "Password123!"},
    )
    assert login_res.status_code == status.HTTP_200_OK
    r1 = login_res.cookies.get(settings.REFRESH_COOKIE_NAME)
    assert r1

    # 1. Missing X-Requested-With header is rejected with 403 and does NOT wipe victim's cookie
    no_csrf = client.post("/api/v1/auth/refresh")
    assert no_csrf.status_code == status.HTTP_403_FORBIDDEN
    assert no_csrf.json()["error"]["code"] == "CSRF_HEADER_MISSING"
    assert "set-cookie" not in no_csrf.headers

    # 2. Disallowed cross-site Origin is rejected with 403 even with X-Requested-With
    bad_origin = client.post(
        "/api/v1/auth/refresh",
        headers={**CSRF_HEADERS, "Origin": "https://evil-attacker.example"},
    )
    assert bad_origin.status_code == status.HTTP_403_FORBIDDEN
    assert bad_origin.json()["error"]["code"] == "CSRF_ORIGIN_FORBIDDEN"

    # 3. Missing CSRF header on /auth/logout is also blocked (prevents logout-CSRF)
    bad_logout = client.post("/api/v1/auth/logout")
    assert bad_logout.status_code == status.HTTP_403_FORBIDDEN
    assert bad_logout.json()["error"]["code"] == "CSRF_HEADER_MISSING"

    # 4. Allowed Origin + X-Requested-With succeeds using the intact cookie
    allowed_origin = settings.BACKEND_CORS_ORIGINS[0]
    ok_res = client.post(
        "/api/v1/auth/refresh",
        headers={**CSRF_HEADERS, "Origin": allowed_origin},
    )
    assert ok_res.status_code == status.HTTP_200_OK
    assert ok_res.json()["access_token"]


def test_refresh_token_reuse_detection_revokes_entire_family(
    client: TestClient,
    seeded_entities: dict[str, object],
) -> None:
    # Login creates token family with R1
    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": "student1@hcmut.edu.vn", "password": "Password123!"},
    )
    assert login_res.status_code == status.HTTP_200_OK
    r1 = login_res.cookies.get(settings.REFRESH_COOKIE_NAME)
    assert r1

    # Legitimate refresh rotates R1 -> R2
    r2_res = client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS)
    assert r2_res.status_code == status.HTTP_200_OK
    r2 = r2_res.cookies.get(settings.REFRESH_COOKIE_NAME)
    assert r2 and r2 != r1

    # Attacker replays already-used R1 -> 401 + cookie cleared + entire family revoked in DB
    _set_refresh_cookie_on_client(client, r1)
    replay_res = client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS)
    assert replay_res.status_code == status.HTTP_401_UNAUTHORIZED
    assert "reuse detected" in replay_res.json()["detail"].lower()
    assert "max-age=0" in replay_res.headers.get("set-cookie", "").lower()

    # Subsequent attempt with legitimate R2 MUST also fail because the whole family was revoked
    _set_refresh_cookie_on_client(client, r2)
    victim_res = client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS)
    assert victim_res.status_code == status.HTTP_401_UNAUTHORIZED


def test_logout_and_logout_all_revoke_sessions_in_db(
    client: TestClient,
    seeded_entities: dict[str, object],
) -> None:
    # Session A (Device 1)
    login_a = client.post(
        "/api/v1/auth/login",
        json={"email": "student1@hcmut.edu.vn", "password": "Password123!"},
    )
    assert login_a.status_code == status.HTTP_200_OK
    cookie_a = login_a.cookies.get(settings.REFRESH_COOKIE_NAME)
    access_a = login_a.json()["access_token"]
    assert cookie_a

    # Session B (Device 2)
    client.cookies.clear()
    login_b = client.post(
        "/api/v1/auth/login",
        json={"email": "student1@hcmut.edu.vn", "password": "Password123!"},
    )
    assert login_b.status_code == status.HTTP_200_OK
    cookie_b = login_b.cookies.get(settings.REFRESH_COOKIE_NAME)
    assert cookie_b and cookie_b != cookie_a

    # Logout Session A -> clears cookie and revokes Session A in DB only
    _set_refresh_cookie_on_client(client, cookie_a)
    logout_res = client.post("/api/v1/auth/logout", headers=CSRF_HEADERS)
    assert logout_res.status_code == status.HTTP_200_OK
    assert "max-age=0" in logout_res.headers.get("set-cookie", "").lower()

    # Session A refresh token can no longer be used
    _set_refresh_cookie_on_client(client, cookie_a)
    assert client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS).status_code == status.HTTP_401_UNAUTHORIZED

    # Session B is still valid and rotates to cookie_b2
    _set_refresh_cookie_on_client(client, cookie_b)
    b_refresh = client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS)
    assert b_refresh.status_code == status.HTTP_200_OK
    cookie_b2 = b_refresh.cookies.get(settings.REFRESH_COOKIE_NAME)
    assert cookie_b2

    # Logout-all revokes remaining Session B across all devices
    logout_all_res = client.post(
        "/api/v1/auth/logout-all",
        headers={"Authorization": f"Bearer {access_a}"},
    )
    assert logout_all_res.status_code == status.HTTP_200_OK
    assert logout_all_res.json()["revoked_sessions"] >= 1
    assert "max-age=0" in logout_all_res.headers.get("set-cookie", "").lower()

    _set_refresh_cookie_on_client(client, cookie_b2)
    assert client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS).status_code == status.HTTP_401_UNAUTHORIZED


def test_cookie_security_validation_rejects_samesite_none_without_secure() -> None:
    cfg = Settings(
        ENVIRONMENT="development",
        REFRESH_COOKIE_SAMESITE="none",
        REFRESH_COOKIE_SECURE=False,
    )
    with pytest.raises(RuntimeError, match="REFRESH_COOKIE_SECURE=true"):
        cfg.validate_security()

    # Default auto-secure enables Secure=True in production and for SameSite=none
    assert Settings(ENVIRONMENT="production", REFRESH_COOKIE_SECURE=None).refresh_cookie_secure_effective is True
    assert Settings(ENVIRONMENT="development", REFRESH_COOKIE_SAMESITE="none", REFRESH_COOKIE_SECURE=None).refresh_cookie_secure_effective is True
    assert Settings(ENVIRONMENT="development", REFRESH_COOKIE_SAMESITE="lax", REFRESH_COOKIE_SECURE=None).refresh_cookie_secure_effective is False


def test_current_admin_dependency_enforces_role(seeded_entities: dict[str, object]) -> None:
    admin_user = seeded_entities["admin_user"]
    student_user = seeded_entities["student_user"]

    assert get_current_admin(admin_user) == admin_user

    try:
        get_current_admin(student_user)
        assert False, "Expected HTTPException 403 for non-admin user"
    except Exception as exc:
        assert getattr(exc, "status_code", None) == status.HTTP_403_FORBIDDEN


def test_admin_crud_endpoints(
    client: TestClient,
    seeded_entities: dict[str, object],
) -> None:
    admin_user = seeded_entities["admin_user"]
    headers = auth_headers(admin_user)

    # Create own admin profile
    create_res = client.post(
        "/api/v1/admins/",
        headers=headers,
        json={
            "admin_id": admin_user.user_code,
            "department": "Phong Dao Tao",
            "user_id": str(admin_user.id),
        },
    )
    assert create_res.status_code == status.HTTP_201_CREATED
    assert create_res.json()["admin_id"] == "AD001"

    # Duplicate returns 409
    dup_res = client.post(
        "/api/v1/admins/",
        headers=headers,
        json={"admin_id": admin_user.user_code, "department": "Phong Dao Tao"},
    )
    assert dup_res.status_code == status.HTTP_409_CONFLICT

    # Detail includes nested user
    get_res = client.get(f"/api/v1/admins/{admin_user.user_code}", headers=headers)
    assert get_res.status_code == status.HTTP_200_OK
    assert get_res.json()["user"]["email"] == "admin1@hcmut.edu.vn"

    # Update
    upd_res = client.put(
        f"/api/v1/admins/{admin_user.user_code}",
        headers=headers,
        json={"department": "Phong Cong Tac Sinh Vien"},
    )
    assert upd_res.status_code == status.HTTP_200_OK
    assert upd_res.json()["department"] == "Phong Cong Tac Sinh Vien"

    # List with filter
    list_res = client.get("/api/v1/admins/", headers=headers, params={"department": "Cong Tac"})
    assert list_res.status_code == status.HTTP_200_OK
    assert len(list_res.json()) == 1

    # Self-delete is blocked with 400
    self_del_res = client.delete(f"/api/v1/admins/{admin_user.user_code}", headers=headers)
    assert self_del_res.status_code == status.HTTP_400_BAD_REQUEST

    # Create and delete another admin profile succeeds
    other_user_res = client.post(
        "/api/v1/users/",
        headers=headers,
        json={
            "user_code": "AD002",
            "name": "Admin Two",
            "email": "admin2@hcmut.edu.vn",
            "role": "admin",
            "password": "Password123!",
        },
    )
    assert other_user_res.status_code == status.HTTP_201_CREATED
    other_admin_create = client.post(
        "/api/v1/admins/",
        headers=headers,
        json={
            "admin_id": "AD002",
            "department": "Phong Khao Thi",
            "user_id": other_user_res.json()["id"],
        },
    )
    assert other_admin_create.status_code == status.HTTP_201_CREATED
    del_res = client.delete("/api/v1/admins/AD002", headers=headers)
    assert del_res.status_code == status.HTTP_204_NO_CONTENT
    assert client.get("/api/v1/admins/AD002", headers=headers).status_code == status.HTTP_404_NOT_FOUND


def test_global_app_exception_handler(client: TestClient) -> None:
    @app.get("/_test_domain_error", include_in_schema=False)
    def _raise_domain_error():
        raise EntityNotFoundError("Sample domain entity missing")

    res = client.get("/_test_domain_error")
    assert res.status_code == status.HTTP_404_NOT_FOUND
    body = res.json()
    assert body["detail"] == "Sample domain entity missing"
    assert body["error"]["code"] == "ENTITY_NOT_FOUND"
    assert body["error"]["status"] == 404
    assert body["error"]["path"] == "/_test_domain_error"
    assert body["error"]["timestamp"]

    # StarletteHTTPException (e.g., unknown route 404)
    not_found_res = client.get("/api/v1/non-existent-route-xyz")
    assert not_found_res.status_code == status.HTTP_404_NOT_FOUND
    nf_body = not_found_res.json()
    assert nf_body["detail"] == "Not Found"
    assert nf_body["error"]["code"] == "NOT_FOUND"

    # Missing refresh cookie at /auth/refresh returns structured 401 envelope
    missing_cookie_res = client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS)
    assert missing_cookie_res.status_code == status.HTTP_401_UNAUTHORIZED
    assert missing_cookie_res.json()["error"]["code"] == "UNAUTHORIZED"

    # /auth/login custom credential parser routes through RequestValidationError (422) handler
    login_val_res = client.post("/api/v1/auth/login", json={})
    assert login_val_res.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    login_val_body = login_val_res.json()
    assert isinstance(login_val_body["detail"], list)
    assert login_val_body["error"]["code"] == "VALIDATION_ERROR"
    assert login_val_body["error"]["message"] == "Request validation failed"
    assert len(login_val_body["error"]["details"]) >= 1

    # Unhandled 500 exception returns structured JSON envelope
    @app.get("/_test_unhandled_error", include_in_schema=False)
    def _raise_unhandled():
        raise RuntimeError("Unexpected boom")

    safe_client = TestClient(app, raise_server_exceptions=False)
    err500 = safe_client.get("/_test_unhandled_error")
    assert err500.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    err500_body = err500.json()
    assert err500_body["detail"] == "Internal server error"
    assert err500_body["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert err500_body["error"]["path"] == "/_test_unhandled_error"


def test_long_password_does_not_crash_and_case_insensitive_email(
    client: TestClient,
    seeded_entities: dict[str, object],
) -> None:
    # Login with >72-byte password must return 401 cleanly (not 500 ValueError)
    res_long = client.post(
        "/api/v1/auth/login",
        json={"email": "student1@hcmut.edu.vn", "password": "a" * 100},
    )
    assert res_long.status_code == status.HTTP_401_UNAUTHORIZED

    # Login with mixed-case email succeeds
    res_case = client.post(
        "/api/v1/auth/login",
        json={"email": "STUDENT1@HCMUT.EDU.VN", "password": "Password123!"},
    )
    assert res_case.status_code == status.HTTP_200_OK

    # Creating user with >72-byte password returns 422 cleanly
    res_create_long = client.post(
        "/api/v1/users/",
        headers=auth_headers(seeded_entities["admin_user"]),
        json={
            "user_code": "2699001",
            "name": "Long Pass User",
            "email": "longpass@hcmut.edu.vn",
            "role": "student",
            "password": "x" * 80,
        },
    )
    assert res_create_long.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_admin_system_stats_and_atomic_active_semester(
    client: TestClient,
    seeded_entities: dict[str, object],
) -> None:
    headers = auth_headers(seeded_entities["admin_user"])

    # Stats endpoint returns exact SQL counts
    stats_res = client.get("/api/v1/admins/stats", headers=headers)
    assert stats_res.status_code == status.HTTP_200_OK
    stats = stats_res.json()
    assert stats["students_count"] >= 2
    assert stats["lecturers_count"] >= 1
    assert stats["courses_count"] >= 1
    assert stats["active_semester_code"] == "HK261"

    # Creating a new active semester atomically deactivates HK261
    create_sem = client.post(
        "/api/v1/semesters/",
        headers=headers,
        json={
            "semester_code": "HK262",
            "academic_year": "2026-2027",
            "term": 2,
            "is_active": True,
        },
    )
    assert create_sem.status_code == status.HTTP_201_CREATED

    all_sems = client.get("/api/v1/semesters/", headers=headers).json()
    active_sems = [s for s in all_sems if s["is_active"]]
    assert [s["semester_code"] for s in active_sems] == ["HK262"]

    # Switching back via PUT atomically deactivates HK262
    switch_back = client.put("/api/v1/semesters/HK261", headers=headers, json={"is_active": True})
    assert switch_back.status_code == status.HTTP_200_OK
    all_sems_after = client.get("/api/v1/semesters/", headers=headers).json()
    active_after = [s for s in all_sems_after if s["is_active"]]
    assert [s["semester_code"] for s in active_after] == ["HK261"]
