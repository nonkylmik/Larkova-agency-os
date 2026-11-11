"""Append-only audit log (ADR-005). The application role may only INSERT and SELECT."""

import uuid
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import CheckConstraint, DateTime, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, uuid_pk


class AuditLog(Base):
    __tablename__ = "audit_logs"
    # Never INSERT ... RETURNING: pre-authentication rows (organization NULL) are, by
    # design, invisible to the SELECT policy, and RETURNING would require visibility.
    __mapper_args__: ClassVar[dict[str, Any]] = {"eager_defaults": False}
    __table_args__ = (
        CheckConstraint(
            "actor_kind IN ('user', 'system', 'agent', 'unauthenticated')", name="actor_kind"
        ),
        CheckConstraint("outcome IN ('success', 'denied', 'failure')", name="outcome"),
        CheckConstraint(
            "access_basis IS NULL OR access_basis IN ('grant', 'owner', 'directory')",
            name="access_basis",
        ),
        Index("ix_audit_logs_org_occurred", "organization_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    client_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    actor_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(100))
    on_behalf_of_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    resource: Mapped[str | None] = mapped_column(String(200))
    target_id: Mapped[str | None] = mapped_column(String(100))
    outcome: Mapped[str] = mapped_column(String(10), nullable=False)
    access_basis: Mapped[str | None] = mapped_column(String(10))
    request_id: Mapped[str | None] = mapped_column(String(128))
    ip_address: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(256))
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default="{}"
    )
