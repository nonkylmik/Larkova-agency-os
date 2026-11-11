"""Environment-based application configuration."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy import URL

# Repository root `.env`, used when running the API directly on a developer machine.
# Inside containers this path does not exist and configuration comes from the
# process environment instead.
_PARENTS = Path(__file__).resolve().parents  # core, app, api, apps, <repo root>
_REPO_ROOT_ENV = _PARENTS[4] / ".env" if len(_PARENTS) > 4 else None

Environment = Literal["development", "test", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]
LogFormat = Literal["console", "json"]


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

    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = "larkova"
    postgres_user: str = "larkova"
    postgres_password: SecretStr

    redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")

    readiness_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def database_url(self) -> URL:
        """SQLAlchemy URL for the async driver. Credentials are escaped correctly."""
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings instance."""
    return Settings()  # type: ignore[call-arg]  # values come from the environment
