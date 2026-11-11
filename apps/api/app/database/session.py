"""Async engine and session management."""

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


def create_engine(settings: Settings) -> AsyncEngine:
    """Create the application's async engine. No connection is opened until first use."""
    return create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        # Never include bound values (credentials, personal data) in error messages.
        hide_parameters=True,
        pool_size=5,
        max_overflow=10,
        connect_args={"timeout": settings.readiness_timeout_seconds},
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding a session that is rolled back on error and always closed.

    Services commit explicitly; nothing is committed implicitly.
    """
    session_factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
