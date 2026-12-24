"""Audit writer (ADR-005).

- ``record``: in the caller's transaction (mutations: no change without its audit row).
- ``record_independent``: in its own transaction (denials and failed logins, whose
  request transaction is rolled back).

Metadata is restricted to the keys listed per action; secrets never belong in it.
"""

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.identity import ExecutionContext
from app.core.logging import request_id_var
from app.database.context import bind_context
from app.modules.audit.models import AuditLog

logger = logging.getLogger(__name__)

Outcome = Literal["success", "denied", "failure"]
AccessBasis = Literal["grant", "owner", "directory"]

# Allowed metadata keys per action. Anything else is a programming error.
ALLOWED_METADATA: dict[str, frozenset[str]] = {
    "auth.login": frozenset({"reason", "email_fingerprint"}),
    "auth.setup": frozenset({"reason"}),
    "auth.password_change": frozenset({"reason"}),
    "session.rotated": frozenset({"reason"}),
    "session.revoked": frozenset({"reason", "count"}),
    "membership.role_change": frozenset({"from_role", "to_role"}),
    "client_access.grant": frozenset({"role", "previous_role"}),
    "client.access": frozenset({"method", "reason"}),
    "client.update": frozenset({"fields"}),
    "brand_profile.update": frozenset({"fields", "version"}),
}


@dataclass(frozen=True)
class AuditEvent:
    action: str
    outcome: Outcome
    actor_kind: Literal["user", "system", "agent", "unauthenticated"]
    actor_id: str | None = None
    organization_id: uuid.UUID | None = None
    client_id: uuid.UUID | None = None
    on_behalf_of_user_id: uuid.UUID | None = None
    resource: str | None = None
    target_id: str | None = None
    access_basis: AccessBasis | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def for_context(
        cls, context: ExecutionContext, action: str, outcome: Outcome, **kwargs: Any
    ) -> "AuditEvent":
        principal = context.principal
        kwargs.setdefault("organization_id", principal.organization_id)
        kwargs.setdefault("client_id", context.client_id)
        return cls(
            action=action,
            outcome=outcome,
            actor_kind=principal.kind,
            actor_id=principal.id,
            on_behalf_of_user_id=principal.on_behalf_of_user_id,
            **kwargs,
        )


@dataclass(frozen=True)
class RequestMeta:
    ip_address: str | None = None
    user_agent: str | None = None

    @classmethod
    def from_request(cls, request: Request | None) -> "RequestMeta":
        if request is None:
            return cls()
        ip = request.client.host if request.client else None
        user_agent = request.headers.get("user-agent")
        return cls(ip_address=ip, user_agent=user_agent[:256] if user_agent else None)


def _build(event: AuditEvent, meta: RequestMeta) -> AuditLog:
    allowed = ALLOWED_METADATA.get(event.action, frozenset())
    unexpected = set(event.metadata) - allowed
    if unexpected:
        raise ValueError(
            f"Audit metadata keys not allowed for {event.action}: {sorted(unexpected)}"
        )
    request_id = request_id_var.get()
    return AuditLog(
        organization_id=event.organization_id,
        client_id=event.client_id,
        actor_kind=event.actor_kind,
        actor_id=event.actor_id,
        on_behalf_of_user_id=event.on_behalf_of_user_id,
        action=event.action,
        resource=event.resource,
        target_id=event.target_id,
        outcome=event.outcome,
        access_basis=event.access_basis,
        request_id=None if request_id == "-" else request_id,
        ip_address=meta.ip_address,
        user_agent=meta.user_agent,
        metadata_=dict(event.metadata),
    )


async def record(session: AsyncSession, event: AuditEvent, meta: RequestMeta) -> None:
    """Add an audit row to the caller's transaction."""
    session.add(_build(event, meta))
    await session.flush()


async def record_independent(
    session_factory: async_sessionmaker[AsyncSession],
    context: ExecutionContext | None,
    event: AuditEvent,
    meta: RequestMeta,
) -> None:
    """Write an audit row in its own transaction (survives the caller's rollback)."""
    try:
        async with session_factory() as session:
            await bind_context(session, context)
            async with session.begin():
                session.add(_build(event, meta))
    except Exception:
        # Losing an audit row must be visible; never silently ignored.
        logger.exception("Failed to write audit event %s", event.action)
        raise
