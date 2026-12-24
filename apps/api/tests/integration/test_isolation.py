"""ADR-006 client-isolation acceptance tests.

Two kinds of evidence:
1. DATABASE level: queries run directly as ``larkova_app`` with a given execution context.
   These prove PostgreSQL itself refuses cross-client access, independent of the API.
2. API level, each protection layer alone:
   - RLS on, application authorization OFF (the client gate is bypassed),
   - RLS OFF (test-only BYPASSRLS role), application authorization on,
   - both on.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.main
from app.core.config import Settings
from app.core.identity import ExecutionContext, Principal
from app.database.context import bind_context, run_in_context
from app.database.models import RLS_ENFORCED_TABLES, TENANT_TABLES
from app.main import create_app
from app.modules.auth.permissions import client_permissions
from app.modules.clients import access as access_module
from app.modules.clients.access import ResolvedAccess
from app.modules.clients.models import BrandProfile, Client
from tests.integration.conftest import ORIGIN
from tests.integration.factories import (
    create_client,
    create_organization,
    create_user,
    execute,
    fetch,
    grant,
    login,
)

BYPASS_ROLE = "larkova_test_bypass"
BYPASS_PASSWORD = "test-only-bypass-password-not-a-secret"


@dataclass
class World:
    org_a: uuid.UUID
    org_b: uuid.UUID
    owner_a: uuid.UUID
    admin_a: uuid.UUID
    editor_a: uuid.UUID  # client_editor grant on a1 only
    owner_b: uuid.UUID
    a1: uuid.UUID
    a2: uuid.UUID
    a3_no_profile: uuid.UUID
    b1: uuid.UUID


@pytest.fixture
async def world(admin_db: AsyncEngine) -> World:
    org_a = await create_organization(admin_db, "Alpha")
    org_b = await create_organization(admin_db, "Beta")
    owner_a = await create_user(
        admin_db, "owner-a@example.com", organization_id=org_a, role="owner"
    )
    admin_a = await create_user(
        admin_db, "admin-a@example.com", organization_id=org_a, role="admin"
    )
    editor_a = await create_user(
        admin_db, "editor-a@example.com", organization_id=org_a, role="member"
    )
    owner_b = await create_user(
        admin_db, "owner-b@example.com", organization_id=org_b, role="owner"
    )
    a1 = await create_client(admin_db, org_a, "A One")
    a2 = await create_client(admin_db, org_a, "A Two")
    a3 = await create_client(admin_db, org_a, "A Three", with_profile=False)
    b1 = await create_client(admin_db, org_b, "B One")
    await grant(admin_db, org_a, a1, editor_a.user_id, "client_editor")
    return World(
        org_a,
        org_b,
        owner_a.user_id,
        admin_a.user_id,
        editor_a.user_id,
        owner_b.user_id,
        a1,
        a2,
        a3,
        b1,
    )


@pytest.fixture
async def app_engine(live_settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(live_settings.database_url, poolclass=NullPool)
    yield engine
    await engine.dispose()


def ctx(
    user: uuid.UUID, org: uuid.UUID | None, client: uuid.UUID | None = None
) -> ExecutionContext:
    context = ExecutionContext(Principal.user(user, org))
    return context.with_client(client) if client else context


async def visible_profiles(engine: AsyncEngine, context: ExecutionContext | None) -> set[uuid.UUID]:
    async with AsyncSession(engine) as db:
        await bind_context(db, context)
        return set((await db.scalars(select(BrandProfile.client_id))).all())


# =====================================================================================
# 1. Database-level evidence (direct SQL as larkova_app)
# =====================================================================================


async def test_db_grant_holder_sees_only_their_client(
    app_engine: AsyncEngine, world: World
) -> None:
    """#1 at the database: the editor's context for a1 sees a1's data only."""
    assert await visible_profiles(app_engine, ctx(world.editor_a, world.org_a, world.a1)) == {
        world.a1
    }


async def test_db_refuses_client_without_grant_even_with_context_set(
    app_engine: AsyncEngine, world: World
) -> None:
    """#2 at the database: a context pointing at a2 (no grant) yields nothing.

    This is the case where a buggy application sets the wrong client: RLS checks the
    grant itself, so it does not simply trust the context.
    """
    assert await visible_profiles(app_engine, ctx(world.editor_a, world.org_a, world.a2)) == set()


async def test_db_refuses_other_organizations_client(app_engine: AsyncEngine, world: World) -> None:
    assert await visible_profiles(app_engine, ctx(world.owner_a, world.org_a, world.b1)) == set()
    assert await visible_profiles(app_engine, ctx(world.owner_b, world.org_a, world.a1)) == set()


async def test_db_without_context_sees_nothing(app_engine: AsyncEngine, world: World) -> None:
    """#4: no context -> zero rows in every tenant table; writes rejected."""
    async with AsyncSession(app_engine) as db:
        await bind_context(db, None)
        for table in TENANT_TABLES:
            count = await db.scalar(text(f"SELECT count(*) FROM {table}"))  # noqa: S608
            assert count == 0, table
        with pytest.raises(DBAPIError, match="row-level security"):
            await db.execute(
                text(
                    "INSERT INTO brand_profiles (id, organization_id, client_id) "
                    "VALUES (gen_random_uuid(), :o, :c)"
                ),
                {"o": world.org_a, "c": world.a3_no_profile},
            )


async def test_db_malformed_context_fails_closed(app_engine: AsyncEngine, world: World) -> None:
    """#5: a malformed client id raises instead of matching anything."""
    async with AsyncSession(app_engine) as db, db.begin():
        await db.execute(
            text(
                "SELECT set_config('app.organization_id', :o, true), "
                "set_config('app.acting_user_id', :u, true), "
                "set_config('app.client_id', 'not-a-uuid', true)"
            ),
            {"o": str(world.org_a), "u": str(world.owner_a)},
        )
        with pytest.raises(DBAPIError, match="invalid input syntax for type uuid"):
            await db.execute(select(BrandProfile))


async def test_db_write_isolation(app_engine: AsyncEngine, world: World) -> None:
    """#7: inserting or moving data into another client is rejected by WITH CHECK."""
    async with AsyncSession(app_engine) as db:
        await bind_context(db, ctx(world.editor_a, world.org_a, world.a1))
        db.add(BrandProfile(organization_id=world.org_a, client_id=world.a3_no_profile))
        with pytest.raises(DBAPIError, match="row-level security"):
            await db.flush()
    async with AsyncSession(app_engine) as db:
        await bind_context(db, ctx(world.editor_a, world.org_a, world.a1))
        with pytest.raises(DBAPIError, match="row-level security"):
            await db.execute(
                text("UPDATE brand_profiles SET client_id = :other WHERE client_id = :mine"),
                {"other": world.a2, "mine": world.a1},
            )
    assert await visible_profiles(app_engine, ctx(world.owner_a, world.org_a, world.a2)) == {
        world.a2
    }


async def test_db_composite_foreign_keys_block_cross_org_references(
    admin_db: AsyncEngine, world: World
) -> None:
    """#8: even a superuser cannot attach org A data to org B's client (FKs bypass RLS)."""
    with pytest.raises(IntegrityError):
        await execute(
            admin_db,
            "INSERT INTO brand_profiles (id, organization_id, client_id) "
            "VALUES (gen_random_uuid(), :o, :c)",
            o=world.org_a,
            c=world.b1,
        )
    with pytest.raises(IntegrityError):
        await execute(
            admin_db,
            "INSERT INTO client_access_grants (id, organization_id, client_id, "
            "user_id, role) VALUES (gen_random_uuid(), :o, :c, :u, 'client_viewer')",
            o=world.org_a,
            c=world.b1,
            u=world.editor_a,
        )


async def test_db_owner_rule_is_enforced_by_rls(
    app_engine: AsyncEngine, admin_db: AsyncEngine, world: World
) -> None:
    """#16/#17: the owner sees every client of their org; removing ownership removes it."""
    owner_ctx = ctx(world.owner_a, world.org_a, world.a2)
    assert await visible_profiles(app_engine, owner_ctx) == {world.a2}

    await execute(
        admin_db,
        "UPDATE organization_memberships SET role = 'member' WHERE user_id = :u",
        u=world.owner_a,
    )

    assert await visible_profiles(app_engine, owner_ctx) == set()


async def test_db_directory_rule_never_reaches_client_data(
    app_engine: AsyncEngine, world: World
) -> None:
    """ADR-006 Amendment 1: admins see directory rows, never client data."""
    admin_ctx = ctx(world.admin_a, world.org_a, world.a1)
    async with AsyncSession(app_engine) as db:
        await bind_context(db, admin_ctx)
        clients = set((await db.scalars(select(Client.id))).all())
    assert clients == {world.a1, world.a2, world.a3_no_profile}
    assert await visible_profiles(app_engine, admin_ctx) == set()


async def test_db_users_cannot_grant_themselves_access(
    app_engine: AsyncEngine, world: World
) -> None:
    async with AsyncSession(app_engine) as db:
        await bind_context(db, ctx(world.admin_a, world.org_a))
        with pytest.raises(DBAPIError, match="row-level security"):
            await db.execute(
                text(
                    "INSERT INTO client_access_grants (id, organization_id, client_id, user_id, "
                    "role) VALUES (gen_random_uuid(), :o, :c, :u, 'client_manager')"
                ),
                {"o": world.org_a, "c": world.a2, "u": world.admin_a},
            )


# --- Access-assignment visibility (ADR-006 Amendment 2) ------------------------------


async def visible_grants(
    engine: AsyncEngine, context: ExecutionContext
) -> set[tuple[uuid.UUID, uuid.UUID]]:
    async with AsyncSession(engine) as db:
        await bind_context(db, context)
        rows = await db.execute(text("SELECT client_id, user_id FROM client_access_grants"))
        return {(row.client_id, row.user_id) for row in rows}


async def test_db_members_see_only_their_own_grants(
    app_engine: AsyncEngine, admin_db: AsyncEngine, world: World
) -> None:
    viewer = await create_user(
        admin_db, "viewer-a@example.com", organization_id=world.org_a, role="member"
    )
    await grant(admin_db, world.org_a, world.a1, viewer.user_id, "client_viewer")

    as_editor = await visible_grants(app_engine, ctx(world.editor_a, world.org_a))
    as_viewer = await visible_grants(app_engine, ctx(viewer.user_id, world.org_a))

    assert as_editor == {(world.a1, world.editor_a)}
    assert as_viewer == {(world.a1, viewer.user_id)}


async def test_db_managers_owners_and_admins_see_assignments(
    app_engine: AsyncEngine, admin_db: AsyncEngine, world: World
) -> None:
    manager = await create_user(
        admin_db, "manager-a@example.com", organization_id=world.org_a, role="member"
    )
    await grant(admin_db, world.org_a, world.a1, manager.user_id, "client_manager")
    await grant(admin_db, world.org_a, world.a2, world.editor_a, "client_viewer")
    all_in_org = {
        (world.a1, world.editor_a),
        (world.a1, manager.user_id),
        (world.a2, world.editor_a),
    }

    as_manager = await visible_grants(app_engine, ctx(manager.user_id, world.org_a))

    # A client manager sees every assignment of the client they manage, nothing of others.
    assert as_manager == {(world.a1, world.editor_a), (world.a1, manager.user_id)}
    assert await visible_grants(app_engine, ctx(world.owner_a, world.org_a)) == all_in_org
    assert await visible_grants(app_engine, ctx(world.admin_a, world.org_a)) == all_in_org
    assert await visible_grants(app_engine, ctx(world.owner_b, world.org_b)) == set()


async def test_db_demoted_manager_loses_assignment_visibility(
    app_engine: AsyncEngine, admin_db: AsyncEngine, world: World
) -> None:
    manager = await create_user(
        admin_db, "manager-a@example.com", organization_id=world.org_a, role="member"
    )
    await grant(admin_db, world.org_a, world.a1, manager.user_id, "client_manager")
    await execute(
        admin_db,
        "UPDATE client_access_grants SET role = 'client_viewer' WHERE user_id = :u",
        u=manager.user_id,
    )

    assert await visible_grants(app_engine, ctx(manager.user_id, world.org_a)) == {
        (world.a1, manager.user_id)
    }


async def test_rls_reader_role_cannot_log_in_or_bypass(admin_db: AsyncEngine) -> None:
    [row] = await fetch(
        admin_db,
        "SELECT rolcanlogin, rolsuper, rolbypassrls FROM pg_roles "
        "WHERE rolname = 'larkova_rls_reader'",
    )
    assert row == {"rolcanlogin": False, "rolsuper": False, "rolbypassrls": False}
    owned = await fetch(
        admin_db,
        "SELECT p.proname FROM pg_proc p "
        "JOIN pg_roles r ON r.oid = p.proowner WHERE r.rolname = 'larkova_rls_reader'",
    )
    assert owned == [{"proname": "acting_user_manages_client"}]


# --- Pooled connections and jobs (#9, #10, #11) ---------------------------------------


async def test_pooled_connection_never_inherits_context(
    live_settings: Settings, world: World
) -> None:
    """#9: pool of exactly one connection, reused across contexts."""
    engine = create_async_engine(live_settings.database_url, pool_size=1, max_overflow=0)
    try:
        assert await visible_profiles(engine, ctx(world.editor_a, world.org_a, world.a1)) == {
            world.a1
        }
        async with AsyncSession(engine) as db:  # same physical connection, no context
            leftover = await db.scalar(text("SELECT current_setting('app.client_id', true)"))
            assert leftover in (None, "")
            assert (await db.scalars(select(BrandProfile.client_id))).all() == []
        assert await visible_profiles(engine, ctx(world.owner_b, world.org_b, world.b1)) == {
            world.b1
        }
    finally:
        await engine.dispose()


async def test_concurrent_jobs_only_see_their_own_client(
    live_settings: Settings, world: World
) -> None:
    """#10: 50 interleaved jobs through a 3-connection pool via run_in_context."""
    engine = create_async_engine(live_settings.database_url, pool_size=3, max_overflow=0)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    jobs = [
        (ctx(world.editor_a, world.org_a, world.a1), world.a1),
        (
            ExecutionContext(
                Principal.system("test.job", world.org_b, on_behalf_of_user_id=world.owner_b)
            ).with_client(world.b1),
            world.b1,
        ),
    ]

    async def job(index: int) -> None:
        context, expected = jobs[index % 2]

        async def work(db: AsyncSession) -> set[uuid.UUID]:
            await asyncio.sleep(0.005 * (index % 3))  # interleave
            return set((await db.scalars(select(BrandProfile.client_id))).all())

        assert await run_in_context(factory, context, work) == {expected}

    try:
        await asyncio.gather(*(job(i) for i in range(50)))
    finally:
        await engine.dispose()


async def test_failed_job_leaves_no_context_behind(live_settings: Settings, world: World) -> None:
    """#11: a job that fails mid-transaction does not leak its context to the next one."""
    engine = create_async_engine(live_settings.database_url, pool_size=1, max_overflow=0)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def failing(db: AsyncSession) -> None:
        await db.execute(select(BrandProfile))
        raise RuntimeError("job crashed")

    try:
        with pytest.raises(RuntimeError):
            await run_in_context(factory, ctx(world.owner_a, world.org_a, world.a1), failing)
        async with factory() as db:
            assert (await db.scalars(select(BrandProfile.client_id))).all() == []
    finally:
        await engine.dispose()


async def test_system_job_without_delegation_sees_no_client_data(
    live_settings: Settings, world: World
) -> None:
    """A named system job with no on-behalf-of user has no client access (principle A/C)."""
    engine = create_async_engine(live_settings.database_url, poolclass=NullPool)
    factory = async_sessionmaker(engine)

    async def work(db: AsyncSession) -> list[uuid.UUID]:
        return list((await db.scalars(select(BrandProfile.client_id))).all())

    try:
        context = ExecutionContext(Principal.system("test.maintenance", world.org_a)).with_client(
            world.a1
        )
        assert await run_in_context(factory, context, work) == []
    finally:
        await engine.dispose()


# --- Catalog (#13) ----------------------------------------------------------------------


async def test_catalog_every_tenant_table_has_forced_rls(admin_db: AsyncEngine) -> None:
    assert set(RLS_ENFORCED_TABLES) == set(TENANT_TABLES)
    rows = await fetch(
        admin_db,
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
        "(SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policies "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind = 'r' AND (c.relname = ANY(:tables) OR EXISTS ("
        "  SELECT 1 FROM information_schema.columns col WHERE col.table_schema = 'public' "
        "  AND col.table_name = c.relname "
        "  AND col.column_name IN ('client_id', 'organization_id')))",
        tables=list(TENANT_TABLES),
    )
    by_name = {row["relname"]: row for row in rows}
    # Every table carrying tenant columns must be registered as a tenant table...
    assert set(by_name) - {"platform_bootstrap"} == set(TENANT_TABLES)
    # ...and must have RLS enabled, forced, and at least one policy.
    for table in TENANT_TABLES:
        row = by_name[table]
        assert row["relrowsecurity"] and row["relforcerowsecurity"] and row["policies"], table


# =====================================================================================
# 2. API level: each layer alone, for EVERY client-scoped route (#1, #2, #3, #6)
# =====================================================================================


def _client_routes(application: FastAPI) -> list[tuple[str, str]]:
    return sorted(
        (method, context.path)
        for context in iter_route_contexts(application.routes)
        if isinstance(context.route, APIRoute) and "{client_id}" in context.path
        for method in context.methods or ()
    )


BODIES = {
    "PATCH": {"name": "Hijacked"},
    "PUT": {"role": "client_viewer", "positioning": "Hijacked"},
}


def _attack_requests(
    application: FastAPI, world: World, target: uuid.UUID
) -> list[tuple[str, str, dict | None]]:
    requests = []
    for method, path in _client_routes(application):
        url = path.replace("{client_id}", str(target)).replace("{user_id}", str(world.owner_a))
        requests.append((method, url, BODIES.get(method)))
    assert len(requests) >= 8, "client-scoped route discovery is broken"
    return requests


@pytest.fixture
def editor_client(live_settings: Settings) -> Iterator[tuple[TestClient, str]]:
    """The editor (grant on a1 only), signed in on a fresh app."""
    with TestClient(create_app(live_settings), headers={"Origin": ORIGIN}) as client:
        response = login(client, "editor-a@example.com")
        assert response.status_code == 200
        yield client, response.json()["csrf_token"]


def _assert_all_not_found(client: TestClient, csrf: str, requests: list) -> None:  # type: ignore[type-arg]
    for method, url, body in requests:
        response = client.request(method, url, json=body, headers={"X-CSRF-Token": csrf})
        assert response.status_code == 404, f"{method} {url} -> {response.status_code}"


async def test_both_layers_block_identifier_substitution(
    world: World, editor_client: tuple[TestClient, str], admin_db: AsyncEngine
) -> None:
    """#1 + #6: every client-scoped route, other client in same org and in another org."""
    client, csrf = editor_client
    for target in (world.a2, world.b1):
        _assert_all_not_found(client, csrf, _attack_requests(client.app, world, target))  # type: ignore[arg-type]
    await _assert_untouched(admin_db, world)


async def test_rls_alone_blocks_when_application_authorization_is_bypassed(
    world: World,
    editor_client: tuple[TestClient, str],
    monkeypatch: pytest.MonkeyPatch,
    admin_db: AsyncEngine,
) -> None:
    """#2: the client gate is replaced by one that grants everything; RLS must still refuse."""

    async def grant_everything(_db: object, _auth: object, _client_id: uuid.UUID) -> ResolvedAccess:
        return ResolvedAccess("client_manager", "grant", client_permissions("client_manager"))

    monkeypatch.setattr(access_module, "resolve_client_access", grant_everything)
    monkeypatch.setattr(access_module, "resolve_directory_access", grant_everything)
    client, csrf = editor_client

    # Sanity check: with the gate bypassed, the editor's own client is still fully usable.
    own = client.get(f"/api/v1/clients/{world.a1}")
    assert own.status_code == 200

    # With the gate bypassed, the editor's own client lists access, but RLS shows the
    # editor only their own assignment: the database alone hides everyone else's.
    await grant(admin_db, world.org_a, world.a1, world.admin_a, "client_viewer")
    listed = client.get(f"/api/v1/clients/{world.a1}/access").json()
    assert {e["user_id"] for e in listed if e["basis"] == "grant"} == {str(world.editor_a)}

    for target in (world.a2, world.b1):
        requests = _attack_requests(client.app, world, target)  # type: ignore[arg-type]
        # Routes also guarded by an ORGANIZATION permission (archive, access management)
        # are stopped before the database by that check; data routes must reach RLS.
        org_guarded = ("/access", "/archive")
        data = [r for r in requests if not any(part in r[1] for part in org_guarded)]
        management = [r for r in requests if any(part in r[1] for part in org_guarded)]
        _assert_all_not_found(client, csrf, data)
        for method, url, body in management:  # blocked by org permission and grant policies
            response = client.request(method, url, json=body, headers={"X-CSRF-Token": csrf})
            assert response.status_code in (403, 404), f"{method} {url} -> {response.status_code}"
    await _assert_untouched(admin_db, world)


@pytest.fixture
async def bypass_role(admin_db: AsyncEngine) -> AsyncIterator[None]:
    """Test-only role with BYPASSRLS and the app role's privileges. Dropped afterwards."""
    await execute(admin_db, f"DROP ROLE IF EXISTS {BYPASS_ROLE}")
    await execute(
        admin_db,
        f"CREATE ROLE {BYPASS_ROLE} LOGIN BYPASSRLS PASSWORD "
        f"'{BYPASS_PASSWORD}' IN ROLE larkova_app",
    )
    yield
    await execute(admin_db, f"DROP ROLE IF EXISTS {BYPASS_ROLE}")


async def test_application_alone_blocks_when_rls_is_disabled(
    world: World,
    live_settings: Settings,
    bypass_role: None,
    monkeypatch: pytest.MonkeyPatch,
    admin_db: AsyncEngine,
) -> None:
    """#3: the API connects with a BYPASSRLS role; application authorization must still refuse."""
    bypass_url = live_settings.database_url.set(username=BYPASS_ROLE, password=BYPASS_PASSWORD)
    monkeypatch.setattr(
        app.main,
        "create_engine",
        lambda _settings: create_async_engine(bypass_url, poolclass=NullPool),
    )

    with TestClient(create_app(live_settings), headers={"Origin": ORIGIN}) as client:
        response = login(client, "editor-a@example.com")
        csrf = response.json()["csrf_token"]
        # Confirm RLS really is off for this connection: the API sees every client's rows.
        assert (
            client.get("/api/v1/health/ready").json()["checks"]["database_security"]
            == "unavailable"
        )
        for target in (world.a2, world.b1):
            _assert_all_not_found(client, csrf, _attack_requests(client.app, world, target))  # type: ignore[arg-type]
    await _assert_untouched(admin_db, world)


async def _assert_untouched(admin_db: AsyncEngine, world: World) -> None:
    """No attack request changed anything (profiles, names, grants)."""
    rows = await fetch(
        admin_db,
        "SELECT positioning FROM brand_profiles WHERE client_id = ANY(:ids)",
        ids=[world.a2, world.b1],
    )
    assert all(row["positioning"] != "Hijacked" for row in rows)
    names = await fetch(admin_db, "SELECT name FROM clients WHERE name = 'Hijacked'")
    assert names == []
    grants = await fetch(
        admin_db, "SELECT client_id FROM client_access_grants WHERE user_id = :u", u=world.owner_a
    )
    assert grants == []
