"""Tests verifying Alembic migration chain integrity and idempotent student sync migration."""

import importlib.util
from pathlib import Path

from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
import sqlalchemy as sa


BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = BACKEND_ROOT / "alembic" / "versions" / "a1f4c8e92d10_sync_students_clean_columns.py"
CACHE_MIGRATION_PATH = BACKEND_ROOT / "alembic" / "versions" / "0ba7ef565c09_add_ai_advice_cache_table.py"
SEMESTER_DEADLINE_MIGRATION_PATH = (
    BACKEND_ROOT / "alembic" / "versions" / "8cb8aae46e53_add_withdraw_deadline_to_semesters.py"
)
APPOINTMENT_CREATOR_MIGRATION_PATH = (
    BACKEND_ROOT / "alembic" / "versions" / "d4e7f1a29b3c_add_created_by_to_advising_appointments.py"
)
REFRESH_TOKENS_MIGRATION_PATH = (
    BACKEND_ROOT / "alembic" / "versions" / "e9f2a4c71b8d_add_refresh_tokens_table.py"
)
ML_JOBS_MIGRATION_PATH = (
    BACKEND_ROOT / "alembic" / "versions" / "f3a9c1e2b4d7_add_ml_jobs_table.py"
)


def _load_migration(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_alembic_has_single_head_at_latest_revision() -> None:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["f3a9c1e2b4d7"]


def test_ml_jobs_migration_upgrade_downgrade_and_single_active_index() -> None:
    """Verify ml_jobs table, indexes, single-active partial unique lock, and idempotency."""
    import pytest

    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                CREATE TABLE users (
                    id VARCHAR(36) PRIMARY KEY,
                    user_code VARCHAR(50) NOT NULL,
                    name VARCHAR(255) NOT NULL,
                    email VARCHAR(255) NOT NULL,
                    password_hash VARCHAR(255) NOT NULL,
                    role VARCHAR(50) NOT NULL
                )
                """
            )
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO users (id, user_code, name, email, password_hash, role)
                VALUES ('00000000-0000-0000-0000-000000000001', 'AD00001', 'Admin', 'a@b.c', 'hash', 'admin')
                """
            )
        )
        migration = _load_migration(ML_JOBS_MIGRATION_PATH, "ml_jobs_migration")
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx) as ops:
            migration.op = ops
            migration.upgrade()
            # Calling upgrade again must be idempotent
            migration.upgrade()

        inspector = sa.inspect(conn)
        assert "ml_jobs" in inspector.get_table_names()
        cols = {c["name"] for c in inspector.get_columns("ml_jobs")}
        assert cols == {
            "id",
            "job_type",
            "status",
            "step",
            "step_label",
            "progress_pct",
            "sync_before_retrain",
            "modal_call_id",
            "triggered_by",
            "metrics_before",
            "metrics_after",
            "data_stats",
            "error_message",
            "created_at",
            "started_at",
            "finished_at",
            "updated_at",
        }
        idx_names = {
            row[0]
            for row in conn.execute(
                sa.text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'ml_jobs'")
            )
        }
        assert {
            "uq_ml_jobs_single_active",
            "ix_ml_jobs_created_at_desc",
            "ix_ml_jobs_type_status_finished",
        }.issubset(idx_names)

        # Multiple terminal jobs and one active job are allowed
        for jid, jstatus in (
            ("00000000-0000-0000-0000-000000000101", "SUCCEEDED"),
            ("00000000-0000-0000-0000-000000000102", "FAILED"),
            ("00000000-0000-0000-0000-000000000103", "PENDING"),
        ):
            conn.execute(
                sa.text(
                    """
                    INSERT INTO ml_jobs (id, job_type, status, triggered_by)
                    VALUES (:id, 'SYNC_DATA', :status, '00000000-0000-0000-0000-000000000001')
                    """
                ),
                {"id": jid, "status": jstatus},
            )

        # A second active job must violate uq_ml_jobs_single_active
        with pytest.raises(sa.exc.IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO ml_jobs (id, job_type, status, triggered_by)
                        VALUES ('00000000-0000-0000-0000-000000000104', 'RETRAIN_MODELS', 'RUNNING', '00000000-0000-0000-0000-000000000001')
                        """
                    )
                )

        with Operations.context(ctx) as ops:
            migration.op = ops
            migration.downgrade()
            # Calling downgrade again must also be idempotent
            migration.downgrade()

        assert "ml_jobs" not in sa.inspect(conn).get_table_names()
    engine.dispose()


def test_refresh_tokens_migration_upgrade_and_downgrade() -> None:
    """Verify refresh_tokens table + indexes are created and dropped idempotently."""
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                CREATE TABLE users (
                    id VARCHAR(36) PRIMARY KEY,
                    user_code VARCHAR(50) NOT NULL,
                    name VARCHAR(255) NOT NULL,
                    email VARCHAR(255) NOT NULL,
                    password_hash VARCHAR(255) NOT NULL,
                    role VARCHAR(50) NOT NULL
                )
                """
            )
        )
        migration = _load_migration(REFRESH_TOKENS_MIGRATION_PATH, "refresh_tokens_migration")
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx) as ops:
            migration.op = ops
            migration.upgrade()
            # Calling upgrade again must be idempotent
            migration.upgrade()

        inspector = sa.inspect(conn)
        assert "refresh_tokens" in inspector.get_table_names()
        cols = {c["name"] for c in inspector.get_columns("refresh_tokens")}
        assert {
            "jti",
            "family_id",
            "user_id",
            "token_hash",
            "created_at",
            "expires_at",
            "revoked_at",
            "replaced_by_jti",
            "user_agent",
            "ip_address",
        }.issubset(cols)
        idx_names = {idx["name"] for idx in inspector.get_indexes("refresh_tokens")}
        assert {
            "ix_refresh_tokens_family_id",
            "ix_refresh_tokens_user_id",
            "ix_refresh_tokens_token_hash",
            "ix_refresh_tokens_expires_at",
        }.issubset(idx_names)

        with Operations.context(ctx) as ops:
            migration.op = ops
            migration.downgrade()
            # Calling downgrade again must also be idempotent
            migration.downgrade()

        assert "refresh_tokens" not in sa.inspect(conn).get_table_names()
    engine.dispose()


def test_appointment_creator_migration_upgrade_and_downgrade() -> None:
    """Verify created_by_id and created_by_role are added and removed idempotently."""
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                CREATE TABLE advising_appointments (
                    id VARCHAR(36) PRIMARY KEY,
                    session_id VARCHAR(36) NOT NULL,
                    student_id VARCHAR(50) NOT NULL,
                    lecturer_id VARCHAR(50) NOT NULL,
                    course_code VARCHAR(20) NOT NULL,
                    subject VARCHAR(255) NOT NULL,
                    time_slot VARCHAR(100) NOT NULL,
                    meeting_type VARCHAR(20) NOT NULL DEFAULT 'OFFICE',
                    location VARCHAR(255) NOT NULL,
                    notes TEXT,
                    status VARCHAR(20) NOT NULL DEFAULT 'PENDING'
                )
                """
            )
        )
        migration = _load_migration(APPOINTMENT_CREATOR_MIGRATION_PATH, "appointment_creator_migration")
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx) as ops:
            migration.op = ops
            migration.upgrade()
            # Calling upgrade again must be idempotent
            migration.upgrade()

        cols = {c["name"] for c in sa.inspect(conn).get_columns("advising_appointments")}
        assert {"created_by_id", "created_by_role"}.issubset(cols)

        with Operations.context(ctx) as ops:
            migration.op = ops
            migration.downgrade()

        cols_after = {c["name"] for c in sa.inspect(conn).get_columns("advising_appointments")}
        assert "created_by_id" not in cols_after
        assert "created_by_role" not in cols_after
    engine.dispose()


def test_semester_withdraw_deadline_migration_upgrade_and_downgrade() -> None:
    """Verify withdraw_deadline column is added and removed idempotently on semesters."""
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                CREATE TABLE semesters (
                    semester_code VARCHAR(20) PRIMARY KEY,
                    academic_year VARCHAR(20) NOT NULL,
                    term INTEGER NOT NULL,
                    is_active BOOLEAN NOT NULL DEFAULT 0
                )
                """
            )
        )
        migration = _load_migration(SEMESTER_DEADLINE_MIGRATION_PATH, "semester_deadline_migration")
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx) as ops:
            migration.op = ops
            migration.upgrade()
            # Calling upgrade again must be idempotent
            migration.upgrade()

        cols = {c["name"] for c in sa.inspect(conn).get_columns("semesters")}
        assert "withdraw_deadline" in cols

        with Operations.context(ctx) as ops:
            migration.op = ops
            migration.downgrade()

        cols_after = {c["name"] for c in sa.inspect(conn).get_columns("semesters")}
        assert "withdraw_deadline" not in cols_after
    engine.dispose()


def test_ai_advice_cache_migration_upgrade_and_downgrade() -> None:
    """Verify ai_advice_cache migration creates and drops table + indexes cleanly."""
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        migration = _load_migration(CACHE_MIGRATION_PATH, "ai_advice_cache_migration")
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx) as ops:
            migration.op = ops
            migration.upgrade()

        inspector = sa.inspect(conn)
        assert "ai_advice_cache" in inspector.get_table_names()
        cols = {c["name"] for c in inspector.get_columns("ai_advice_cache")}
        assert {
            "id",
            "input_hash",
            "student_id",
            "course_code",
            "semester_code",
            "scenario_code",
            "advice_markdown",
            "model_name",
            "created_at",
            "expires_at",
        }.issubset(cols)

        with Operations.context(ctx) as ops:
            migration.op = ops
            migration.downgrade()

        assert "ai_advice_cache" not in sa.inspect(conn).get_table_names()
    engine.dispose()


def test_sync_students_migration_is_idempotent_on_already_clean_schema() -> None:
    """Running upgrade() on a Neon-like clean 8-column table must succeed as a no-op."""
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                CREATE TABLE students (
                    student_id VARCHAR(50) PRIMARY KEY,
                    user_id VARCHAR(36),
                    cohort VARCHAR(20) NOT NULL,
                    major VARCHAR(100) NOT NULL,
                    program VARCHAR(100),
                    specialization VARCHAR(100),
                    english_pass BOOLEAN DEFAULT 0,
                    ctxh_days INTEGER DEFAULT 0
                )
                """
            )
        )
        migration = _load_migration(MIGRATION_PATH, "sync_students_migration")
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx) as ops:
            migration.op = ops
            migration.upgrade()

        cols = {c["name"] for c in sa.inspect(conn).get_columns("students")}
        assert cols == {
            "student_id",
            "user_id",
            "cohort",
            "major",
            "program",
            "specialization",
            "english_pass",
            "ctxh_days",
        }
    engine.dispose()


def test_sync_students_migration_cleans_legacy_columns_and_adds_ctxh_days() -> None:
    """Running upgrade() on a table matching c724bc83c672 removes 5 legacy columns and adds ctxh_days."""
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                CREATE TABLE students (
                    student_id VARCHAR(50) PRIMARY KEY,
                    user_id VARCHAR(36),
                    cohort VARCHAR(20) NOT NULL,
                    major VARCHAR(100) NOT NULL,
                    program VARCHAR(100),
                    specialization VARCHAR(100),
                    family_income VARCHAR(50),
                    financial_pressure VARCHAR(50),
                    living_condition VARCHAR(50),
                    english_pass BOOLEAN DEFAULT 0,
                    english_eligibility_by_semester TEXT,
                    ctxh_days_by_semester TEXT
                )
                """
            )
        )
        migration = _load_migration(MIGRATION_PATH, "sync_students_migration")
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx) as ops:
            migration.op = ops
            migration.upgrade()

        cols = {c["name"] for c in sa.inspect(conn).get_columns("students")}
        assert cols == {
            "student_id",
            "user_id",
            "cohort",
            "major",
            "program",
            "specialization",
            "english_pass",
            "ctxh_days",
        }
    engine.dispose()
