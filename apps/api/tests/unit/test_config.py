import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import MissingCredentialError, Settings
from app.main import create_app


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {"postgres_app_password": "pw"}
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_app_password_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_APP_PASSWORD", raising=False)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_application_connects_as_least_privileged_role() -> None:
    settings = make_settings(
        postgres_app_password="p@ss:w/rd", postgres_host="db", postgres_port=6543
    )

    url = settings.database_url

    assert url.drivername == "postgresql+asyncpg"
    assert url.username == "larkova_app"
    assert url.password == "p@ss:w/rd"
    assert (url.host, url.port) == ("db", 6543)
    assert "p@ss:w/rd" not in str(url)  # rendered URLs hide the password


def test_migrator_and_admin_urls_require_their_own_passwords() -> None:
    settings = make_settings()

    with pytest.raises(MissingCredentialError):
        _ = settings.migrator_database_url
    with pytest.raises(MissingCredentialError):
        _ = settings.admin_database_url

    full = make_settings(
        postgres_migrator_password="m", postgres_password="a", postgres_user="root"
    )
    assert full.migrator_database_url.username == "larkova_migrator"
    assert full.admin_database_url.username == "root"


def test_secrets_are_not_exposed_in_repr() -> None:
    settings = make_settings(
        postgres_app_password="app-secret",
        postgres_migrator_password="migrator-secret",
        postgres_password="admin-secret",
        redis_url="redis://:redis-secret@cache:6379/0",
    )

    for secret in ("app-secret", "migrator-secret", "admin-secret", "redis-secret"):
        assert secret not in repr(settings)


@pytest.mark.parametrize("env", ["staging", "production"])
def test_insecure_session_cookie_rejected_outside_development(env: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(app_env=env, session_cookie_secure=False)


def test_cookie_name_uses_host_prefix_only_when_secure() -> None:
    assert make_settings(session_cookie_secure=True).session_cookie_name == "__Host-larkova_session"
    assert make_settings(session_cookie_secure=False).session_cookie_name == "larkova_session"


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
    # No lifespan here: production startup would (correctly) require a database.
    client = TestClient(create_app(make_settings(app_env="production")))
    assert client.get("/api/openapi.json").status_code == 404
    assert client.get("/api/docs").status_code == 404


def test_cors_allows_only_configured_origins() -> None:
    app = create_app(make_settings(cors_allowed_origins=["http://localhost:5173"]))
    with TestClient(app) as client:
        allowed = client.get("/api/v1/health", headers={"Origin": "http://localhost:5173"})
        denied = client.get("/api/v1/health", headers={"Origin": "https://evil.example"})

    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "access-control-allow-origin" not in denied.headers
