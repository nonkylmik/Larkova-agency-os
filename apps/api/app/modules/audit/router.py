"""Audit log read access (ADR-005): organization-scoped, ``audit:read`` only."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db_session
from app.modules.audit.models import AuditLog
from app.modules.auth.dependencies import AuthContext, require_permission
from app.modules.auth.permissions import Permission

router = APIRouter(prefix="/audit-logs", tags=["audit"])


class AuditEntry(BaseModel):
    id: uuid.UUID
    occurred_at: datetime
    actor_kind: str
    actor_id: str | None
    on_behalf_of_user_id: uuid.UUID | None
    action: str
    resource: str | None
    target_id: str | None
    client_id: uuid.UUID | None
    outcome: str
    access_basis: str | None
    request_id: str | None
    metadata: dict[str, Any]


@router.get("", response_model=list[AuditEntry], summary="Audit log of your organization")
async def list_audit_logs(
    db: Annotated[AsyncSession, Depends(get_db_session)],
    auth: Annotated[AuthContext, Depends(require_permission(Permission.AUDIT_READ))],
    action: Annotated[str | None, Query(max_length=64)] = None,
    client_id: uuid.UUID | None = None,
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[AuditEntry]:
    # RLS restricts rows to the caller's organization; the filter states it explicitly too.
    query = select(AuditLog).where(
        AuditLog.organization_id == auth.context.principal.organization_id
    )
    if action:
        query = query.where(AuditLog.action == action)
    if client_id:
        query = query.where(AuditLog.client_id == client_id)
    if before:
        query = query.where(AuditLog.occurred_at < before)
    rows = (await db.scalars(query.order_by(AuditLog.occurred_at.desc()).limit(limit))).all()
    return [
        AuditEntry(
            id=row.id,
            occurred_at=row.occurred_at,
            actor_kind=row.actor_kind,
            actor_id=row.actor_id,
            on_behalf_of_user_id=row.on_behalf_of_user_id,
            action=row.action,
            resource=row.resource,
            target_id=row.target_id,
            client_id=row.client_id,
            outcome=row.outcome,
            access_basis=row.access_basis,
            request_id=row.request_id,
            metadata=row.metadata_,
        )
        for row in rows
    ]
