"""Fixtures for integration tests against real PostgreSQL and Redis.

The application under test connects as ``larkova_app``. Fixtures that seed or
clean data use the bootstrap administrator, which is a superuser in the local and
CI containers and therefore bypasses RLS. It is never used by application code.
"""

import os
from collections.abc import AsyncIterator, Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.main import create_app

INTEGRATION_ENABLED = os.environ.get("LARKOVA_INTEGRATION_TESTS") == "1"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    skip = pytest.mark.skip(
        reason="set LARKOVA_INTEGRATION_TESTS=1 with PostgreSQL and Redis running"
    )
    for item in items:
        if "tests/integration" in item.nodeid.replace("\\", "/"):
            item.add_marker(pytest.mark.integration)
            if not INTEGRATION_ENABLED:
                item.add_marker(skip)


# Tables truncated between tests (order irrelevant with CASCADE).
_DATA_TABLES = (
    "audit_logs",
    "brand_profiles",
    "client_access_grants",
    "clients",
    "user_setup_tokens",
    "user_sessions",
    "organization_memberships",
    "organizations",
    "users",
)


@pytest.fixture(scope="session")
def live_settings() -> Settings:
    return Settings(app_env="test")  # type: ignore[call-arg]


def admin_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.admin_database_url, poolclass=NullPool, hide_parameters=True
    )


@pytest.fixture(autouse=True)
async def _clean_database(request: pytest.FixtureRequest) -> AsyncIterator[None]:
    """Each integration test starts from empty tenant tables."""
    if INTEGRATION_ENABLED:
        engine = admin_engine(request.getfixturevalue("live_settings"))
        try:
            async with engine.begin() as conn:
                await conn.execute(text(f"TRUNCATE {', '.join(_DATA_TABLES)} CASCADE"))
        finally:
            await engine.dispose()
    yield


@pytest.fixture
def live_app(live_settings: Settings) -> FastAPI:
    return create_app(live_settings)


@pytest.fixture
def live_client(live_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(live_app) as client:
        yield client


@pytest.fixture
async def admin_db(live_settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = admin_engine(live_settings)
    yield engine
    await engine.dispose()
