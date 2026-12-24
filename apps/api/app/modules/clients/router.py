"""Client endpoints (ADR-005, ADR-006).

Client DATA is only reachable through ``client_context``; access management goes
through ``client_access_management``. All data is loaded under RLS.
"""

import re
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.database.session import get_db_session
from app.modules.audit.service import AuditEvent, RequestMeta, record
from app.modules.auth.dependencies import AuthContext, require_permission
from app.modules.auth.errors import ForbiddenError
from app.modules.auth.models import OrganizationMembership, User
from app.modules.auth.permissions import OWNER_CLIENT_ROLE, Permission
from app.modules.clients import schemas
from app.modules.clients.access import (
    ClientAccess,
    ClientNotFoundError,
    client_access_management,
    client_context,
)
from app.modules.clients.models import BrandProfile, Client, ClientAccessGrant

router = APIRouter(prefix="/clients", tags=["clients"])
DB = Annotated[AsyncSession, Depends(get_db_session)]


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:100] or "client"


async def _load_client(db: AsyncSession, access: ClientAccess) -> Client:
    """Load under RLS; a missing row means the database refused, so the answer is 404."""
    client = await db.scalar(select(Client).where(Client.id == access.client_id))
    if client is None:
        raise ClientNotFoundError()
    return client


def _membership(auth: AuthContext) -> tuple[uuid.UUID, str]:
    """Organization and role of the caller; fails closed if either is missing."""
    if auth.organization is None or auth.membership is None:
        raise ForbiddenError()
    return auth.organization.id, auth.membership.role


def _meta(request: Request) -> RequestMeta:
    return RequestMeta.from_request(request)


# --- Directory and lifecycle (organization scope) -------------------------------------


@router.get("", response_model=list[schemas.ClientSummary], summary="Clients you can see")
async def list_clients(
    db: DB, auth: Annotated[AuthContext, Depends(require_permission(Permission.ORG_READ))]
) -> list[schemas.ClientSummary]:
    org_id, role = _membership(auth)
    is_owner = role == "owner"
    sees_directory = Permission.CLIENT_ACCESS_MANAGE in auth.permissions
    grants = dict(
        (
            await db.execute(
                select(ClientAccessGrant.client_id, ClientAccessGrant.role).where(
                    ClientAccessGrant.user_id == auth.user.id
                )
            )
        ).all()
    )
    query = select(Client).where(Client.organization_id == org_id)
    if not (is_owner or sees_directory):
        query = query.where(Client.id.in_(list(grants) or [uuid.UUID(int=0)]))
    clients = (await db.scalars(query.order_by(Client.name))).all()

    def describe(client: Client) -> schemas.ClientSummary:
        if is_owner:
            role, basis = OWNER_CLIENT_ROLE, "owner"
        elif client.id in grants:
            role, basis = grants[client.id], "grant"
        else:
            role, basis = None, "directory"
        return schemas.ClientSummary(
            id=client.id,
            name=client.name,
            slug=client.slug,
            status=client.status,
            access_role=role,
            access_basis=basis,  # type: ignore[arg-type]
        )

    return [describe(client) for client in clients]


@router.post("", response_model=schemas.ClientSummary, status_code=201, summary="Create a client")
async def create_client(
    body: schemas.ClientCreate,
    request: Request,
    db: DB,
    auth: Annotated[AuthContext, Depends(require_permission(Permission.CLIENTS_CREATE))],
) -> schemas.ClientSummary:
    org_id, role = _membership(auth)
    client = Client(
        id=uuid.uuid4(),
        organization_id=org_id,
        name=body.name.strip(),
        slug=body.slug or _slugify(body.name),
    )
    db.add(client)
    try:
        await db.flush()
    except IntegrityError:
        raise ConflictError("A client with this slug already exists.") from None
    await record(
        db,
        AuditEvent.for_context(
            auth.context.with_client(client.id),
            "client.create",
            "success",
            resource="/api/v1/clients",
            target_id=str(client.id),
        ),
        _meta(request),
    )
    await db.commit()
    is_owner = role == "owner"
    return schemas.ClientSummary(
        id=client.id,
        name=client.name,
        slug=client.slug,
        status=client.status,
        access_role=OWNER_CLIENT_ROLE if is_owner else None,
        access_basis="owner" if is_owner else "directory",
    )


# --- Client data (client scope) --------------------------------------------------------


@router.get("/{client_id}", response_model=schemas.ClientDetail, summary="Client details")
async def get_client(
    db: DB, access: Annotated[ClientAccess, Depends(client_context(Permission.CLIENT_READ))]
) -> schemas.ClientDetail:
    client = await _load_client(db, access)
    return schemas.ClientDetail(
        id=client.id,
        name=client.name,
        slug=client.slug,
        status=client.status,
        created_at=client.created_at,
        updated_at=client.updated_at,
        access_role=access.access.role or "",
        permissions=sorted(access.access.permissions),
    )


@router.patch("/{client_id}", response_model=schemas.ClientDetail, summary="Update a client")
async def update_client(
    body: schemas.ClientUpdate,
    request: Request,
    db: DB,
    access: Annotated[ClientAccess, Depends(client_context(Permission.CLIENT_UPDATE))],
) -> schemas.ClientDetail:
    client = await _load_client(db, access)
    client.name = body.name.strip()
    await record(
        db,
        AuditEvent.for_context(
            access.context,
            "client.update",
            "success",
            resource="/api/v1/clients/{client_id}",
            target_id=str(client.id),
            access_basis=access.access.basis,
            metadata={"fields": ["name"]},
        ),
        _meta(request),
    )
    await db.commit()
    await db.refresh(client)
    return await get_client(db, access)


@router.post("/{client_id}/archive", status_code=204, summary="Archive a client")
async def archive_client(
    request: Request,
    db: DB,
    access: Annotated[ClientAccess, Depends(client_context(Permission.CLIENT_UPDATE))],
) -> Response:
    if Permission.CLIENTS_ARCHIVE not in access.auth.permissions:
        raise ForbiddenError()
    client = await _load_client(db, access)
    client.status = "archived"
    await record(
        db,
        AuditEvent.for_context(
            access.context,
            "client.archive",
            "success",
            resource="/api/v1/clients/{client_id}/archive",
            target_id=str(client.id),
            access_basis=access.access.basis,
        ),
        _meta(request),
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{client_id}/brand-profile", response_model=schemas.BrandProfile, summary="Brand profile"
)
async def get_brand_profile(
    db: DB, access: Annotated[ClientAccess, Depends(client_context(Permission.BRAND_PROFILE_READ))]
) -> schemas.BrandProfile:
    await _load_client(db, access)
    profile = await db.scalar(
        select(BrandProfile).where(BrandProfile.client_id == access.client_id)
    )
    if profile is None:
        return schemas.BrandProfile(client_id=access.client_id, version=0, updated_at=None)
    return schemas.BrandProfile(
        client_id=profile.client_id,
        positioning=profile.positioning,
        voice_and_tone=profile.voice_and_tone,
        audiences=profile.audiences,
        value_propositions=profile.value_propositions,
        forbidden_claims=profile.forbidden_claims,
        version=profile.version,
        updated_at=profile.updated_at,
    )


@router.put(
    "/{client_id}/brand-profile", response_model=schemas.BrandProfile, summary="Save brand profile"
)
async def put_brand_profile(
    body: schemas.BrandProfileBody,
    request: Request,
    db: DB,
    access: Annotated[ClientAccess, Depends(client_context(Permission.BRAND_PROFILE_UPDATE))],
) -> schemas.BrandProfile:
    client = await _load_client(db, access)
    profile = await db.scalar(select(BrandProfile).where(BrandProfile.client_id == client.id))
    if profile is None:
        profile = BrandProfile(
            organization_id=client.organization_id, client_id=client.id, version=0
        )
        db.add(profile)
    for field, value in body.model_dump().items():
        setattr(profile, field, value)
    profile.version = (profile.version or 0) + 1
    profile.updated_by_user_id = access.auth.user.id
    await db.flush()
    await record(
        db,
        AuditEvent.for_context(
            access.context,
            "brand_profile.update",
            "success",
            resource="/api/v1/clients/{client_id}/brand-profile",
            target_id=str(client.id),
            access_basis=access.access.basis,
            metadata={"fields": sorted(body.model_fields_set), "version": profile.version},
        ),
        _meta(request),
    )
    await db.commit()
    return await get_brand_profile(db, access)


# --- Access management --------------------------------------------------------------


@router.get(
    "/{client_id}/access", response_model=list[schemas.AccessEntry], summary="Who can access"
)
async def list_access(
    db: DB,
    access: Annotated[
        ClientAccess, Depends(client_access_management(Permission.CLIENT_ACCESS_READ))
    ],
) -> list[schemas.AccessEntry]:
    await _load_client(db, access)  # the database must also confirm directory visibility
    org_id = access.auth.context.principal.organization_id
    rows = (
        await db.execute(
            select(User, ClientAccessGrant.role, OrganizationMembership.role)
            .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
            .outerjoin(
                ClientAccessGrant,
                (ClientAccessGrant.user_id == User.id)
                & (ClientAccessGrant.client_id == access.client_id),
            )
            .where(
                OrganizationMembership.organization_id == org_id,
                OrganizationMembership.status == "active",
                or_(ClientAccessGrant.id.is_not(None), OrganizationMembership.role == "owner"),
            )
            .order_by(User.email)
        )
    ).all()
    return [
        schemas.AccessEntry(
            user_id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=OWNER_CLIENT_ROLE if org_role == "owner" else grant_role,
            basis="owner" if org_role == "owner" else "grant",
        )
        for user, grant_role, org_role in rows
    ]


async def _target_member(db: AsyncSession, auth: AuthContext, user_id: uuid.UUID) -> User:
    if user_id == auth.user.id:
        raise ForbiddenError("You cannot change your own client access.")
    member = await db.scalar(
        select(User)
        .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
        .where(
            User.id == user_id,
            OrganizationMembership.organization_id == auth.context.principal.organization_id,
            OrganizationMembership.status == "active",
        )
    )
    if member is None:
        raise AppError(
            "User is not an active member of this organization.", code="not_found", status_code=404
        )
    return member


@router.put(
    "/{client_id}/access/{user_id}",
    response_model=schemas.AccessEntry,
    summary="Grant or change a user's client access",
)
async def grant_access(
    user_id: uuid.UUID,
    body: schemas.AccessGrantRequest,
    request: Request,
    db: DB,
    access: Annotated[ClientAccess, Depends(client_access_management(None))],
) -> schemas.AccessEntry:
    if Permission.CLIENT_ACCESS_MANAGE not in access.auth.permissions:
        raise ForbiddenError()
    await _load_client(db, access)  # the database must also confirm directory visibility
    member = await _target_member(db, access.auth, user_id)
    org_id = access.auth.context.principal.organization_id
    existing = await db.scalar(
        select(ClientAccessGrant).where(
            ClientAccessGrant.client_id == access.client_id, ClientAccessGrant.user_id == user_id
        )
    )
    previous = existing.role if existing else None
    if existing:
        existing.role = body.role
    else:
        db.add(
            ClientAccessGrant(
                organization_id=org_id,
                client_id=access.client_id,
                user_id=user_id,
                role=body.role,
                granted_by_user_id=access.auth.user.id,
            )
        )
    member.security_stamp += 1  # privilege change -> session rotation (ADR-004)
    await db.flush()
    await record(
        db,
        AuditEvent.for_context(
            access.context,
            "client_access.grant",
            "success",
            resource="/api/v1/clients/{client_id}/access/{user_id}",
            target_id=str(user_id),
            access_basis=access.access.basis,
            metadata={"role": body.role, "previous_role": previous},
        ),
        RequestMeta.from_request(request),
    )
    await db.commit()
    return schemas.AccessEntry(
        user_id=member.id,
        email=member.email,
        display_name=member.display_name,
        role=body.role,
        basis="grant",
    )


@router.delete(
    "/{client_id}/access/{user_id}", status_code=204, summary="Revoke a user's client access"
)
async def revoke_access(
    user_id: uuid.UUID,
    request: Request,
    db: DB,
    access: Annotated[ClientAccess, Depends(client_access_management(None))],
) -> Response:
    if Permission.CLIENT_ACCESS_MANAGE not in access.auth.permissions:
        raise ForbiddenError()
    await _load_client(db, access)  # the database must also confirm directory visibility
    member = await _target_member(db, access.auth, user_id)
    result = await db.execute(
        delete(ClientAccessGrant).where(
            ClientAccessGrant.client_id == access.client_id, ClientAccessGrant.user_id == user_id
        )
    )
    if not result.rowcount:  # type: ignore[attr-defined]
        raise AppError(
            "This user has no explicit access to revoke.", code="not_found", status_code=404
        )
    member.security_stamp += 1
    await record(
        db,
        AuditEvent.for_context(
            access.context,
            "client_access.revoke",
            "success",
            resource="/api/v1/clients/{client_id}/access/{user_id}",
            target_id=str(user_id),
            access_basis=access.access.basis,
        ),
        RequestMeta.from_request(request),
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
