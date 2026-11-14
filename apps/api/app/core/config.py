"""Environment-based application configuration."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy import URL

from app.core.secrets import read_secret_file

# Repository root `.env`, used when running the API directly on a developer machine.
# Inside containers this path does not exist and configuration comes from the
# process environment instead.
_PARENTS = Path(__file__).resolve().parents  # core, app, api, apps, <repo root>
_REPO_ROOT = _PARENTS[4] if len(_PARENTS) > 4 else None
_REPO_ROOT_ENV = _REPO_ROOT / ".env" if _REPO_ROOT is not None else None

Environment = Literal["development", "test", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]
LogFormat = Literal["console", "json"]

# Fixed database role names (ADR-006). Only their passwords are configuration.
APP_DB_ROLE = "larkova_app"
MIGRATOR_DB_ROLE = "larkova_migrator"
# Non-login role that owns narrowly scoped SECURITY DEFINER helpers used by RLS policies
# (ADR-006 Amendment 2). It cannot log in and has no BYPASSRLS.
RLS_READER_DB_ROLE = "larkova_rls_reader"

# Dramatiq TimeLimit default (ADR-009 D15: 1,200 s).
DEFAULT_TASK_HARD_TIME_LIMIT_SECONDS = 1200


class MissingCredentialError(RuntimeError):
    """A component needed credentials that this process was not given."""


def _resolve_repo_path(path: Path) -> Path:
    """Relative secret-file paths are resolved against the repository root (where `.env` is)."""
    if not path.is_absolute() and _REPO_ROOT is not None:
        return _REPO_ROOT / path
    return path


class Settings(BaseSettings):
    """Application settings, loaded from environment variables (case-insensitive)."""

    model_config = SettingsConfigDict(
        env_file=_REPO_ROOT_ENV,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Environment = "development"
    log_level: LogLevel = "INFO"
    log_format: LogFormat = "console"
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # --- Browser-facing security (ADR-004) -----------------------------------
    # Origins allowed to send state-changing requests (Origin/Referer validation).
    app_allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://127.0.0.1:5173", "http://localhost:5173"]
    )
    # Public URL of the web app, used to build one-time setup links.
    app_public_url: str = "http://127.0.0.1:5173"
    session_cookie_secure: bool = True
    session_idle_minutes: int = Field(default=30, ge=1, le=24 * 60)
    session_absolute_hours: int = Field(default=12, ge=1, le=7 * 24)
    login_max_failures_per_account: int = Field(default=5, ge=1)
    login_max_failures_per_ip: int = Field(default=20, ge=1)
    login_failure_window_minutes: int = Field(default=15, ge=1)

    # --- PostgreSQL (ADR-006 roles) --------------------------------------------
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = "larkova"
    # Bootstrap administrator: used only by `app.database.bootstrap` and test fixtures.
    postgres_user: str = "larkova"
    postgres_password: SecretStr | None = None
    # Migration role (owns the schema) and application role (owns nothing).
    postgres_migrator_password: SecretStr | None = None
    postgres_app_password: SecretStr

    # --- Redis (ADR-008, D13) ----------------------------------------------------
    # The URL stays credential-free: the access-control user and the password file are
    # separate settings, and the password is read only from that file (S1-D3, S1-D11).
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    redis_username: str | None = Field(default=None, min_length=1)
    # Relative paths are resolved against the repository root (where `.env` lives).
    redis_ratelimit_password_file: Path | None = None

    # --- Task broker (ADR-008: Dramatiq on Redis, user `broker`) -------------------
    # Non-secret connection settings plus the path of the password file. The file is
    # read only when a task broker is created (app.workers.broker); the API never does
    # so and never receives this credential before Stage 3 (S1-D9).
    task_broker_host: str = "127.0.0.1"
    task_broker_port: int = Field(default=6379, ge=1, le=65535)
    # Separate logical database from the rate limiter: organization only, not a
    # security boundary (the ACL users are).
    task_broker_db: int = Field(default=1, ge=0, le=15)
    task_broker_username: str = Field(default="broker", min_length=1)
    task_broker_password_file: Path | None = None

    # --- Worker (ADR-008, ADR-009, D16, D30) ----------------------------------------
    # Concurrent actors per worker process; the worker's database pool is twice this
    # (ADR-009). Both timeouts are applied per connection on the worker engine, never on
    # the shared `larkova_app` role (D16). ADR-009's 5 s statement timeout is a ceiling
    # (it can be lowered, never raised); the idle-in-transaction bound may not exceed the
    # 10 s unit-of-work maximum.
    worker_threads: int = Field(default=2, ge=1, le=16)
    worker_statement_timeout_ms: int = Field(default=5000, ge=100, le=5000)
    worker_idle_in_transaction_timeout_ms: int = Field(default=10000, ge=100, le=10000)

    # --- Task timeouts (ADR-009 D15, ADR-008 C1) -------------------------------------
    # Upper bound for any cooperative timeout (app.workers.timeouts). ADR-009's 900 s is
    # a ceiling; the minimum of 60 s keeps the 60 s default cooperative timeout valid.
    task_max_timeout_seconds: int = Field(default=900, ge=60, le=900)
    # Dramatiq TimeLimit: a best-effort backstop only, never a correctness guarantee
    # (ADR-009 §7). It must be longer than any cooperative timeout.
    task_hard_time_limit_seconds: int = Field(
        default=DEFAULT_TASK_HARD_TIME_LIMIT_SECONDS, ge=61, le=3600
    )

    readiness_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    @field_validator("cors_allowed_origins", "app_allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("app_public_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @model_validator(mode="after")
    def _secure_cookies_outside_development(self) -> "Settings":
        if not self.session_cookie_secure and self.app_env not in ("development", "test"):
            raise ValueError("SESSION_COOKIE_SECURE=false is only allowed in development and test")
        return self

    @model_validator(mode="after")
    def _redis_credentials_are_complete(self) -> "Settings":
        if (self.redis_username is None) != (self.redis_ratelimit_password_file is None):
            raise ValueError(
                "REDIS_USERNAME and REDIS_RATELIMIT_PASSWORD_FILE must be set together"
            )
        if self.redis_username is not None:
            parsed = urlsplit(self.redis_url.get_secret_value())
            if parsed.username or parsed.password:
                raise ValueError(
                    "REDIS_URL must not contain credentials when REDIS_USERNAME is set"
                )
        return self

    @model_validator(mode="after")
    def _hard_time_limit_exceeds_cooperative_timeouts(self) -> "Settings":
        if self.task_hard_time_limit_seconds <= self.task_max_timeout_seconds:
            raise ValueError(
                "TASK_HARD_TIME_LIMIT_SECONDS must be greater than TASK_MAX_TIMEOUT_SECONDS"
            )
        return self

    @property
    def task_hard_time_limit_ms(self) -> int:
        """The TimeLimit value in milliseconds, the unit Dramatiq expects."""
        return self.task_hard_time_limit_seconds * 1000

    def redis_credentials(self) -> tuple[str, SecretStr] | None:
        """The rate limiter's Redis username and password, read from its secret file.

        Fails closed with ``SecretFileError`` (no secret contents in the message).
        Returns None only when no Redis user is configured at all.
        """
        if self.redis_username is None or self.redis_ratelimit_password_file is None:
            return None
        return self.redis_username, read_secret_file(
            _resolve_repo_path(self.redis_ratelimit_password_file), "REDIS_RATELIMIT_PASSWORD_FILE"
        )

    def task_broker_credentials(self) -> tuple[str, SecretStr]:
        """The task broker's Redis username and password, read from its secret file.

        Called only by ``app.workers.broker.create_task_broker``; nothing in API start-up
        calls it (S1-D9). Fails closed: ``MissingCredentialError`` when no file is
        configured, ``SecretFileError`` when it is unusable (never its contents).
        """
        if self.task_broker_password_file is None:
            raise MissingCredentialError("TASK_BROKER_PASSWORD_FILE is not configured")
        return self.task_broker_username, read_secret_file(
            _resolve_repo_path(self.task_broker_password_file), "TASK_BROKER_PASSWORD_FILE"
        )

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def enforce_strict_startup(self) -> bool:
        return self.app_env in ("staging", "production")

    @property
    def session_cookie_name(self) -> str:
        # The __Host- prefix requires Secure, Path=/ and no Domain attribute.
        return "__Host-larkova_session" if self.session_cookie_secure else "larkova_session"

    def _url(self, username: str, password: SecretStr | None, purpose: str) -> URL:
        if password is None:
            raise MissingCredentialError(f"No database password configured for the {purpose} role")
        return URL.create(
            drivername="postgresql+asyncpg",
            username=username,
            password=password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

    @property
    def database_url(self) -> URL:
        """Application connection (role `larkova_app`)."""
        return self._url(APP_DB_ROLE, self.postgres_app_password, "application")

    @property
    def migrator_database_url(self) -> URL:
        """Migration connection (role `larkova_migrator`)."""
        return self._url(MIGRATOR_DB_ROLE, self.postgres_migrator_password, "migration")

    @property
    def admin_database_url(self) -> URL:
        """Bootstrap administrator connection. Never used by the running application."""
        return self._url(self.postgres_user, self.postgres_password, "bootstrap admin")


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings instance."""
    return Settings()  # type: ignore[call-arg]  # values come from the environment
