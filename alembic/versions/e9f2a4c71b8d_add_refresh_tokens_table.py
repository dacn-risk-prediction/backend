"""add_refresh_tokens_table

Revision ID: e9f2a4c71b8d
Revises: d4e7f1a29b3c
Create Date: 2026-12-05 19:35:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e9f2a4c71b8d'
down_revision: Union[str, Sequence[str], None] = 'd4e7f1a29b3c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _existing_tables() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return set(inspector.get_table_names())


def _existing_indexes(table_name: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {idx["name"] for idx in inspector.get_indexes(table_name)}


def upgrade() -> None:
    """Create refresh_tokens table for stateful HttpOnly cookie rotation & revocation (idempotent)."""
    if 'refresh_tokens' not in _existing_tables():
        op.create_table(
            'refresh_tokens',
            sa.Column('jti', sa.Uuid(), nullable=False),
            sa.Column('family_id', sa.Uuid(), nullable=False),
            sa.Column('user_id', sa.Uuid(), nullable=False),
            sa.Column('token_hash', sa.String(length=64), nullable=False),
            sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('replaced_by_jti', sa.Uuid(), nullable=True),
            sa.Column('user_agent', sa.String(length=255), nullable=True),
            sa.Column('ip_address', sa.String(length=64), nullable=True),
            sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('jti'),
        )

    existing_indexes = _existing_indexes('refresh_tokens')
    if op.f('ix_refresh_tokens_family_id') not in existing_indexes:
        op.create_index(op.f('ix_refresh_tokens_family_id'), 'refresh_tokens', ['family_id'], unique=False)
    if op.f('ix_refresh_tokens_user_id') not in existing_indexes:
        op.create_index(op.f('ix_refresh_tokens_user_id'), 'refresh_tokens', ['user_id'], unique=False)
    if op.f('ix_refresh_tokens_token_hash') not in existing_indexes:
        op.create_index(op.f('ix_refresh_tokens_token_hash'), 'refresh_tokens', ['token_hash'], unique=True)
    if op.f('ix_refresh_tokens_expires_at') not in existing_indexes:
        op.create_index(op.f('ix_refresh_tokens_expires_at'), 'refresh_tokens', ['expires_at'], unique=False)


def downgrade() -> None:
    """Drop refresh_tokens table and its indexes (idempotent)."""
    if 'refresh_tokens' not in _existing_tables():
        return

    existing_indexes = _existing_indexes('refresh_tokens')
    for idx_name in (
        op.f('ix_refresh_tokens_expires_at'),
        op.f('ix_refresh_tokens_token_hash'),
        op.f('ix_refresh_tokens_user_id'),
        op.f('ix_refresh_tokens_family_id'),
    ):
        if idx_name in existing_indexes:
            op.drop_index(idx_name, table_name='refresh_tokens')
    op.drop_table('refresh_tokens')
