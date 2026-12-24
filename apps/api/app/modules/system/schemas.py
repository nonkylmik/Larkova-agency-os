"""Response schemas for the system module."""

from typing import Literal

from pydantic import BaseModel

CheckStatus = Literal["ok", "unavailable"]


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


class DependencyChecks(BaseModel):
    database: CheckStatus
    # The connected database role cannot bypass row-level security (ADR-006).
    database_security: CheckStatus
    redis: CheckStatus


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: DependencyChecks


class SystemInfoResponse(BaseModel):
    name: str
    version: str
    api_version: str
    environment: str
