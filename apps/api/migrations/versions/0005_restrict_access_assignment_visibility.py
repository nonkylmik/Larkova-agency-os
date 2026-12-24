"""Restrict visibility of client access assignments (ADR-006 Amendment 2).

Before: every member of an organization could read all ``client_access_grants`` rows.
After, a grant row is visible only to:
  - the user it belongs to (needed for their own authorization),
  - organization owners and admins (holders of client_access:manage),
  - users holding a ``client_manager`` grant on that same client.

"Is the acting user a client manager of this client?" requires reading the grants table
from within the grants policy, which recurses (verified: "stack depth limit exceeded").
The check therefore lives in a SECURITY DEFINER function owned by the non-login role
``larkova_rls_reader``. That role has no BYPASSRLS; its ONLY grants policy exposes the acting
user's own rows, so the function can never see or return anything about other users.
The application's grants policies are scoped to larkova_app / larkova_migrator.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-11
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP = "larkova_app"
MIGRATOR = "larkova_migrator"
READER = "larkova_rls_reader"

UPGRADE = [
    # The reader may read exactly what the helper needs, nothing else.
    f"GRANT USAGE ON SCHEMA app TO {READER}",
    f"GRANT SELECT ON client_access_grants, organization_memberships, users TO {READER}",
    # Its only view of grants: the acting user's own rows in the current organization.
    f"""CREATE POLICY rls_reader_own_grants ON client_access_grants FOR SELECT TO {READER}
        USING (organization_id = app.current_organization_id()
               AND user_id = app.current_acting_user_id())""",
    """CREATE FUNCTION app.acting_user_manages_client(target_client uuid) RETURNS boolean
       LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS
       $$
         SELECT EXISTS (
           SELECT 1
           FROM public.client_access_grants g
           JOIN public.organization_memberships m
             ON m.organization_id = g.organization_id AND m.user_id = g.user_id
           JOIN public.users u ON u.id = g.user_id
           WHERE g.client_id = target_client
             AND g.organization_id = app.current_organization_id()
             AND g.user_id = app.current_acting_user_id()
             AND g.role = 'client_manager'
             AND m.status = 'active'
             AND u.status = 'active'
         )
       $$""",
    # Ownership transfer needs CREATE on the schema; granted only for the transfer.
    f"GRANT CREATE ON SCHEMA app TO {READER}",
    f"ALTER FUNCTION app.acting_user_manages_client(uuid) OWNER TO {READER}",
    f"REVOKE CREATE ON SCHEMA app FROM {READER}",
    "REVOKE ALL ON FUNCTION app.acting_user_manages_client(uuid) FROM PUBLIC",
    f"GRANT EXECUTE ON FUNCTION app.acting_user_manages_client(uuid) TO {APP}, {MIGRATOR}",
    # Replace the organization-wide read policy with the restricted one.
    "DROP POLICY tenant_read ON client_access_grants",
    f"""CREATE POLICY tenant_read ON client_access_grants FOR SELECT TO {APP}, {MIGRATOR}
        USING (
          organization_id = app.current_organization_id()
          AND (user_id = app.current_acting_user_id()
               OR (SELECT app.acting_user_has_org_role(ARRAY['owner', 'admin']))
               OR app.acting_user_manages_client(client_id))
        )""",
    # The write policies stay as they were, but apply to the application roles only.
    f"ALTER POLICY tenant_write ON client_access_grants TO {APP}, {MIGRATOR}",
    f"ALTER POLICY tenant_update ON client_access_grants TO {APP}, {MIGRATOR}",
    f"ALTER POLICY tenant_delete ON client_access_grants TO {APP}, {MIGRATOR}",
]

DOWNGRADE = [
    "ALTER POLICY tenant_write ON client_access_grants TO PUBLIC",
    "ALTER POLICY tenant_update ON client_access_grants TO PUBLIC",
    "ALTER POLICY tenant_delete ON client_access_grants TO PUBLIC",
    "DROP POLICY tenant_read ON client_access_grants",
    """CREATE POLICY tenant_read ON client_access_grants FOR SELECT
        USING (organization_id = app.current_organization_id())""",
    "DROP FUNCTION app.acting_user_manages_client(uuid)",
    "DROP POLICY rls_reader_own_grants ON client_access_grants",
    f"REVOKE SELECT ON client_access_grants, organization_memberships, users FROM {READER}",
    f"REVOKE USAGE ON SCHEMA app FROM {READER}",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
