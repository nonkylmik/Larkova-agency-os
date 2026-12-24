"""Client models (ADR-003, ADR-006): clients, access grants, brand profiles."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, created_at, updated_at, uuid_pk


class Client(Base):
    __tablename__ = "clients"
    __table_args__ = (
        UniqueConstraint("organization_id", "slug", name="uq_clients_org_slug"),
        # Target of composite foreign keys, so child rows cannot cross organizations.
        UniqueConstraint("organization_id", "id", name="uq_clients_org_id"),
        CheckConstraint("status IN ('active', 'archived')", name="status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="active")
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()


class ClientAccessGrant(Base):
    __tablename__ = "client_access_grants"
    __table_args__ = (
        UniqueConstraint("client_id", "user_id", name="uq_client_access_grants_client_user"),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            ondelete="CASCADE",
            name="fk_client_access_grants_org_client_clients",
        ),
        CheckConstraint(
            "role IN ('client_manager', 'client_editor', 'client_viewer')", name="role"
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(30), nullable=False)
    granted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = created_at()


class BrandProfile(Base):
    """Client data (one per client). Requires a grant or the owner rule (ADR-006)."""

    __tablename__ = "brand_profiles"
    __table_args__ = (
        UniqueConstraint("client_id", name="uq_brand_profiles_client_id"),
        ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            ondelete="CASCADE",
            name="fk_brand_profiles_org_client_clients",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    positioning: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    voice_and_tone: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    audiences: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default="[]")
    value_propositions: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default="[]"
    )
    forbidden_claims: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default="[]")
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = updated_at()
