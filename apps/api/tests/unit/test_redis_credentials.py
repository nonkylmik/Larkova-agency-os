"""Unit tests: Redis credentials from secret files (ADR-008 D13, S1-D3, S1-D11, S1-D12)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.core.config as config_module
from app.core.config import Settings
from app.core.redis import create_redis_client
from app.core.secrets import SecretFileError, read_secret_file
from app.main import create_app
from tests.conftest import TEST_DB_PASSWORD

# apps/api/tests/unit/<file> on the host; /app/tests/unit/<file> in the container, where the
# repository root (and infrastructure/) is not mounted.
_PARENTS = Path(__file__).resolve().parents
_REPO_ROOT = _PARENTS[4] if len(_PARENTS) > 4 else None
_ACL_TEMPLATE = (
    _REPO_ROOT / "infrastructure" / "docker" / "redis" / "users.acl.template"
    if _REPO_ROOT
    else None
)
# Looks like a credential but is only test data; it must never appear in any error.
_CANARY = "canary-secret-value-0123456789abcdef"


def _write(tmp_path: Path, content: bytes, name: str = "secret") -> Path:
    path = tmp_path / name
    path.write_bytes(content)
    return path


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "app_env": "test",
        "postgres_app_password": TEST_DB_PASSWORD,
        "redis_url": "redis://cache.internal.example:6379/0",
        "readiness_timeout_seconds": 0.5,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg, arg-type]


# --- read_secret_file ------------------------------------------------------------------


@pytest.mark.parametrize("suffix", [b"", b"\n", b"\r\n"])
def test_reads_secret_with_optional_line_ending(tmp_path: Path, suffix: bytes) -> None:
    path = _write(tmp_path, _CANARY.encode() + suffix)
    assert read_secret_file(path, "X").get_secret_value() == _CANARY


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (b"", "empty"),
        (b"\n", "empty"),
        (b"short-0123456789", "shorter than 32"),
        (b"x" * 513, "longer than 512"),
        (b"x" * 600, "too large"),
        (_CANARY.encode() + b" tail", "whitespace"),
        (_CANARY.encode() + b"\n\n", "whitespace"),
        (b"\tindented-" + _CANARY.encode(), "whitespace"),
        (_CANARY.encode() + "é".encode(), "non-printable"),
    ],
)
def test_rejects_malformed_secret_without_revealing_it(
    tmp_path: Path, content: bytes, problem: str
) -> None:
    path = _write(tmp_path, content)
    with pytest.raises(SecretFileError, match=problem) as excinfo:
        read_secret_file(path, "REDIS_RATELIMIT_PASSWORD_FILE")
    message = str(excinfo.value)
    assert message.startswith("REDIS_RATELIMIT_PASSWORD_FILE:")
    assert _CANARY not in message and "canary" not in message
    assert excinfo.value.__cause__ is None


def test_rejects_missing_file_and_directory(tmp_path: Path) -> None:
    with pytest.raises(SecretFileError, match="missing or not a regular file"):
        read_secret_file(tmp_path / "absent", "X")
    with pytest.raises(SecretFileError, match="missing or not a regular file"):
        read_secret_file(tmp_path, "X")


def test_secret_value_is_masked(tmp_path: Path) -> None:
    secret = read_secret_file(_write(tmp_path, _CANARY.encode()), "X")
    assert _CANARY not in repr(secret) and _CANARY not in str(secret)


# --- Settings ----------------------------------------------------------------------------


def test_redis_credentials_absent_by_default() -> None:
    assert _settings().redis_credentials() is None


@pytest.mark.parametrize(
    "overrides",
    [{"redis_username": "ratelimit"}, {"redis_ratelimit_password_file": "secrets/x"}],
)
def test_username_and_password_file_must_be_set_together(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="must be set together"):
        _settings(**overrides)


def test_url_must_not_carry_credentials_when_username_is_set(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="must not contain credentials") as excinfo:
        _settings(
            redis_url=f"redis://:{_CANARY}@cache:6379/0",
            redis_username="ratelimit",
            redis_ratelimit_password_file=tmp_path / "p",
        )
    assert _CANARY not in str(excinfo.value)


def test_absolute_password_file_is_read(tmp_path: Path) -> None:
    path = _write(tmp_path, _CANARY.encode())
    settings = _settings(redis_username="ratelimit", redis_ratelimit_password_file=path)
    credentials = settings.redis_credentials()
    assert credentials is not None
    assert credentials[0] == "ratelimit"
    assert credentials[1].get_secret_value() == _CANARY


def test_relative_password_file_resolves_against_repository_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, _CANARY.encode(), "relative-secret")
    monkeypatch.setattr(config_module, "_REPO_ROOT", tmp_path)
    settings = _settings(
        redis_username="ratelimit", redis_ratelimit_password_file="relative-secret"
    )
    credentials = settings.redis_credentials()
    assert credentials is not None and credentials[1].get_secret_value() == _CANARY


def test_password_file_path_appears_in_settings_but_never_the_password(tmp_path: Path) -> None:
    path = _write(tmp_path, _CANARY.encode())
    settings = _settings(redis_username="ratelimit", redis_ratelimit_password_file=path)
    assert _CANARY not in repr(settings)
    assert _CANARY not in settings.model_dump_json()


# --- Client and start-up -------------------------------------------------------------------


def test_client_authenticates_as_configured_user(tmp_path: Path) -> None:
    path = _write(tmp_path, _CANARY.encode())
    client = create_redis_client(
        _settings(redis_username="ratelimit", redis_ratelimit_password_file=path)
    )
    kwargs = client.connection_pool.connection_kwargs
    assert kwargs["username"] == "ratelimit"
    assert kwargs["password"] == _CANARY
    # No CLIENT SETINFO: the `ratelimit` user is deliberately not granted it.
    assert kwargs["driver_info"] is None


def test_client_without_configured_user_does_not_authenticate() -> None:
    kwargs = create_redis_client(_settings()).connection_pool.connection_kwargs
    assert kwargs.get("username") is None and kwargs.get("password") is None


def test_api_fails_closed_when_password_file_is_missing(tmp_path: Path) -> None:
    settings = _settings(
        redis_username="ratelimit", redis_ratelimit_password_file=tmp_path / "absent"
    )
    with pytest.raises(SecretFileError, match="REDIS_RATELIMIT_PASSWORD_FILE"):  # noqa: SIM117
        with TestClient(create_app(settings)):
            pass


# --- ACL template (exact approved rules, ADR-008 D13, S1-D1, S1-D13) ---------------------

_APPROVED_ACL = [
    "user default off resetpass resetkeys resetchannels -@all",
    "user ratelimit on #@RATELIMIT_PASSWORD_SHA256@ resetkeys ~larkova:* resetchannels -@all"
    " +acl|whoami +ping +mget +incrby +expire +del +multi +exec",
    "user broker on #@BROKER_PASSWORD_SHA256@ resetkeys ~larkova-tasks ~larkova-tasks:*"
    " resetchannels -@all +acl|whoami +select +evalsha +script|load +zadd +hset +hget +hmget"
    " +hexists +hdel +hlen +rpush +lpop +sadd +srem +scard +del",
]


def _acl_lines() -> list[str]:
    if _ACL_TEMPLATE is None or not _ACL_TEMPLATE.is_file():
        pytest.skip("infrastructure/docker/redis is not available (repository root not mounted)")
    return _ACL_TEMPLATE.read_text(encoding="utf-8").splitlines()


def test_acl_template_matches_the_approved_rules_exactly() -> None:
    assert _acl_lines() == _APPROVED_ACL


def test_acl_template_grants_nothing_broad() -> None:
    for line in _acl_lines():
        tokens = line.split()
        assert "-@all" in tokens and "resetkeys" in tokens and "resetchannels" in tokens
        # Every grant is a single command or subcommand, never a category or wildcard.
        assert not [t for t in tokens if t.startswith("+@") or t.startswith("&")]
        assert not {"allkeys", "allchannels", "allcommands", "nopass", "~*", "%R~*", "%W~*"} & set(
            tokens
        )
        assert not {"+keys", "+scan", "+flushall", "+flushdb", "+config", "+acl"} & set(tokens)
        assert not [t for t in tokens if t.startswith(">")], "plaintext password in template"
