"""One-time setup links (ADR-004).

The plaintext token exists only in the link handed to the user; the database stores
its SHA-256 hash. The token travels in the URL fragment, never in a path or query.
"""

import uuid
from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.modules.auth.crypto import hash_token, new_token
from app.modules.auth.models import UserSetupToken
from app.modules.auth.sessions import utcnow

SETUP_LINK_LIFETIME = timedelta(hours=24)


async def invalidate_open_tokens(db: AsyncSession, user_id: uuid.UUID) -> None:
    await db.execute(
        update(UserSetupToken)
        .where(
            UserSetupToken.user_id == user_id,
            UserSetupToken.used_at.is_(None),
            UserSetupToken.invalidated_at.is_(None),
        )
        .values(invalidated_at=utcnow())
    )


async def issue_setup_link(
    db: AsyncSession,
    user_id: uuid.UUID,
    settings: Settings,
    *,
    created_by_user_id: uuid.UUID | None,
) -> str:
    """Supersede any open link for the user and return a new one (shown once, never logged)."""
    await invalidate_open_tokens(db, user_id)
    token = new_token()
    now = utcnow()
    db.add(
        UserSetupToken(
            user_id=user_id,
            token_hash=hash_token(token),
            created_by_user_id=created_by_user_id,
            expires_at=now + SETUP_LINK_LIFETIME,
        )
    )
    await db.flush()
    return f"{settings.app_public_url}/setup#token={token}"


async def consume_setup_token(db: AsyncSession, token: str) -> uuid.UUID | None:
    """Atomically mark a valid token used and return its user, or None.

    The conditional UPDATE takes a row lock, so concurrent submissions of the same
    token succeed at most once. Runs inside the caller's transaction: if anything
    later fails, the rollback leaves the token unused.
    """
    now = utcnow()
    result = await db.execute(
        update(UserSetupToken)
        .where(
            UserSetupToken.token_hash == hash_token(token),
            UserSetupToken.used_at.is_(None),
            UserSetupToken.invalidated_at.is_(None),
            UserSetupToken.expires_at > now,
        )
        .values(used_at=now)
        .returning(UserSetupToken.user_id)
    )
    return result.scalar_one_or_none()
