"""Unit tests: task broker factory and settings (ADR-008, S1-D1, S1-D9, S1-D11, S1-D13)."""

import subprocess
import sys
from pathlib import Path

import dramatiq
import dramatiq.broker
import pytest
from dramatiq.encoder import JSONEncoder, PickleEncoder
from dramatiq.middleware import AsyncIO, Retries, TimeLimit
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import MissingCredentialError, Settings
from app.core.secrets import SecretFileError
from app.main import create_app
from app.workers.broker import (
    TASK_BROKER_NAMESPACE,
    UnsafeEncoderError,
    create_task_broker,
    task_broker_middleware,
)
from tests.conftest import TEST_DB_PASSWORD

_CANARY = "canary-broker-secret-0123456789abcdef"


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "app_env": "test",
        "postgres_app_password": TEST_DB_PASSWORD,
        "postgres_host": "db.internal.example",
        "redis_url": "redis://cache.internal.example:6379/0",
        "task_broker_host": "broker.internal.example",
        "readiness_timeout_seconds": 0.5,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg, arg-type]


@pytest.fixture
def password_file(tmp_path: Path) -> Path:
    path = tmp_path / "redis_broker_password"
    path.write_text(_CANARY, encoding="ascii")
    return path


# --- Settings ---------------------------------------------------------------------------


def test_task_broker_defaults() -> None:
    settings = _settings()
    assert settings.task_broker_port == 6379
    assert settings.task_broker_db == 1  # separate logical DB from the rate limiter (db 0)
    assert settings.task_broker_username == "broker"
    assert settings.task_broker_password_file is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"task_broker_db": 16},
        {"task_broker_db": -1},
        {"task_broker_port": 0},
        {"task_broker_username": ""},
    ],
)
def test_task_broker_settings_are_validated(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _settings(**overrides)


def test_task_timeout_defaults() -> None:
    settings = _settings()
    assert settings.task_max_timeout_seconds == 900  # ADR-009 D15 ceiling
    assert settings.task_hard_time_limit_seconds == 1200  # ADR-009 D15
    assert settings.task_hard_time_limit_ms == 1_200_000


@pytest.mark.parametrize(
    "overrides",
    [
        {"task_max_timeout_seconds": 59},  # below the 60 s default cooperative timeout
        {"task_max_timeout_seconds": 901},  # above ADR-009's 900 s ceiling
        {"task_hard_time_limit_seconds": 3601},
        # The hard limit must exceed every cooperative timeout.
        {"task_max_timeout_seconds": 900, "task_hard_time_limit_seconds": 900},
        {"task_max_timeout_seconds": 120, "task_hard_time_limit_seconds": 61},
    ],
)
def test_task_timeout_settings_are_validated(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _settings(**overrides)


def test_task_timeout_settings_accept_their_bounds() -> None:
    low = _settings(task_max_timeout_seconds=60, task_hard_time_limit_seconds=61)
    assert (low.task_max_timeout_seconds, low.task_hard_time_limit_ms) == (60, 61_000)
    high = _settings(task_max_timeout_seconds=900, task_hard_time_limit_seconds=3600)
    assert high.task_hard_time_limit_ms == 3_600_000


def test_broker_password_file_is_never_read_by_settings(tmp_path: Path) -> None:
    # A missing file is fine until a task broker is actually created.
    settings = _settings(task_broker_password_file=tmp_path / "absent")
    with pytest.raises(SecretFileError, match="TASK_BROKER_PASSWORD_FILE"):
        settings.task_broker_credentials()


def test_task_broker_credentials_require_a_configured_file() -> None:
    with pytest.raises(MissingCredentialError, match="TASK_BROKER_PASSWORD_FILE"):
        _settings().task_broker_credentials()


def test_broker_password_never_appears_in_settings(password_file: Path) -> None:
    settings = _settings(task_broker_password_file=password_file)
    assert _CANARY not in repr(settings) and _CANARY not in settings.model_dump_json()


# --- API boundary (S1-D9): the API never reads broker credentials --------------------


@pytest.mark.parametrize("configured", ["unset", "missing-file"])
def test_api_starts_without_reading_broker_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: str
) -> None:
    def forbidden(self: Settings) -> object:
        raise AssertionError("the API must not read task broker credentials")

    monkeypatch.setattr(Settings, "task_broker_credentials", forbidden)
    overrides = {} if configured == "unset" else {"task_broker_password_file": tmp_path / "x"}
    with TestClient(create_app(_settings(**overrides))) as client:
        assert client.get("/api/v1/health").status_code == 200


def test_importing_the_application_creates_no_global_broker() -> None:
    """In a fresh interpreter: importing the app and the broker module, and building the
    app, never initializes Dramatiq's implicit global broker."""
    code = (
        "import dramatiq.broker, app.workers.broker, app.main; "
        "assert dramatiq.broker.global_broker is None, 'global broker created'"
    )
    result = subprocess.run(  # noqa: S603 - constant code, this interpreter
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr


# --- Factory ----------------------------------------------------------------------------


def test_factory_configuration(password_file: Path) -> None:
    before = dramatiq.broker.global_broker
    broker = create_task_broker(_settings(task_broker_password_file=password_file))

    assert broker.namespace == TASK_BROKER_NAMESPACE == "larkova-tasks"
    assert broker.maintenance_chance == 0  # S1-D13: no KEYS-based maintenance
    # Explicit middleware: Retries with Dramatiq retries disabled (D3), the TimeLimit
    # backstop (Stage 1d) and AsyncIO for async actors (Stage 1c). Nothing else.
    assert [type(m) for m in broker.middleware] == [Retries, TimeLimit, AsyncIO]
    assert broker.middleware[0].max_retries == 0
    time_limit = broker.middleware[1]
    assert time_limit.time_limit == 1_200_000  # milliseconds (ADR-009 D15: 1,200 s)
    assert time_limit.manager.interval == 1.0  # Dramatiq's default 1,000 ms check interval
    assert not time_limit.manager.is_alive()  # started only by after_process_boot
    assert dramatiq.broker.global_broker is before  # never sets the global broker

    kwargs = broker.client.connection_pool.connection_kwargs
    assert kwargs["host"] == "broker.internal.example"
    assert kwargs["port"] == 6379
    assert kwargs["db"] == 1
    assert kwargs["username"] == "broker"
    assert kwargs["password"] == _CANARY
    assert kwargs["driver_info"] is None  # no CLIENT SETINFO (not granted)
    assert kwargs.get("health_check_interval", 0) == 0  # no PING (not granted)
    assert kwargs["socket_timeout"] == kwargs["socket_connect_timeout"] == 5.0


def test_factory_uses_the_configured_hard_time_limit(password_file: Path) -> None:
    broker = create_task_broker(
        _settings(task_broker_password_file=password_file, task_hard_time_limit_seconds=1500)
    )
    assert broker.middleware[1].time_limit == 1_500_000


@pytest.mark.parametrize("value", [0, -1, True])
def test_middleware_refuses_a_non_positive_time_limit(value: int) -> None:
    with pytest.raises(ValueError, match="hard_time_limit_ms"):
        task_broker_middleware(value)


def test_factory_fails_closed_without_credentials(tmp_path: Path) -> None:
    with pytest.raises(MissingCredentialError):
        create_task_broker(_settings())
    with pytest.raises(SecretFileError) as excinfo:
        create_task_broker(_settings(task_broker_password_file=tmp_path / "absent"))
    assert "TASK_BROKER_PASSWORD_FILE" in str(excinfo.value)


def test_factory_refuses_a_non_json_encoder(password_file: Path) -> None:
    assert type(dramatiq.get_encoder()) is JSONEncoder
    dramatiq.set_encoder(PickleEncoder())
    try:
        with pytest.raises(UnsafeEncoderError):
            create_task_broker(_settings(task_broker_password_file=password_file))
    finally:
        dramatiq.set_encoder(JSONEncoder())


def test_dramatiq_is_the_exact_pinned_version() -> None:
    from importlib.metadata import version

    assert version("dramatiq") == "2.2.1"  # D2 condition 2
