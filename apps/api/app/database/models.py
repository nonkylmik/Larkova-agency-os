"""Imports every ORM model so `Base.metadata` is complete (used by Alembic)."""

from app.database.base import Base
from app.modules.audit.models import AuditLog
from app.modules.auth.models import (
    Organization,
    OrganizationMembership,
    PlatformBootstrap,
    User,
    UserSession,
    UserSetupToken,
)
from app.modules.clients.models import BrandProfile, Client, ClientAccessGrant

__all__ = [
    "AuditLog",
    "Base",
    "BrandProfile",
    "Client",
    "ClientAccessGrant",
    "Organization",
    "OrganizationMembership",
    "PlatformBootstrap",
    "User",
    "UserSession",
    "UserSetupToken",
]

# Tables holding tenant data (organization- or client-scoped). Each must have RLS
# enabled AND forced (ADR-006).
TENANT_TABLES: tuple[str, ...] = (
    "organizations",
    "organization_memberships",
    "clients",
    "client_access_grants",
    "brand_profiles",
    "audit_logs",
)

# Tables whose forced RLS the startup/readiness check verifies. Filled with
# TENANT_TABLES when the RLS migration (0003, M1 stage 4) lands; a catalog test
# then requires the two lists to be identical.
RLS_ENFORCED_TABLES: tuple[str, ...] = ()
