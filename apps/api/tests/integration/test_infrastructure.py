"""Integration tests: infrastructure, migrations and database roles (M1 stage 1).

Run with ``LARKOVA_INTEGRATION_TESTS=1 uv run pytest`` against a database that has been
bootstrapped and migrated (``python -m app.database.bootstrap && alembic upgrade head``).
"""

from pathlib import Path
from typing import Annotated

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

import app.main
from app.core.config import Settings
from app.database.security import verify_database_security
from app.database.session import get_db_session
from app.main import create_app

API_ROOT = Path(__file__).resolve().parents[2]


def app_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(settings.database_url, poolclass=NullPool, hide_parameters=True)


def test_readiness_reports_ready_with_live_dependencies(live_client: TestClient) -> None:
    response = live_client.get("/api/v1/health/ready")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "status": "ready",
        "checks": {"database": "ok", "database_security": "ok", "redis": "ok"},
    }


def test_db_session_dependency_executes_queries(live_app: FastAPI) -> None:
    @live_app.get("/api/v1/_test/db")
    async def _db(session: Annotated[AsyncSession, Depends(get_db_session)]) -> dict[str, str]:
        return {"user": str((await session.execute(text("SELECT current_user"))).scalar_one())}

    with TestClient(live_app) as client:
        response = client.get("/api/v1/_test/db")

    assert response.json() == {"user": "larkova_app"}


async def test_migrations_applied_to_head(admin_db: AsyncEngine) -> None:
    head = ScriptDirectory.from_config(Config(str(API_ROOT / "alembic.ini"))).get_current_head()

    async with admin_db.connect() as conn:
        current = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()

    assert current == head


def test_redis_round_trip(live_app: FastAPI) -> None:
    # Uses only commands the `ratelimit` Redis user is granted (ADR-008, D13).
    @live_app.get("/api/v1/_test/redis")
    async def _redis() -> dict[str, str | None]:
        redis = live_app.state.redis
        key = "larkova:test:roundtrip"
        await redis.incr(key)
        await redis.expire(key, 10)
        try:
            return {"value": (await redis.mget([key]))[0]}
        finally:
            await redis.delete(key)

    with TestClient(live_app) as client:
        response = client.get("/api/v1/_test/redis")

    assert response.json() == {"value": "1"}


# --- Database roles (ADR-006 §1, §2) -------------------------------------------


async def test_application_role_passes_security_self_check(live_settings: Settings) -> None:
    engine = app_engine(live_settings)
    try:
        assert await verify_database_security(engine) == []
    finally:
        await engine.dispose()


async def test_roles_cannot_bypass_rls(admin_db: AsyncEngine) -> None:
    async with admin_db.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                    "FROM pg_roles WHERE rolname IN ('larkova_app', 'larkova_migrator')"
                )
            )
        ).all()

    assert {row.rolname for row in rows} == {"larkova_app", "larkova_migrator"}
    for row in rows:
        assert not (row.rolsuper or row.rolbypassrls or row.rolcreaterole or row.rolcreatedb)


async def test_migrator_owns_every_application_table(admin_db: AsyncEngine) -> None:
    async with admin_db.connect() as conn:
        owners = (
            (
                await conn.execute(
                    text("SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname = 'public'")
                )
            )
            .scalars()
            .all()
        )

    assert owners == ["larkova_migrator"]


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_logs SET action = 'tampered'",
        "DELETE FROM audit_logs",
        "TRUNCATE audit_logs",
        "TRUNCATE clients",
        "CREATE TABLE public.intruder (id int)",
        "ALTER TABLE clients ADD COLUMN intruder int",
        "DROP TABLE brand_profiles",
    ],
)
async def test_application_role_is_least_privileged(
    live_settings: Settings, statement: str
) -> None:
    """ADR-006 test #14 (audit immutability) plus no DDL / TRUNCATE for the app role."""
    engine = app_engine(live_settings)
    try:
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError, match=r"permission denied|must be owner"):
                await conn.execute(text(statement))
    finally:
        await engine.dispose()


async def test_security_check_flags_superuser_connection(live_settings: Settings) -> None:
    """ADR-006 test #12: a privileged connection is detected."""
    engine = create_async_engine(live_settings.admin_database_url, poolclass=NullPool)
    try:
        problems = await verify_database_security(engine)
    finally:
        await engine.dispose()

    assert "connected role is a superuser" in problems


def test_production_startup_refused_on_privileged_role(
    live_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-006 §2: staging/production refuse to start on a role that can bypass RLS."""
    admin_url = live_settings.admin_database_url
    monkeypatch.setattr(
        app.main,
        "create_engine",
        lambda _settings: create_async_engine(admin_url, poolclass=NullPool),
    )
    production = live_settings.model_copy(
        update={"app_env": "production", "session_cookie_secure": True}
    )

    with (
        pytest.raises(RuntimeError, match="Database security check failed"),
        TestClient(create_app(production)),
    ):
        pass
