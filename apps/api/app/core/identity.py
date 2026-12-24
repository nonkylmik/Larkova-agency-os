"""Execution identity (ADR-003 §4).

Every operation runs under exactly one explicit ``ExecutionContext``. It is created
at the entry point (request dependency, CLI command, job start) and passed down;
it is never inherited from a pooled connection or a previous request or job.
"""

import uuid
from dataclasses import dataclass, replace
from typing import Literal

PrincipalKind = Literal["user", "system", "agent"]


class MissingExecutionContextError(RuntimeError):
    """An operation was attempted without an explicit identity (ADR-003 principle A)."""


@dataclass(frozen=True, slots=True)
class Principal:
    kind: PrincipalKind
    # user id (kind=user), registered job name (kind=system) or agent run id (kind=agent)
    id: str
    organization_id: uuid.UUID | None
    on_behalf_of_user_id: uuid.UUID | None = None

    def __post_init__(self) -> None:
        if not self.id:
            raise MissingExecutionContextError("A principal must have an explicit id")
        if self.kind == "user" and self.on_behalf_of_user_id is not None:
            raise ValueError("User principals act for themselves")
        if self.kind == "agent" and self.on_behalf_of_user_id is None:
            raise MissingExecutionContextError("Agent principals must act on behalf of a user")

    @classmethod
    def user(cls, user_id: uuid.UUID, organization_id: uuid.UUID | None) -> "Principal":
        return cls(kind="user", id=str(user_id), organization_id=organization_id)

    @classmethod
    def system(
        cls,
        job_name: str,
        organization_id: uuid.UUID | None,
        on_behalf_of_user_id: uuid.UUID | None = None,
    ) -> "Principal":
        return cls(
            kind="system",
            id=job_name,
            organization_id=organization_id,
            on_behalf_of_user_id=on_behalf_of_user_id,
        )

    @property
    def acting_user_id(self) -> uuid.UUID | None:
        """The human whose authority this operation exercises."""
        return uuid.UUID(self.id) if self.kind == "user" else self.on_behalf_of_user_id


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    principal: Principal
    client_id: uuid.UUID | None = None
    request_id: str | None = None

    def with_client(self, client_id: uuid.UUID) -> "ExecutionContext":
        return replace(self, client_id=client_id)

    def with_organization(self, organization_id: uuid.UUID | None) -> "ExecutionContext":
        return replace(self, principal=replace(self.principal, organization_id=organization_id))
