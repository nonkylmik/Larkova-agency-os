"""Request authentication: session resolution, CSRF, rotation (ADR-004)."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.identity import ExecutionContext
from app.core.middleware import add_pending_header
from app.database.context import bind_context
from app.database.session import get_db_session
from app.modules.audit.service import AuditEvent, RequestMeta, record
from app.modules.auth.crypto import tokens_equal
from app.modules.auth.errors import CsrfError, ForbiddenError, UnauthorizedError
from app.modules.auth.models import Organization, OrganizationMembership, User, UserSession
from app.modules.auth.permissions import Permission, org_permissions
from app.modules.auth.service import AuthDeps, load_membership, user_context
from app.modules.auth.sessions import (
    create_session,
    find_session,
    is_expired,
    revoke,
    set_session_cookie,
    touch,
    utcnow,
)

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
CSRF_HEADER = "X-CSRF-Token"


@dataclass(frozen=True)
class AuthContext:
    user: User
    session: UserSession
    membership: OrganizationMembership | None
    organization: Organization | None
    permissions: frozenset[Permission]
    context: ExecutionContext


def get_auth_deps(
    request: Request,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> AuthDeps:
    state = request.app.state
    return AuthDeps(
        db=db,
        redis=state.redis,
        settings=state.settings,
        session_factory=state.session_factory,
        request=request,
        response=response,
    )


async def get_auth(deps: Annotated[AuthDeps, Depends(get_auth_deps)]) -> AuthContext:
    """Resolve and validate the session. Fails closed on anything unexpected."""
    request, db, settings = deps.request, deps.db, deps.settings
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        raise UnauthorizedError()

    found = await find_session(db, token)
    if found is None:
        raise UnauthorizedError()
    session, user = found
    if session.revoked_at is not None:
        raise UnauthorizedError()

    now = utcnow()
    if is_expired(session, now) or user.status != "active":
        await revoke(db, session, "expired" if user.status == "active" else "user_disabled")
        await db.commit()
        raise UnauthorizedError()

    # CSRF is checked against the session the browser holds, before any rotation.
    if request.method in UNSAFE_METHODS:
        presented = request.headers.get(CSRF_HEADER, "")
        if not presented or not tokens_equal(presented, session.csrf_token):
            raise CsrfError()

    membership, organization = await load_membership(db, user)
    context = user_context(user, organization)
    await bind_context(db, context)

    if session.security_stamp != user.security_stamp:
        # Credentials or privileges changed: rotate (ADR-004), keeping the absolute expiry.
        issued = await create_session(
            db,
            user,
            settings,
            ip_address=deps.ip,
            user_agent=request.headers.get("user-agent"),
            absolute_expires_at=session.absolute_expires_at,
        )
        await revoke(db, session, "rotated")
        await record(
            db,
            AuditEvent.for_context(
                context,
                "session.rotated",
                "success",
                target_id=str(user.id),
                metadata={"reason": "security_stamp_changed"},
            ),
            RequestMeta.from_request(request),
        )
        await db.commit()
        # Deliver the new cookie and CSRF token on EVERY response to this request, including
        # error responses: the old session is already revoked, so losing them would sign the
        # user out.
        cookie_carrier = Response()
        set_session_cookie(cookie_carrier, settings, issued.token)
        for name, value in cookie_carrier.raw_headers:
            if name == b"set-cookie":
                add_pending_header(request.scope, "set-cookie", value.decode("latin-1"))
        add_pending_header(request.scope, CSRF_HEADER, issued.session.csrf_token)
        session = issued.session
    elif touch(session, settings, now):
        await db.commit()

    return AuthContext(
        user=user,
        session=session,
        membership=membership,
        organization=organization,
        permissions=org_permissions(membership.role if membership else None),
        context=context,
    )


def require_permission(permission: Permission) -> Callable[..., Awaitable[AuthContext]]:
    """Dependency factory: an authenticated member holding an organization permission."""

    async def dependency(auth: Annotated[AuthContext, Depends(get_auth)]) -> AuthContext:
        if permission not in auth.permissions:
            raise ForbiddenError()
        return auth

    dependency.__name__ = f"require_{permission.value.replace(':', '_')}"
    return dependency


CurrentAuth = Annotated[AuthContext, Depends(get_auth)]
