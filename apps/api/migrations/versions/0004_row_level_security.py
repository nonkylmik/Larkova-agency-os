"""Row-level security for every tenant table (ADR-006).

- Helper functions in schema ``app`` read the transaction-local context set by the
  application. Unset/empty values become NULL, so a missing context matches nothing
  (fail closed); a malformed value raises an error (also fail closed).
- Client DATA policies check the grant/owner rule themselves, so RLS is an independent
  layer: a context pointing at a client the acting user cannot access yields no rows.
- RLS is ENABLED and FORCED, so even the table owner (larkova_migrator) is subject to it.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-11
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "larkova_app"
TENANT_TABLES = (
    "organizations",
    "organization_memberships",
    "clients",
    "client_access_grants",
    "brand_profiles",
    "audit_logs",
)

FUNCTIONS = r"""
CREATE SCHEMA app;
REVOKE ALL ON SCHEMA app FROM PUBLIC;
GRANT USAGE ON SCHEMA app TO {app};

-- Context accessors -----------------------------------------------------------
CREATE FUNCTION app.current_organization_id() RETURNS uuid
LANGUAGE sql STABLE SET search_path = pg_catalog AS
$$ SELECT NULLIF(current_setting('app.organization_id', true), '')::uuid $$;

CREATE FUNCTION app.current_client_id() RETURNS uuid
LANGUAGE sql STABLE SET search_path = pg_catalog AS
$$ SELECT NULLIF(current_setting('app.client_id', true), '')::uuid $$;

CREATE FUNCTION app.current_acting_user_id() RETURNS uuid
LANGUAGE sql STABLE SET search_path = pg_catalog AS
$$ SELECT NULLIF(current_setting('app.acting_user_id', true), '')::uuid $$;

-- Authorization rules, evaluated by the database itself -------------------------
-- Active member of the current organization with one of the given roles.
CREATE FUNCTION app.acting_user_has_org_role(roles text[]) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS
$$
  SELECT EXISTS (
    SELECT 1
    FROM public.organization_memberships m
    JOIN public.users u ON u.id = m.user_id
    WHERE m.organization_id = app.current_organization_id()
      AND m.user_id = app.current_acting_user_id()
      AND m.status = 'active'
      AND u.status = 'active'
      AND m.role = ANY (roles)
  )
$$;

-- Explicit grant on a client for the acting user (active user and membership).
CREATE FUNCTION app.acting_user_has_grant(target_client uuid) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS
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
      AND m.status = 'active'
      AND u.status = 'active'
  )
$$;

-- Client DATA access for the client in context: owner rule or explicit grant.
CREATE FUNCTION app.client_access_allowed() RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog AS
$$
  SELECT app.current_client_id() IS NOT NULL
     AND (app.acting_user_has_org_role(ARRAY['owner'])
          OR app.acting_user_has_grant(app.current_client_id()))
$$;

GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA app TO {app};
"""

POLICIES = r"""
-- organizations: your current organization, or one you are a member of (login lookup).
CREATE POLICY tenant_read ON organizations FOR SELECT USING (
  id = app.current_organization_id()
  OR EXISTS (SELECT 1 FROM organization_memberships m
             WHERE m.organization_id = organizations.id
               AND m.user_id = app.current_acting_user_id())
);
CREATE POLICY tenant_write ON organizations FOR INSERT
  WITH CHECK (id = app.current_organization_id());
CREATE POLICY tenant_update ON organizations FOR UPDATE
  USING (id = app.current_organization_id())
  WITH CHECK (id = app.current_organization_id());

-- organization_memberships: current organization, plus your own memberships (login).
CREATE POLICY tenant_read ON organization_memberships FOR SELECT USING (
  organization_id = app.current_organization_id()
  OR user_id = app.current_acting_user_id()
);
CREATE POLICY tenant_write ON organization_memberships FOR INSERT
  WITH CHECK (organization_id = app.current_organization_id());
CREATE POLICY tenant_update ON organization_memberships FOR UPDATE
  USING (organization_id = app.current_organization_id())
  WITH CHECK (organization_id = app.current_organization_id());
CREATE POLICY tenant_delete ON organization_memberships FOR DELETE
  USING (organization_id = app.current_organization_id());

-- clients: directory rows for owners and access managers (ADR-006 Amendment 1),
-- otherwise only clients the acting user holds a grant on.
CREATE POLICY tenant_read ON clients FOR SELECT USING (
  organization_id = app.current_organization_id()
  AND ((SELECT app.acting_user_has_org_role(ARRAY['owner', 'admin']))
       OR app.acting_user_has_grant(id))
);
CREATE POLICY tenant_write ON clients FOR INSERT WITH CHECK (
  organization_id = app.current_organization_id()
  AND (SELECT app.acting_user_has_org_role(ARRAY['owner', 'admin']))
);
CREATE POLICY tenant_update ON clients FOR UPDATE
  USING (
    organization_id = app.current_organization_id()
    AND id = app.current_client_id()
    AND (SELECT app.client_access_allowed())
  )
  WITH CHECK (
    organization_id = app.current_organization_id()
    AND id = app.current_client_id()
    AND (SELECT app.client_access_allowed())
  );

-- client_access_grants: readable in the organization; only owners/admins write,
-- and never for themselves.
CREATE POLICY tenant_read ON client_access_grants FOR SELECT
  USING (organization_id = app.current_organization_id());
CREATE POLICY tenant_write ON client_access_grants FOR INSERT WITH CHECK (
  organization_id = app.current_organization_id()
  AND user_id <> app.current_acting_user_id()
  AND (SELECT app.acting_user_has_org_role(ARRAY['owner', 'admin']))
);
CREATE POLICY tenant_update ON client_access_grants FOR UPDATE
  USING (
    organization_id = app.current_organization_id()
    AND (SELECT app.acting_user_has_org_role(ARRAY['owner', 'admin']))
  )
  WITH CHECK (
    organization_id = app.current_organization_id()
    AND user_id <> app.current_acting_user_id()
  );
CREATE POLICY tenant_delete ON client_access_grants FOR DELETE USING (
  organization_id = app.current_organization_id()
  AND user_id <> app.current_acting_user_id()
  AND (SELECT app.acting_user_has_org_role(ARRAY['owner', 'admin']))
);

-- brand_profiles: client DATA. Exactly the client in context, and only if the
-- database itself confirms the acting user's grant or owner role.
CREATE POLICY client_isolation ON brand_profiles
  USING (
    organization_id = app.current_organization_id()
    AND client_id = app.current_client_id()
    AND (SELECT app.client_access_allowed())
  )
  WITH CHECK (
    organization_id = app.current_organization_id()
    AND client_id = app.current_client_id()
    AND (SELECT app.client_access_allowed())
  );

-- audit_logs: append-only (no UPDATE/DELETE grants); scoped to the organization.
CREATE POLICY tenant_read ON audit_logs FOR SELECT
  USING (organization_id = app.current_organization_id());
CREATE POLICY tenant_write ON audit_logs FOR INSERT
  WITH CHECK (organization_id IS NOT DISTINCT FROM app.current_organization_id());
"""


def _execute_script(script: str) -> None:
    """asyncpg runs one command per statement; bodies here contain no inner semicolons."""
    for statement in script.split(";\n"):
        lines = [line for line in statement.splitlines() if not line.strip().startswith("--")]
        if "".join(lines).strip():
            op.execute("\n".join(lines))


def upgrade() -> None:
    _execute_script(FUNCTIONS.format(app=APP_ROLE))
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    _execute_script(POLICIES)


def downgrade() -> None:
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
        for policy in ("tenant_read", "tenant_write", "tenant_update", "tenant_delete",
                       "client_isolation"):
            op.execute(f"DROP POLICY IF EXISTS {policy} ON {table}")
    op.execute("DROP SCHEMA app CASCADE")
