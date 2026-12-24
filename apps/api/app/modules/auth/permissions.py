"""Code-defined permissions and role mappings (ADR-005).

The complete access policy lives in this file so it can be reviewed in one place.
"""

from enum import StrEnum


class Permission(StrEnum):
    # Organization scope
    ORG_READ = "org:read"
    ORG_MANAGE = "org:manage"
    MEMBERS_READ = "members:read"
    MEMBERS_MANAGE = "members:manage"
    OWNERS_MANAGE = "owners:manage"
    CLIENTS_CREATE = "clients:create"
    CLIENTS_ARCHIVE = "clients:archive"
    CLIENT_ACCESS_MANAGE = "client_access:manage"
    AUDIT_READ = "audit:read"
    # Client scope
    CLIENT_READ = "client:read"
    CLIENT_UPDATE = "client:update"
    BRAND_PROFILE_READ = "brand_profile:read"
    BRAND_PROFILE_UPDATE = "brand_profile:update"
    CLIENT_ACCESS_READ = "client_access:read"


ORG_ROLES = ("owner", "admin", "member")
CLIENT_ROLES = ("client_manager", "client_editor", "client_viewer")

ORG_ROLE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    "owner": frozenset(
        {
            Permission.ORG_READ,
            Permission.ORG_MANAGE,
            Permission.MEMBERS_READ,
            Permission.MEMBERS_MANAGE,
            Permission.OWNERS_MANAGE,
            Permission.CLIENTS_CREATE,
            Permission.CLIENTS_ARCHIVE,
            Permission.CLIENT_ACCESS_MANAGE,
            Permission.AUDIT_READ,
        }
    ),
    "admin": frozenset(
        {
            Permission.ORG_READ,
            Permission.MEMBERS_READ,
            Permission.MEMBERS_MANAGE,
            Permission.CLIENTS_CREATE,
            Permission.CLIENT_ACCESS_MANAGE,
            Permission.AUDIT_READ,
        }
    ),
    "member": frozenset({Permission.ORG_READ, Permission.MEMBERS_READ}),
}

CLIENT_ROLE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    "client_manager": frozenset(
        {
            Permission.CLIENT_READ,
            Permission.CLIENT_UPDATE,
            Permission.BRAND_PROFILE_READ,
            Permission.BRAND_PROFILE_UPDATE,
            Permission.CLIENT_ACCESS_READ,
        }
    ),
    "client_editor": frozenset(
        {Permission.CLIENT_READ, Permission.BRAND_PROFILE_READ, Permission.BRAND_PROFILE_UPDATE}
    ),
    "client_viewer": frozenset({Permission.CLIENT_READ, Permission.BRAND_PROFILE_READ}),
}

# Owners automatically hold this client role on every client of their organization
# (ADR-005, approved). Enforced by the same checks as a grant, and by RLS.
OWNER_CLIENT_ROLE = "client_manager"

# Org roles a holder of each role may assign to others (privilege-escalation rules).
ASSIGNABLE_ORG_ROLES: dict[str, frozenset[str]] = {
    "owner": frozenset({"owner", "admin", "member"}),
    "admin": frozenset({"admin", "member"}),
    "member": frozenset(),
}


def org_permissions(role: str | None) -> frozenset[Permission]:
    return ORG_ROLE_PERMISSIONS.get(role or "", frozenset())


def client_permissions(role: str | None) -> frozenset[Permission]:
    return CLIENT_ROLE_PERMISSIONS.get(role or "", frozenset())
