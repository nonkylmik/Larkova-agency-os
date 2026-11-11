"""Integration tests against real PostgreSQL and Redis.

Run with ``LARKOVA_INTEGRATION_TESTS=1 uv run pytest -m integration`` after
``alembic upgrade head``. Connection settings come from the environment / `.env`.
"""

import os
from collections.abc import Iterator
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.database.session import get_db_session
from app.main import create_app

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("LARKOVA_INTEGRATION_TESTS") != "1",
        reason="set LARKOVA_INTEGRATION_TESTS=1 with PostgreSQL and Redis running",
    ),
]


@pytest.fixture
def live_app() -> FastAPI:
    return create_app(Settings())  # type: ignore[call-arg]


@pytest.fixture
def live_client(live_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(live_app) as client:
        yield client


def test_readiness_reports_ready_with_live_dependencies(live_client: TestClient) -> None:
    response = live_client.get("/api/v1/health/ready")

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "ready", "checks": {"database": "ok", "redis": "ok"}}


def test_db_session_dependency_executes_queries(live_app: FastAPI) -> None:
    @live_app.get("/api/v1/_test/db")
    async def _db(session: Annotated[AsyncSession, Depends(get_db_session)]) -> dict[str, int]:
        return {"value": (await session.execute(text("SELECT 41 + 1"))).scalar_one()}

    with TestClient(live_app) as client:
        response = client.get("/api/v1/_test/db")

    assert response.json() == {"value": 42}


def test_migrations_applied_to_head(live_app: FastAPI) -> None:
    @live_app.get("/api/v1/_test/revision")
    async def _revision(session: Annotated[AsyncSession, Depends(get_db_session)]) -> dict:
        result = await session.execute(text("SELECT version_num FROM alembic_version"))
        return {"revision": result.scalar_one()}

    with TestClient(live_app) as client:
        response = client.get("/api/v1/_test/revision")

    assert response.json() == {"revision": "0001"}


def test_redis_round_trip(live_app: FastAPI) -> None:
    @live_app.get("/api/v1/_test/redis")
    async def _redis() -> dict[str, str | None]:
        redis = live_app.state.redis
        await redis.set("larkova:test:roundtrip", "ok", ex=10)
        return {"value": await redis.get("larkova:test:roundtrip")}

    with TestClient(live_app) as client:
        response = client.get("/api/v1/_test/redis")

    assert response.json() == {"value": "ok"}
