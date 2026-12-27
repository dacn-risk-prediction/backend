"""add_ml_jobs_table

Revision ID: f3a9c1e2b4d7
Revises: e9f2a4c71b8d
Create Date: 2026-12-27 00:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "f3a9c1e2b4d7"
down_revision: Union[str, Sequence[str], None] = "e9f2a4c71b8d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_JSON_DICT_TYPE = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _existing_tables() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return set(inspector.get_table_names())


def upgrade() -> None:
    """Create ml_jobs table and indexes including single-active partial unique lock (idempotent)."""
    if "ml_jobs" not in _existing_tables():
        op.create_table(
            "ml_jobs",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("job_type", sa.String(length=32), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("step", sa.String(length=40), nullable=True),
            sa.Column("step_label", sa.String(length=255), nullable=True),
            sa.Column("progress_pct", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
            sa.Column("sync_before_retrain", sa.Boolean(), server_default=sa.text("false"), nullable=False),
            sa.Column("modal_call_id", sa.String(length=128), nullable=True),
            sa.Column("triggered_by", sa.Uuid(), nullable=False),
            sa.Column("metrics_before", _JSON_DICT_TYPE, nullable=True),
            sa.Column("metrics_after", _JSON_DICT_TYPE, nullable=True),
            sa.Column("data_stats", _JSON_DICT_TYPE, nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.ForeignKeyConstraint(["triggered_by"], ["users.id"], ondelete="RESTRICT"),
            sa.PrimaryKeyConstraint("id"),
        )

    # Use IF NOT EXISTS directly because SQLAlchemy's SQLite inspector skips expression indexes.
    op.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_ml_jobs_single_active "
            "ON ml_jobs ((1)) "
            "WHERE status IN ('PENDING', 'RUNNING')"
        )
    )
    op.execute(
        sa.text("CREATE INDEX IF NOT EXISTS ix_ml_jobs_created_at_desc ON ml_jobs (created_at DESC)")
    )
    op.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS ix_ml_jobs_type_status_finished "
            "ON ml_jobs (job_type, status, finished_at DESC)"
        )
    )


def downgrade() -> None:
    """Drop ml_jobs table and its indexes (idempotent)."""
    if "ml_jobs" not in _existing_tables():
        return

    for idx_name in (
        "ix_ml_jobs_type_status_finished",
        "ix_ml_jobs_created_at_desc",
        "uq_ml_jobs_single_active",
    ):
        op.execute(sa.text(f"DROP INDEX IF EXISTS {idx_name}"))
    op.drop_table("ml_jobs")
