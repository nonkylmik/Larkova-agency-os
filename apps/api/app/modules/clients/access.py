"""Client authorization (ADR-005, ADR-006).

``client_context(permission)`` is the single gate for client-scoped routes:
- resolves how the acting user may access the client (owner rule, explicit grant),
- denies with 404 when the user has NO authorization to access the client (existence is
  never revealed), and with 403 when the user can access the client (grant, owner rule or
  directory visibility) but lacks the permission for this specific operation,
- audits EVERY attempt as ``client.access`` (allowed and denied),
- binds the client to the database security context so RLS enforces the same decision.

Endpoints never trust the resolution result for data: they load data through
repositories, under RLS, so a defect here cannot by itself expose another client.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import Depends, Path, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.core.identity import ExecutionContext
from app.database.context import bind_context
from app.database.session import get_db_session
from app.modules.audit.service import AuditEvent, RequestMeta, record_independent
from app.modules.auth.dependencies import AuthContext, get_auth
from app.modules.auth.errors import ForbiddenError
from app.modules.auth.permissions import (
    OWNER_CLIENT_ROLE,
    Permission,
    client_permissions,
)
from app.modules.clients.models import Client, ClientAccessGrant

AccessBasis = Literal["grant", "owner", "directory"]


@dataclass(frozen=True)
class ResolvedAccess:
    role: str | None
    basis: AccessBasis
    permissions: frozenset[Permission]


@dataclass(frozen=True)
class ClientAccess:
    client_id: uuid.UUID
    auth: AuthContext
    access: ResolvedAccess
    context: ExecutionContext


class ClientNotFoundError(NotFoundError):
    def __init__(self) -> None:
        super().__init__("Client not found.")


async def resolve_client_access(
    db: AsyncSession, auth: AuthContext, client_id: uuid.UUID
) -> ResolvedAccess | None:
    """How (if at all) the acting user may access this client's data. Evaluated per request."""
    if auth.organization is None or auth.membership is None:
        return None
    exists = await db.scalar(
        select(Client.id).where(
            Client.id == client_id, Client.organization_id == auth.organization.id
        )
    )
    if exists is None:
        return None
    if auth.membership.role == "owner":
        return ResolvedAccess(OWNER_CLIENT_ROLE, "owner", client_permissions(OWNER_CLIENT_ROLE))
    role = await db.scalar(
        select(ClientAccessGrant.role).where(
            ClientAccessGrant.client_id == client_id,
            ClientAccessGrant.organization_id == auth.organization.id,
            ClientAccessGrant.user_id == auth.user.id,
        )
    )
    if role is not None:
        return ResolvedAccess(role, "grant", client_permissions(role))
    return None


async def resolve_directory_access(
    db: AsyncSession, auth: AuthContext, client_id: uuid.UUID
) -> ResolvedAccess | None:
    """Client directory visibility for access managers (ADR-006 Amendment 1). No client data."""
    if Permission.CLIENT_ACCESS_MANAGE not in auth.permissions or auth.organization is None:
        return None
    exists = await db.scalar(
        select(Client.id).where(
            Client.id == client_id, Client.organization_id == auth.organization.id
        )
    )
    return ResolvedAccess(None, "directory", frozenset()) if exists else None


def _route_template(request: Request) -> str:
    """Full path with parameters as placeholders, e.g. /api/v1/clients/{client_id}."""
    path = request.url.path
    for name, value in request.path_params.items():
        path = path.replace(str(value), "{" + name + "}")
    return path


async def _authorize(
    request: Request,
    db: AsyncSession,
    auth: AuthContext,
    client_id: uuid.UUID,
    allowed: Callable[[ResolvedAccess], bool],
    resolver: Callable[[AsyncSession, AuthContext, uuid.UUID], Awaitable[ResolvedAccess | None]],
) -> ClientAccess:
    state = request.app.state
    context = auth.context.with_client(client_id)
    resolved = await resolver(db, auth, client_id)
    granted = resolved is not None and allowed(resolved)

    await record_independent(
        state.session_factory,
        context,
        AuditEvent.for_context(
            context,
            "client.access",
            "success" if granted else "denied",
            resource=_route_template(request),
            target_id=str(client_id),
            access_basis=resolved.basis if resolved else None,
            metadata={"method": request.method},
        ),
        RequestMeta.from_request(request),
    )
    if resolved is None:
        # No authorization to access this client at all: never reveal that it exists.
        raise ClientNotFoundError()
    if not granted:
        # The client is accessible to this user, but not this operation.
        raise ForbiddenError("You do not have permission for this action on this client.")

    await bind_context(db, context)
    return ClientAccess(client_id=client_id, auth=auth, access=resolved, context=context)


ClientIdPath = Annotated[uuid.UUID, Path(description="Client identifier")]


async def _data_resolver(
    db: AsyncSession, auth: AuthContext, client_id: uuid.UUID
) -> ResolvedAccess | None:
    """Data access (grant/owner), else directory visibility.

    Directory visibility means the user can access the client (so a refusal is 403, not 404),
    but it carries no permissions and therefore never grants client DATA.
    """
    return await resolve_client_access(db, auth, client_id) or await resolve_directory_access(
        db, auth, client_id
    )


def client_context(permission: Permission) -> Callable[..., Awaitable[ClientAccess]]:
    """Gate for client DATA: owner rule or explicit grant holding ``permission``."""

    async def dependency(
        request: Request,
        client_id: ClientIdPath,
        auth: Annotated[AuthContext, Depends(get_auth)],
        db: Annotated[AsyncSession, Depends(get_db_session)],
    ) -> ClientAccess:
        return await _authorize(
            request, db, auth, client_id, lambda r: permission in r.permissions, _data_resolver
        )

    dependency.__name__ = f"client_{permission.value.replace(':', '_')}"
    return dependency


def client_access_management(
    client_permission: Permission | None,
) -> Callable[..., Awaitable[ClientAccess]]:
    """Gate for managing who can access a client.

    Allowed for holders of the org permission ``client_access:manage`` (directory visibility)
    or, if ``client_permission`` is given, for users holding it on this client.
    """

    async def resolver(
        db: AsyncSession, auth: AuthContext, client_id: uuid.UUID
    ) -> ResolvedAccess | None:
        data_access = await resolve_client_access(db, auth, client_id)
        if data_access and client_permission and client_permission in data_access.permissions:
            return data_access
        return await resolve_directory_access(db, auth, client_id) or data_access

    def allowed(resolved: ResolvedAccess) -> bool:
        return resolved.basis == "directory" or (
            client_permission is not None and client_permission in resolved.permissions
        )

    async def dependency(
        request: Request,
        client_id: ClientIdPath,
        auth: Annotated[AuthContext, Depends(get_auth)],
        db: Annotated[AsyncSession, Depends(get_db_session)],
    ) -> ClientAccess:
        return await _authorize(request, db, auth, client_id, allowed, resolver)

    dependency.__name__ = "client_access_management"
    return dependency
