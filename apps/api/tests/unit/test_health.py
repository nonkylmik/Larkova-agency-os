from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.system.router import get_readiness_service
from app.modules.system.schemas import DependencyChecks, ReadinessResponse
from tests.conftest import TEST_DB_PASSWORD


class FakeReadinessService:
    def __init__(self, database: str, redis: str, database_security: str = "ok") -> None:
        self._checks = DependencyChecks(
            database=database,  # type: ignore[arg-type]
            database_security=database_security,  # type: ignore[arg-type]
            redis=redis,  # type: ignore[arg-type]
        )

    async def check(self) -> ReadinessResponse:
        ready = {self._checks.database, self._checks.database_security, self._checks.redis} == {
            "ok"
        }
        return ReadinessResponse(status="ready" if ready else "not_ready", checks=self._checks)


def test_health_reports_process_is_up(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_ok_when_all_dependencies_ok(app: FastAPI, client: TestClient) -> None:
    app.dependency_overrides[get_readiness_service] = lambda: FakeReadinessService("ok", "ok")

    response = client.get("/api/v1/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"database": "ok", "database_security": "ok", "redis": "ok"},
    }
    assert response.headers["cache-control"] == "no-store"


def test_readiness_503_when_database_unavailable(app: FastAPI, client: TestClient) -> None:
    app.dependency_overrides[get_readiness_service] = lambda: FakeReadinessService(
        "unavailable", "ok"
    )

    response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"database": "unavailable", "database_security": "ok", "redis": "ok"},
    }


def test_readiness_503_when_redis_unavailable(app: FastAPI, client: TestClient) -> None:
    app.dependency_overrides[get_readiness_service] = lambda: FakeReadinessService(
        "ok", "unavailable"
    )

    response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json()["checks"] == {
        "database": "ok",
        "database_security": "ok",
        "redis": "unavailable",
    }


def test_readiness_503_when_database_security_fails(app: FastAPI, client: TestClient) -> None:
    app.dependency_overrides[get_readiness_service] = lambda: FakeReadinessService(
        "ok", "ok", database_security="unavailable"
    )

    response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json()["checks"]["database_security"] == "unavailable"


def test_readiness_with_unreachable_dependencies_leaks_nothing(client: TestClient) -> None:
    """Real checks against unresolvable hosts: must fail closed and reveal no details."""
    response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {
            "database": "unavailable",
            "database_security": "unavailable",
            "redis": "unavailable",
        },
    }
    for secret_or_detail in (TEST_DB_PASSWORD, "internal.example", "6379", "5432"):
        assert secret_or_detail not in response.text


def test_system_info_returns_public_metadata_only(client: TestClient) -> None:
    response = client.get("/api/v1/system/info")

    assert response.status_code == 200
    assert response.json() == {
        "name": "Larkova Agency OS",
        "version": "0.1.0",
        "api_version": "v1",
        "environment": "test",
    }
    assert TEST_DB_PASSWORD not in response.text
    assert "internal.example" not in response.text
