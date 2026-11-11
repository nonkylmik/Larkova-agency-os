"""Server-side sessions (ADR-004). Only token hashes are stored."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.modules.auth.crypto import hash_token, new_token
from app.modules.auth.models import User, UserSession

TOUCH_INTERVAL = timedelta(seconds=60)


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class IssuedSession:
    token: str  # plaintext: goes into the cookie only, never stored or logged
    session: UserSession


async def create_session(
    db: AsyncSession,
    user: User,
    settings: Settings,
    *,
    ip_address: str | None,
    user_agent: str | None,
    absolute_expires_at: datetime | None = None,
) -> IssuedSession:
    """Create a session. Rotations pass the original absolute expiry so it is never extended."""
    now = utcnow()
    absolute = absolute_expires_at or now + timedelta(hours=settings.session_absolute_hours)
    token = new_token()
    session = UserSession(
        id=uuid.uuid4(),
        user_id=user.id,
        token_hash=hash_token(token),
        csrf_token=new_token(),
        security_stamp=user.security_stamp,
        last_seen_at=now,
        idle_expires_at=min(now + timedelta(minutes=settings.session_idle_minutes), absolute),
        absolute_expires_at=absolute,
        ip_address=ip_address,
        user_agent=user_agent[:256] if user_agent else None,
    )
    db.add(session)
    await db.flush()
    return IssuedSession(token=token, session=session)


async def find_session(db: AsyncSession, token: str) -> tuple[UserSession, User] | None:
    row = (
        await db.execute(
            select(UserSession, User)
            .join(User, User.id == UserSession.user_id)
            .where(UserSession.token_hash == hash_token(token))
        )
    ).one_or_none()
    return (row[0], row[1]) if row else None


def is_expired(session: UserSession, now: datetime) -> bool:
    return now >= session.idle_expires_at or now >= session.absolute_expires_at


def touch(session: UserSession, settings: Settings, now: datetime) -> bool:
    """Extend the idle expiry (never the absolute one), at most once per TOUCH_INTERVAL."""
    if now - session.last_seen_at < TOUCH_INTERVAL:
        return False
    session.last_seen_at = now
    session.idle_expires_at = min(
        now + timedelta(minutes=settings.session_idle_minutes), session.absolute_expires_at
    )
    return True


async def revoke(db: AsyncSession, session: UserSession, reason: str) -> None:
    if session.revoked_at is None:
        session.revoked_at = utcnow()
        session.revoked_reason = reason
        await db.flush()


async def revoke_all(
    db: AsyncSession, user_id: uuid.UUID, reason: str, *, except_id: uuid.UUID | None = None
) -> int:
    statement = (
        update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=utcnow(), revoked_reason=reason)
    )
    if except_id is not None:
        statement = statement.where(UserSession.id != except_id)
    result = await db.execute(statement)
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def set_session_cookie(response: Response, settings: Settings, token: str) -> None:
    # Session cookie (no Max-Age): expiry is enforced server-side.
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="strict",
        path="/",
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=settings.session_cookie_name,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite="strict",
        path="/",
    )
