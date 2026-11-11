"""Fixtures for integration tests against real PostgreSQL and Redis.

The application under test connects as ``larkova_app``. Fixtures that seed or
clean data use the bootstrap administrator, which is a superuser in the local and
CI containers and therefore bypasses RLS. It is never used by application code.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings
from app.database.bootstrap import bootstrap
from app.main import create_app

API_ROOT = Path(__file__).resolve().parents[2]

INTEGRATION_ENABLED = os.environ.get("LARKOVA_INTEGRATION_TESTS") == "1"

# Integration tests TRUNCATE tables, so they never run against a development database:
# they always use "<POSTGRES_DB>_test", which is created, bootstrapped and migrated on demand.
if INTEGRATION_ENABLED:
    _base_db = Settings(app_env="test").postgres_db  # type: ignore[call-arg]
    if not _base_db.endswith("_test"):
        os.environ["POSTGRES_DB"] = f"{_base_db}_test"
    get_settings.cache_clear()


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
    "platform_bootstrap",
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
    settings = Settings(app_env="test")  # type: ignore[call-arg]
    assert settings.postgres_db.endswith("_test"), "refusing to test against a non-test database"
    return settings


async def _ensure_test_database(settings: Settings) -> None:
    maintenance = create_async_engine(
        settings.admin_database_url.set(database="postgres"),
        poolclass=NullPool,
        isolation_level="AUTOCOMMIT",
    )
    try:
        async with maintenance.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = CAST(:d AS text)"),
                {"d": settings.postgres_db},
            )
            if not exists:
                quoted = await conn.scalar(
                    text("SELECT quote_ident(CAST(:d AS text))"), {"d": settings.postgres_db}
                )
                await conn.execute(text(f"CREATE DATABASE {quoted}"))
    finally:
        await maintenance.dispose()
    await bootstrap(settings)


@pytest.fixture(scope="session", autouse=True)
def _prepare_test_database() -> None:
    """Create, bootstrap and migrate the dedicated test database once per run."""
    if not INTEGRATION_ENABLED:
        return
    settings = get_settings()
    assert settings.postgres_db.endswith("_test"), "refusing to test against a non-test database"
    asyncio.run(_ensure_test_database(settings))
    command.upgrade(AlembicConfig(str(API_ROOT / "alembic.ini")), "head")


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
        redis = Redis.from_url(
            request.getfixturevalue("live_settings").redis_url.get_secret_value()
        )
        try:
            keys = [key async for key in redis.scan_iter("larkova:*")]
            if keys:
                await redis.delete(*keys)
        finally:
            await redis.aclose()
    yield


@pytest.fixture
def live_app(live_settings: Settings) -> FastAPI:
    return create_app(live_settings)


ORIGIN = "http://127.0.0.1:5173"


@pytest.fixture
def live_client(live_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(live_app, headers={"Origin": ORIGIN}) as client:
        yield client


@pytest.fixture
async def admin_db(live_settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = admin_engine(live_settings)
    yield engine
    await engine.dispose()
