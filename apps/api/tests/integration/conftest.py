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
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings
from app.core.redis import create_redis_client
from app.database.bootstrap import bootstrap
from app.main import create_app
from app.modules.auth.rate_limit import AttemptLimiter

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
        # Rate-limit counters are deleted by exact key name: the `ratelimit` Redis user is
        # deliberately not granted SCAN or KEYS (ADR-008, D13).
        redis = create_redis_client(request.getfixturevalue("live_settings"))
        try:
            await redis.delete(*_TOUCHED_REDIS_KEYS, *_TEST_CLIENT_IP_KEYS)
        finally:
            await redis.aclose()
    yield


# TestClient requests come from the host "testclient", so these per-IP keys are fixed.
_TEST_CLIENT_IP_KEYS = tuple(
    f"larkova:{scope}:ip:testclient" for scope in ("login", "setup", "password")
)
# Every key the real AttemptLimiter builds during this session.
_TOUCHED_REDIS_KEYS: set[str] = set()


@pytest.fixture(autouse=True)
def _record_rate_limit_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Record the rate-limit keys each test touches so the next test can delete them."""
    if not INTEGRATION_ENABLED:
        return
    original = AttemptLimiter._keys

    def recording(
        self: AttemptLimiter, account_key: str | None, ip: str | None
    ) -> list[tuple[str, int]]:
        keys = original(self, account_key, ip)
        _TOUCHED_REDIS_KEYS.update(key for key, _ in keys)
        return keys

    monkeypatch.setattr(AttemptLimiter, "_keys", recording)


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


# --- Test-only harness schema (S1-D4) ------------------------------------------------------
# Marker table for test-only actors. It exists only in "<POSTGRES_DB>_test", only for the
# session that requests it, is created by the bootstrap administrator (not a migration and
# not in `public`), and gives `larkova_app` exactly USAGE on the schema plus SELECT/INSERT
# on the table.
HARNESS_SCHEMA = "test_harness"
HARNESS_MARKERS = f"{HARNESS_SCHEMA}.markers"

_HARNESS_DDL = (
    f"DROP SCHEMA IF EXISTS {HARNESS_SCHEMA} CASCADE",
    f"CREATE SCHEMA {HARNESS_SCHEMA}",
    f"CREATE TABLE {HARNESS_MARKERS} ("
    " id uuid PRIMARY KEY DEFAULT gen_random_uuid(),"
    " label text NOT NULL,"
    " created_at timestamptz NOT NULL DEFAULT clock_timestamp())",
    f"GRANT USAGE ON SCHEMA {HARNESS_SCHEMA} TO larkova_app",
    f"GRANT SELECT, INSERT ON {HARNESS_MARKERS} TO larkova_app",
)


async def _run_admin_statements(settings: Settings, statements: tuple[str, ...]) -> None:
    engine = admin_engine(settings)
    try:
        async with engine.begin() as conn:
            for statement in statements:
                await conn.execute(text(statement))
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def harness_schema(live_settings: Settings) -> Iterator[str]:
    assert live_settings.postgres_db.endswith("_test"), "harness schema only in the test DB"
    asyncio.run(_run_admin_statements(live_settings, _HARNESS_DDL))
    try:
        yield HARNESS_MARKERS
    finally:
        asyncio.run(
            _run_admin_statements(
                live_settings, (f"DROP SCHEMA IF EXISTS {HARNESS_SCHEMA} CASCADE",)
            )
        )
