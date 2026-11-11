import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.main import create_app


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {"postgres_password": "pw"}
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_password_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_database_url_escapes_credentials() -> None:
    settings = make_settings(postgres_password="p@ss:w/rd", postgres_host="db", postgres_port=6543)

    url = settings.database_url

    assert url.drivername == "postgresql+asyncpg"
    assert url.password == "p@ss:w/rd"
    assert url.host == "db"
    assert url.port == 6543
    assert "p@ss:w/rd" not in str(url)  # rendered URLs hide the password


def test_secrets_are_not_exposed_in_repr() -> None:
    settings = make_settings(
        postgres_password="super-secret", redis_url="redis://:redis-secret@cache:6379/0"
    )

    assert "super-secret" not in repr(settings)
    assert "redis-secret" not in repr(settings)


def test_cors_origins_parsed_from_comma_separated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "http://localhost:5173, https://app.example.com")

    settings = make_settings()

    assert settings.cors_allowed_origins == ["http://localhost:5173", "https://app.example.com"]


def test_invalid_environment_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(app_env="prod")


def test_api_docs_available_outside_production() -> None:
    with TestClient(create_app(make_settings(app_env="development"))) as client:
        assert client.get("/api/openapi.json").status_code == 200


def test_api_docs_disabled_in_production() -> None:
    with TestClient(create_app(make_settings(app_env="production"))) as client:
        assert client.get("/api/openapi.json").status_code == 404
        assert client.get("/api/docs").status_code == 404


def test_cors_allows_only_configured_origins() -> None:
    app = create_app(make_settings(cors_allowed_origins=["http://localhost:5173"]))
    with TestClient(app) as client:
        allowed = client.get("/api/v1/health", headers={"Origin": "http://localhost:5173"})
        denied = client.get("/api/v1/health", headers={"Origin": "https://evil.example"})

    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "access-control-allow-origin" not in denied.headers
