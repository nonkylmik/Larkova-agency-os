"""Authentication use cases (ADR-004)."""

import uuid
from dataclasses import dataclass

from fastapi import Request, Response
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.identity import ExecutionContext, Principal
from app.core.logging import request_id_var
from app.database.context import bind_context
from app.modules.audit.service import AuditEvent, RequestMeta, record, record_independent
from app.modules.auth.crypto import (
    email_fingerprint,
    hash_password,
    normalize_password,
    password_needs_rehash,
    verify_password,
)
from app.modules.auth.errors import (
    InvalidCredentialsError,
    InvalidPasswordError,
    InvalidSetupLinkError,
    PasswordPolicyError,
)
from app.modules.auth.models import Organization, OrganizationMembership, User, UserSession
from app.modules.auth.permissions import org_permissions
from app.modules.auth.rate_limit import AttemptLimiter
from app.modules.auth.schemas import (
    LoginRequest,
    PasswordChangeRequest,
    SessionOrganization,
    SessionResponse,
    SessionUser,
    SetupRequest,
)
from app.modules.auth.sessions import (
    create_session,
    find_session,
    revoke,
    revoke_all,
    set_session_cookie,
    utcnow,
)
from app.modules.auth.setup_links import consume_setup_token, invalidate_open_tokens


@dataclass(frozen=True)
class AuthDeps:
    db: AsyncSession
    redis: Redis
    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    request: Request
    response: Response

    @property
    def meta(self) -> RequestMeta:
        return RequestMeta.from_request(self.request)

    @property
    def ip(self) -> str | None:
        return self.request.client.host if self.request.client else None


def _request_id() -> str | None:
    value = request_id_var.get()
    return None if value == "-" else value


async def load_membership(
    db: AsyncSession, user: User
) -> tuple[OrganizationMembership | None, Organization | None]:
    """The user's active membership. Queried under the user's own (organization-less) context."""
    await bind_context(
        db, ExecutionContext(Principal.user(user.id, None), request_id=_request_id())
    )
    row = (
        await db.execute(
            select(OrganizationMembership, Organization)
            .join(Organization, Organization.id == OrganizationMembership.organization_id)
            .where(
                OrganizationMembership.user_id == user.id,
                OrganizationMembership.status == "active",
            )
            .order_by(OrganizationMembership.created_at)
            .limit(1)
        )
    ).one_or_none()
    return (row[0], row[1]) if row else (None, None)


def user_context(user: User, organization: Organization | None) -> ExecutionContext:
    return ExecutionContext(
        Principal.user(user.id, organization.id if organization else None), request_id=_request_id()
    )


def session_response(
    user: User,
    organization: Organization | None,
    membership: OrganizationMembership | None,
    session: UserSession,
) -> SessionResponse:
    role = membership.role if membership else None
    return SessionResponse(
        user=SessionUser(id=user.id, email=user.email, display_name=user.display_name),
        organization=(
            SessionOrganization(id=organization.id, name=organization.name, slug=organization.slug)
            if organization
            else None
        ),
        role=role,
        permissions=sorted(org_permissions(role)),
        csrf_token=session.csrf_token,
        idle_expires_at=session.idle_expires_at,
        absolute_expires_at=session.absolute_expires_at,
    )


def check_password_policy(password: str, email: str) -> None:
    if normalize_password(password).strip().lower() == email.strip().lower():
        raise PasswordPolicyError("The password must not be the same as the email address.")


async def _revoke_presented_session(deps: AuthDeps) -> None:
    """Session fixation defence: a token presented with login/setup never survives it."""
    presented = deps.request.cookies.get(deps.settings.session_cookie_name)
    if presented:
        found = await find_session(deps.db, presented)
        if found:
            await revoke(deps.db, found[0], "replaced_by_login")


async def login(deps: AuthDeps, body: LoginRequest) -> SessionResponse:
    email = body.email.strip().lower()
    fingerprint = email_fingerprint(email)
    limiter = AttemptLimiter(deps.redis, deps.settings, "login")

    if await limiter.is_blocked(fingerprint, deps.ip):
        await record_independent(
            deps.session_factory,
            None,
            AuditEvent(
                action="auth.login",
                outcome="denied",
                actor_kind="unauthenticated",
                metadata={"reason": "rate_limited", "email_fingerprint": fingerprint},
            ),
            deps.meta,
        )
        raise InvalidCredentialsError()

    user = await deps.db.scalar(select(User).where(User.email == email))
    password_ok = await verify_password(user.password_hash if user else None, body.password)

    if user is None or not password_ok or user.status != "active":
        await limiter.record_failure(fingerprint, deps.ip)
        if user is None:
            reason, metadata = "unknown_account", {"email_fingerprint": fingerprint}
        elif not password_ok:
            reason, metadata = "wrong_password", {}
        else:
            reason, metadata = "account_disabled", {}
        await record_independent(
            deps.session_factory,
            None,
            AuditEvent(
                action="auth.login",
                outcome="failure",
                actor_kind="unauthenticated",
                target_id=str(user.id) if user else None,
                metadata={"reason": reason, **metadata},
            ),
            deps.meta,
        )
        raise InvalidCredentialsError()

    await limiter.reset_account(fingerprint)
    if user.password_hash and password_needs_rehash(user.password_hash):
        user.password_hash = await hash_password(body.password)

    await _revoke_presented_session(deps)
    membership, organization = await load_membership(deps.db, user)
    context = user_context(user, organization)
    await bind_context(deps.db, context)

    issued = await create_session(
        deps.db,
        user,
        deps.settings,
        ip_address=deps.ip,
        user_agent=deps.request.headers.get("user-agent"),
    )
    user.last_login_at = utcnow()
    await record(
        deps.db,
        AuditEvent.for_context(context, "auth.login", "success", target_id=str(user.id)),
        deps.meta,
    )
    await deps.db.commit()
    set_session_cookie(deps.response, deps.settings, issued.token)
    return session_response(user, organization, membership, issued.session)


async def complete_setup(deps: AuthDeps, body: SetupRequest) -> SessionResponse:
    """Consume a setup token and set the password. Everything happens in ONE transaction."""
    limiter = AttemptLimiter(deps.redis, deps.settings, "setup")
    if await limiter.is_blocked(None, deps.ip):
        raise InvalidSetupLinkError()

    user_id = await consume_setup_token(deps.db, body.token)
    user = await deps.db.get(User, user_id, with_for_update=True) if user_id else None
    if user is None or user.status != "active":
        await deps.db.rollback()  # leaves any consumed token unused
        await limiter.record_failure(None, deps.ip)
        await record_independent(
            deps.session_factory,
            None,
            AuditEvent(
                action="auth.setup",
                outcome="failure",
                actor_kind="unauthenticated",
                target_id=str(user_id) if user_id else None,
                metadata={"reason": "invalid_or_expired" if user is None else "account_disabled"},
            ),
            deps.meta,
        )
        raise InvalidSetupLinkError()

    check_password_policy(body.password, user.email)  # raises -> rollback, token stays unused
    user.password_hash = await hash_password(body.password)
    if body.display_name:
        user.display_name = body.display_name.strip()
    user.security_stamp += 1
    await invalidate_open_tokens(deps.db, user.id)
    await revoke_all(deps.db, user.id, "setup_completed")
    await _revoke_presented_session(deps)

    membership, organization = await load_membership(deps.db, user)
    context = user_context(user, organization)
    await bind_context(deps.db, context)
    issued = await create_session(
        deps.db,
        user,
        deps.settings,
        ip_address=deps.ip,
        user_agent=deps.request.headers.get("user-agent"),
    )
    user.last_login_at = utcnow()
    await record(
        deps.db,
        AuditEvent.for_context(context, "auth.setup", "success", target_id=str(user.id)),
        deps.meta,
    )
    await deps.db.commit()
    set_session_cookie(deps.response, deps.settings, issued.token)
    return session_response(user, organization, membership, issued.session)


async def logout(deps: AuthDeps, context: ExecutionContext, session: UserSession) -> None:
    await revoke(deps.db, session, "logout")
    await record(
        deps.db,
        AuditEvent.for_context(context, "auth.logout", "success", target_id=str(session.user_id)),
        deps.meta,
    )
    await deps.db.commit()


async def logout_all(deps: AuthDeps, context: ExecutionContext, user_id: uuid.UUID) -> None:
    count = await revoke_all(deps.db, user_id, "logout_all")
    await record(
        deps.db,
        AuditEvent.for_context(
            context,
            "session.revoked",
            "success",
            target_id=str(user_id),
            metadata={
                "reason": "logout_all",
                "count": count,
            },
        ),
        deps.meta,
    )
    await deps.db.commit()


async def change_password(
    deps: AuthDeps,
    context: ExecutionContext,
    user: User,
    session: UserSession,
    membership: OrganizationMembership | None,
    organization: Organization | None,
    body: PasswordChangeRequest,
) -> SessionResponse:
    limiter = AttemptLimiter(deps.redis, deps.settings, "password")
    account_key = str(user.id)
    if await limiter.is_blocked(account_key, deps.ip) or not await verify_password(
        user.password_hash, body.current_password
    ):
        await limiter.record_failure(account_key, deps.ip)
        await record_independent(
            deps.session_factory,
            context,
            AuditEvent.for_context(
                context,
                "auth.password_change",
                "failure",
                target_id=str(user.id),
                metadata={"reason": "wrong_current_password"},
            ),
            deps.meta,
        )
        raise InvalidPasswordError()

    check_password_policy(body.new_password, user.email)
    user.password_hash = await hash_password(body.new_password)
    user.security_stamp += 1
    # Every session (including this one) is revoked; this one is replaced by a rotation
    # that keeps the original absolute expiry.
    await revoke_all(deps.db, user.id, "password_changed")
    issued = await create_session(
        deps.db,
        user,
        deps.settings,
        ip_address=deps.ip,
        user_agent=deps.request.headers.get("user-agent"),
        absolute_expires_at=session.absolute_expires_at,
    )
    await record(
        deps.db,
        AuditEvent.for_context(context, "auth.password_change", "success", target_id=str(user.id)),
        deps.meta,
    )
    await deps.db.commit()
    set_session_cookie(deps.response, deps.settings, issued.token)
    return session_response(user, organization, membership, issued.session)
