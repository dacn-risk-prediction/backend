import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.models.refresh_token import RefreshToken


def _ensure_utc(dt: datetime) -> datetime:
    """Normalize naive SQLite timestamps to timezone-aware UTC for safe comparison."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


class RefreshTokenRepository:
    """Repository managing stateful refresh token lifecycle, rotation, and family revocation."""

    def get_by_jti(self, db: Session, jti: uuid.UUID) -> RefreshToken | None:
        """Fetch refresh token record by JWT ID (primary key)."""
        statement = select(RefreshToken).where(RefreshToken.jti == jti)
        return db.scalar(statement)

    def create(
        self,
        db: Session,
        *,
        jti: uuid.UUID,
        family_id: uuid.UUID,
        user_id: uuid.UUID,
        token_hash: str,
        expires_at: datetime,
        user_agent: str | None = None,
        ip_address: str | None = None,
        now: datetime | None = None,
    ) -> RefreshToken:
        """Persist a newly issued refresh token record and prune expired tokens for the user."""
        current_time = _ensure_utc(now or datetime.now(timezone.utc))
        # Prune already-expired tokens for this user to prevent unbounded table growth
        # (non-expired revoked tokens are retained until expires_at for reuse detection)
        db.execute(
            delete(RefreshToken).where(
                RefreshToken.user_id == user_id,
                RefreshToken.expires_at < current_time,
            )
        )
        record = RefreshToken(
            jti=jti,
            family_id=family_id,
            user_id=user_id,
            token_hash=token_hash,
            created_at=current_time,
            expires_at=_ensure_utc(expires_at),
            user_agent=user_agent[:255] if user_agent else None,
            ip_address=ip_address[:64] if ip_address else None,
        )
        db.add(record)
        db.commit()
        db.refresh(record)
        return record

    def rotate(
        self,
        db: Session,
        *,
        current_token: RefreshToken,
        new_jti: uuid.UUID,
        new_token_hash: str,
        new_expires_at: datetime,
        user_agent: str | None = None,
        ip_address: str | None = None,
        now: datetime | None = None,
    ) -> RefreshToken | None:
        """Atomically consume current_token and create its successor within the same family.

        Returns None if current_token was already revoked or replaced concurrently (reuse detected).
        """
        current_time = _ensure_utc(now or datetime.now(timezone.utc))
        result = db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.jti == current_token.jti,
                RefreshToken.revoked_at.is_(None),
                RefreshToken.replaced_by_jti.is_(None),
            )
            .values(
                revoked_at=current_time,
                replaced_by_jti=new_jti,
            )
        )
        if result.rowcount != 1:
            db.rollback()
            return None

        successor = RefreshToken(
            jti=new_jti,
            family_id=current_token.family_id,
            user_id=current_token.user_id,
            token_hash=new_token_hash,
            created_at=current_time,
            expires_at=_ensure_utc(new_expires_at),
            user_agent=user_agent[:255] if user_agent else None,
            ip_address=ip_address[:64] if ip_address else None,
        )
        db.add(successor)
        db.commit()
        db.refresh(successor)
        return successor

    def revoke_family(
        self,
        db: Session,
        family_id: uuid.UUID,
        *,
        now: datetime | None = None,
    ) -> int:
        """Revoke all active refresh tokens belonging to a login session family."""
        current_time = _ensure_utc(now or datetime.now(timezone.utc))
        result = db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.family_id == family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=current_time)
        )
        db.commit()
        return int(result.rowcount or 0)

    def revoke_all_for_user(
        self,
        db: Session,
        user_id: uuid.UUID,
        *,
        now: datetime | None = None,
    ) -> int:
        """Revoke every active refresh token session for a user across all devices."""
        current_time = _ensure_utc(now or datetime.now(timezone.utc))
        result = db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=current_time)
        )
        db.commit()
        return int(result.rowcount or 0)


refresh_token_repo = RefreshTokenRepository()
