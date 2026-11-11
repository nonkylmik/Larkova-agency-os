from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app

TEST_DB_PASSWORD = "unit-test-password-not-a-secret"


@pytest.fixture
def settings() -> Settings:
    """Settings for unit tests. Nothing is read from the environment or `.env`."""
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="test",
        postgres_app_password=TEST_DB_PASSWORD,
        postgres_host="db.internal.example",
        redis_url="redis://cache.internal.example:6379/0",
        readiness_timeout_seconds=0.5,
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client
