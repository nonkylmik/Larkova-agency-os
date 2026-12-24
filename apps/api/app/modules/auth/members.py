"""Organization members (ADR-003, ADR-005): create users, roles, disable/enable, setup links."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, NotFoundError
from app.database.session import get_db_session
from app.modules.audit.service import AuditEvent, RequestMeta, record
from app.modules.auth.dependencies import AuthContext, require_permission
from app.modules.auth.errors import ForbiddenError
from app.modules.auth.models import OrganizationMembership, User
from app.modules.auth.permissions import ASSIGNABLE_ORG_ROLES, Permission
from app.modules.auth.sessions import revoke_all
from app.modules.auth.setup_links import invalidate_open_tokens, issue_setup_link

router = APIRouter(prefix="/members", tags=["members"])
DB = Annotated[AsyncSession, Depends(get_db_session)]
OrgRole = Literal["owner", "admin", "member"]


class Member(BaseModel):
    user_id: uuid.UUID
    email: str
    display_name: str
    role: str
    user_status: str
    activated: bool


class MemberCreate(BaseModel):
    email: EmailStr
    display_name: str = Field(min_length=1, max_length=200)
    role: OrgRole = "member"


class MemberCreated(Member):
    # Shown exactly once. Hand it to the user through a trusted channel.
    setup_link: str


class SetupLinkIssued(BaseModel):
    setup_link: str


class RoleChange(BaseModel):
    role: OrgRole


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


def _org(auth: AuthContext) -> tuple[uuid.UUID, str]:
    if auth.organization is None or auth.membership is None:
        raise ForbiddenError()
    return auth.organization.id, auth.membership.role


def _member(user: User, membership: OrganizationMembership) -> Member:
    return Member(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=membership.role,
        user_status=user.status,
        activated=user.password_hash is not None,
    )


async def _load(
    db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[User, OrganizationMembership]:
    row = (
        await db.execute(
            select(User, OrganizationMembership)
            .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
            .where(User.id == user_id, OrganizationMembership.organization_id == org_id)
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError("Member not found.")
    return row[0], row[1]


async def _active_owner_count(db: AsyncSession, org_id: uuid.UUID) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(OrganizationMembership)
            .join(User, User.id == OrganizationMembership.user_id)
            .where(
                OrganizationMembership.organization_id == org_id,
                OrganizationMembership.role == "owner",
                OrganizationMembership.status == "active",
                User.status == "active",
            )
        )
        or 0
    )


def _guard_target(auth: AuthContext, actor_role: str, target: User, target_role: str) -> None:
    """Privilege-escalation rules (ADR-005)."""
    if target.id == auth.user.id:
        raise ForbiddenError("You cannot change your own membership.")
    if target_role == "owner" and Permission.OWNERS_MANAGE not in auth.permissions:
        raise ForbiddenError("Only owners can modify owners.")
    if target_role not in ASSIGNABLE_ORG_ROLES[actor_role]:
        raise ForbiddenError()


def _meta(request: Request) -> RequestMeta:
    return RequestMeta.from_request(request)


@router.get("", response_model=list[Member], summary="Organization members")
async def list_members(
    db: DB, auth: Annotated[AuthContext, Depends(require_permission(Permission.MEMBERS_READ))]
) -> list[Member]:
    org_id, _ = _org(auth)
    rows = (
        await db.execute(
            select(User, OrganizationMembership)
            .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
            .where(OrganizationMembership.organization_id == org_id)
            .order_by(User.email)
        )
    ).all()
    return [_member(user, membership) for user, membership in rows]


@router.post("", response_model=MemberCreated, status_code=201, summary="Create a member")
async def create_member(
    body: MemberCreate,
    request: Request,
    db: DB,
    auth: Annotated[AuthContext, Depends(require_permission(Permission.MEMBERS_MANAGE))],
) -> MemberCreated:
    org_id, actor_role = _org(auth)
    if body.role not in ASSIGNABLE_ORG_ROLES[actor_role]:
        raise ForbiddenError("You cannot assign this role.")
    email = body.email.strip().lower()
    if await db.scalar(select(User.id).where(User.email == email)) is not None:
        raise ConflictError("A user with this email already exists.")
    user = User(id=uuid.uuid4(), email=email, display_name=body.display_name.strip())
    db.add(user)
    await db.flush()
    membership = OrganizationMembership(organization_id=org_id, user_id=user.id, role=body.role)
    db.add(membership)
    settings = request.app.state.settings
    link = await issue_setup_link(db, user.id, settings, created_by_user_id=auth.user.id)
    await record(
        db,
        AuditEvent.for_context(
            auth.context,
            "user.create",
            "success",
            resource="/api/v1/members",
            target_id=str(user.id),
        ),
        _meta(request),
    )
    await db.commit()
    return MemberCreated(**_member(user, membership).model_dump(), setup_link=link)


@router.patch("/{user_id}", response_model=Member, summary="Change a member's role")
async def change_role(
    user_id: uuid.UUID,
    body: RoleChange,
    request: Request,
    db: DB,
    auth: Annotated[AuthContext, Depends(require_permission(Permission.MEMBERS_MANAGE))],
) -> Member:
    org_id, actor_role = _org(auth)
    user, membership = await _load(db, org_id, user_id)
    _guard_target(auth, actor_role, user, membership.role)
    if body.role not in ASSIGNABLE_ORG_ROLES[actor_role]:
        raise ForbiddenError("You cannot assign this role.")
    if (
        membership.role == "owner"
        and body.role != "owner"
        and await _active_owner_count(db, org_id) <= 1
    ):
        raise ConflictError("The last owner cannot be demoted.")
    previous = membership.role
    membership.role = body.role
    user.security_stamp += 1
    await record(
        db,
        AuditEvent.for_context(
            auth.context,
            "membership.role_change",
            "success",
            resource="/api/v1/members/{user_id}",
            target_id=str(user_id),
            metadata={"from_role": previous, "to_role": body.role},
        ),
        _meta(request),
    )
    await db.commit()
    return _member(user, membership)


async def _set_status(
    user_id: uuid.UUID, enabled: bool, request: Request, db: AsyncSession, auth: AuthContext
) -> None:
    org_id, actor_role = _org(auth)
    user, membership = await _load(db, org_id, user_id)
    _guard_target(auth, actor_role, user, membership.role)
    if not enabled and membership.role == "owner" and await _active_owner_count(db, org_id) <= 1:
        raise ConflictError("The last owner cannot be disabled.")
    user.status = "active" if enabled else "disabled"
    user.security_stamp += 1
    if not enabled:
        await revoke_all(db, user.id, "user_disabled")
        await invalidate_open_tokens(db, user.id)
    await record(
        db,
        AuditEvent.for_context(
            auth.context,
            "user.enable" if enabled else "user.disable",
            "success",
            resource=f"/api/v1/members/{{user_id}}/{'enable' if enabled else 'disable'}",
            target_id=str(user_id),
        ),
        _meta(request),
    )
    await db.commit()


@router.post("/{user_id}/disable", status_code=204, summary="Disable a member")
async def disable_member(
    user_id: uuid.UUID,
    request: Request,
    db: DB,
    auth: Annotated[AuthContext, Depends(require_permission(Permission.MEMBERS_MANAGE))],
) -> Response:
    await _set_status(user_id, False, request, db, auth)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{user_id}/enable", status_code=204, summary="Re-enable a member")
async def enable_member(
    user_id: uuid.UUID,
    request: Request,
    db: DB,
    auth: Annotated[AuthContext, Depends(require_permission(Permission.MEMBERS_MANAGE))],
) -> Response:
    await _set_status(user_id, True, request, db, auth)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{user_id}/setup-link", response_model=SetupLinkIssued, summary="Reissue a setup link"
)
async def reissue_setup_link(
    user_id: uuid.UUID,
    request: Request,
    db: DB,
    auth: Annotated[AuthContext, Depends(require_permission(Permission.MEMBERS_MANAGE))],
) -> SetupLinkIssued:
    org_id, actor_role = _org(auth)
    user, membership = await _load(db, org_id, user_id)
    _guard_target(auth, actor_role, user, membership.role)
    if user.password_hash is not None:
        # Not a password-reset mechanism: that would let admins take over accounts.
        raise ConflictError("This member has already activated their account.")
    if user.status != "active":
        raise ConflictError("This member is disabled.")
    link = await issue_setup_link(
        db, user.id, request.app.state.settings, created_by_user_id=auth.user.id
    )
    await record(
        db,
        AuditEvent.for_context(
            auth.context,
            "auth.setup_link_issued",
            "success",
            resource="/api/v1/members/{user_id}/setup-link",
            target_id=str(user_id),
        ),
        _meta(request),
    )
    await db.commit()
    return SetupLinkIssued(setup_link=link)
