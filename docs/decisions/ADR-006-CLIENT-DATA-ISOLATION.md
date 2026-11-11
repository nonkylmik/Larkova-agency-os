# ADR-006: Client data isolation with PostgreSQL Row-Level Security and application authorization

- **Status:** Accepted (owner approval 2026-11-11)
- **Date:** 2026-11-11
- **Deciders:** Project owner; Principal Software Architect (AI-assisted)
- **Supersedes:** — (makes Row-Level Security mandatory; DATA_ARCHITECTURE.md §4 listed it as optional)

## Context

Client isolation is a **security boundary**, not a UI filter. A user authorised for Client A
must not reach Client B's data by changing an identifier, through an application bug, through
a missing filter, or through a pooled connection that still carries another context.

The owner approved two independent layers, application authorization (ADR-005) and
PostgreSQL Row-Level Security (RLS), with these requirements:

- A dedicated application database role that owns no tables, is not a superuser, and has no `BYPASSRLS`.
- `FORCE ROW LEVEL SECURITY` on client-scoped tables.
- Client context passed **transaction-locally**, never as persistent connection state.
- Missing or invalid context **fails closed**.
- Each layer tested on its own, plus background workers and database jobs.

## Decision

### 1. Database roles

| Role | Used by | Properties |
| --- | --- | --- |
| Bootstrap admin (`POSTGRES_USER`) | One-off role creation only (dev/CI container superuser; managed-DB admin in cloud) | Never used by the application, migrations or workers. |
| `larkova_migrator` | Alembic | `LOGIN NOSUPERUSER NOBYPASSRLS`; **owns** schema objects; runs DDL. |
| `larkova_app` | API and (from M2a) workers | `LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE`; owns nothing; `SELECT/INSERT/UPDATE/DELETE` on application tables; `INSERT/SELECT` only on `audit_logs`; no `TRUNCATE`, `REFERENCES`, `TRIGGER` or DDL. |

- Privileges are granted through `ALTER DEFAULT PRIVILEGES FOR ROLE larkova_migrator`, so new
  tables are covered automatically; `audit_logs` grants are narrowed explicitly.
- `CREATE` on schema `public` is revoked from `PUBLIC`.
- An idempotent bootstrap script creates the roles; passwords come from new environment
  variables (`POSTGRES_MIGRATOR_PASSWORD`, `POSTGRES_APP_PASSWORD`). The Compose `migrate`
  service runs bootstrap → migrations; the API connects as `larkova_app`.
- `FORCE ROW LEVEL SECURITY` also applies to the owner, so a misconfiguration that connects the
  app as `larkova_migrator` still cannot bypass policies. Cross-client data migrations must
  therefore iterate clients with an explicit context, one at a time. No role with
  `BYPASSRLS` exists outside the test suite.

### 2. Startup safety check (fail closed: ADR-003 principle C)

On startup, and as part of `/health/ready`, the API verifies its own database role:
not superuser, not `BYPASSRLS`, owns no table in the application schema, and every table in
the tenant-table registry has `relrowsecurity` and `relforcerowsecurity` enabled. Any
failure → readiness `not_ready` and an error log. In `staging`/`production` the API refuses
to start.

### 3. Context propagation (transaction-local only)

The `ExecutionContext` (ADR-003) is attached to the SQLAlchemy session. A session
`after_begin` event writes it into the transaction with
`set_config(name, value, is_local => true)` at the start of **every** transaction:

| Setting | Value |
| --- | --- |
| `app.organization_id` | principal's organization |
| `app.client_id` | the single client in context, or unset |
| `app.principal_kind` | `user` / `system` / `agent` |
| `app.acting_user_id` | the user, or the user on whose behalf a system or agent principal acts |

- Because the values are transaction-local, `COMMIT`/`ROLLBACK` erases them; a connection
  returned to the pool (which rolls back on return) carries **no** context.
- A new transaction in the same request (after a commit) is re-populated by the event hook,
  never by hand.
- Session-level `SET` / `set_config(..., false)` for `app.*` is forbidden; a test scans the
  codebase and fails on any occurrence.

### 4. Policies

Helper functions in a dedicated `app` schema (owned by the migrator, not writable by the app role):

```sql
-- Unset or empty -> NULL (fails closed). A malformed value raises an error (also fails closed).
app.current_client_id()        = NULLIF(current_setting('app.client_id', true), '')::uuid
app.current_organization_id()  = NULLIF(current_setting('app.organization_id', true), '')::uuid
app.current_acting_user_id()   = NULLIF(current_setting('app.acting_user_id', true), '')::uuid
app.client_access_allowed()    -- true only if the acting user holds a grant on
                               -- app.current_client_id() in app.current_organization_id(),
                               -- or is an active owner of that organization (approved owner rule)
```

**Client-scoped tables** (M1: `brand_profiles`; later every table with `client_id`):

```sql
ALTER TABLE brand_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE brand_profiles FORCE ROW LEVEL SECURITY;
CREATE POLICY client_isolation ON brand_profiles
  USING      (client_id = app.current_client_id() AND (SELECT app.client_access_allowed()))
  WITH CHECK (client_id = app.current_client_id() AND (SELECT app.client_access_allowed()));
```

The policy checks the **grant itself**, not only "client_id equals context". So RLS is an
independent layer: even if a buggy endpoint set Client B's context for a user who only has
access to Client A, the database returns nothing. The `(SELECT …)` wrapper makes PostgreSQL
evaluate the access check once per statement rather than once per row.

**Organization-scoped tables** (`clients`, `client_access_grants`, `organization_memberships`,
`audit_logs`): `organization_id = app.current_organization_id()`, with additional row rules:
`clients` rows are visible only when the acting user holds a grant on that client or is an
active owner of the organization; memberships are also visible for `user_id = acting user` (needed before an
organization is selected at login).

**Global identity tables** (`users`, `user_sessions`, setup tokens) have no tenant column and
no RLS. Only the auth service accesses them, by token hash or normalised email.

### 5. Schema rules that close known RLS gaps

- **Composite foreign keys** `(client_id, x_id) → parent(client_id, id)` for every reference
  between client-scoped tables, so a row can never reference another client's row
  (FK checks bypass RLS).
- **Uniqueness scoped per client or organization** (e.g. `UNIQUE (organization_id, slug)`),
  so unique-violation errors cannot reveal another tenant's data.
- **Views** must be `WITH (security_invoker = true)`; otherwise they run with the owner's rights.
- Policy helper functions use a fixed `search_path` and schema-qualified names.
- No `SECURITY DEFINER` functions outside the `app` schema helpers, which are reviewed individually.
- A **catalog test** fails if any table with a `client_id` column lacks forced RLS and a policy,
  so a new table cannot silently skip isolation.

### 6. Background workers and database jobs

There are no workers in M1. The rules are fixed now and tested with an M1 job harness
(`run_in_context(context, fn)`, used by the CLI and tests); M2a must reuse it:

- A job builds its `ExecutionContext` **from its task record**, never from the connection,
  the previous job, or process state.
- Each job uses its own session and transaction(s); context is applied by the same `after_begin` hook.
- Delegated permissions are re-evaluated at execution time (ADR-003 rule 3).

## Security acceptance tests (M1)

Run against real PostgreSQL in CI. "RLS disabled" runs use a **test-only** `BYPASSRLS` role
created by the test fixture and dropped afterwards; "app authorization disabled" runs override
the authorization dependency to skip the grant check while still setting the requested context.

| # | Configuration | Scenario | Expected |
| --- | --- | --- | --- |
| 1 | RLS on, app authz on | User with Client A grant requests Client B resources | `404`, no B data |
| 2 | RLS on, **app authz off** | Same request; context is set to B by the bypassed dependency | `404` / zero rows (RLS blocks alone) |
| 3 | **RLS off**, app authz on | Same request | `404` (application blocks alone) |
| 4 | RLS on, no client context | Direct queries as `larkova_app` on client-scoped tables | zero rows; writes rejected |
| 5 | RLS on, malformed context | `app.client_id = 'not-a-uuid'` | statement error, no rows |
| 6 | Identifier substitution | For **every** client-scoped route (enumerated automatically): B's `client_id` in A's session, and B's resource IDs under A's `client_id` path | `404` |
| 7 | Write isolation | Insert/update a row with B's `client_id` under A's context | rejected by `WITH CHECK` |
| 8 | Cross-client reference | Row for A referencing B's row | rejected by composite FK |
| 9 | Pool reuse | Pool size 1: transaction as A, commit; next transaction with no context, then as B | no context → zero rows; B sees only B |
| 10 | Concurrency | 50 concurrent jobs alternating A/B through a small pool via `run_in_context` | every job sees only its own client's rows |
| 11 | Job failure | Job raises mid-transaction; next job on the same connection | no inherited context |
| 12 | Role safety | App role is superuser / `BYPASSRLS` / table owner (test DB only) | readiness `not_ready`; startup refused in production mode |
| 13 | Catalog | Every `client_id` table has forced RLS and a policy | pass |
| 14 | Audit immutability | `UPDATE`/`DELETE` on `audit_logs` as `larkova_app` | permission denied |
| 15 | No session-level context | Code scan for session-level `app.*` settings | none found |
| 16 | Owner path | Owner requests a client of their organization; then another organization's client | allowed and audited (`access_basis = owner`) / `404` |
| 17 | Owner path enforced by RLS | Owner membership removed directly in the database, app authorization off, request repeated | zero rows |
| 18 | No principal | `run_in_context` called without a principal or organization | rejected before any SQL executes |

## Alternatives considered

| Option | Why not |
| --- | --- |
| Application filtering only | A single missing `WHERE client_id = …` exposes data; no defence in depth. |
| RLS policy checking only `client_id = context` | Not independent: a bug that sets the wrong context passes straight through. |
| Schema-per-client or database-per-client | Strong isolation but heavy migrations and pooling at many clients; overkill now. Can be revisited for clients with contractual isolation requirements. |
| Session-level `SET app.client_id` | Leaks through pooled connections. |
| App connects as table owner without `FORCE` | Owner bypasses RLS silently. |

## Consequences

- Every client-scoped query pays a small policy cost (indexed `client_id`, once-per-statement access check).
- Migrations need the migrator role; cross-client data migrations must iterate per client.
- Local developers with an M0 database volume must recreate it once (`docker compose down -v`)
  or run the bootstrap script, because the new roles did not exist before. This is documented in the M1 README update.
- New environment variables: `POSTGRES_MIGRATOR_USER/PASSWORD`, `POSTGRES_APP_USER/PASSWORD`.

## Limits (stated honestly)

RLS protects against **application bugs** (missing filters, wrong identifiers, wrong context,
connection reuse). It does not protect against an attacker who can run arbitrary SQL as
`larkova_app`, since such an attacker could set any context. That threat is addressed by input
validation, no raw SQL from user input, least-privilege roles and secret management.

## Amendment 1 (owner decision, 2026-11-11): client directory visibility

ADR-005 lets organization admins create clients and manage client access, but §4 above hid
`clients` rows from anyone without a grant or owner role, so admins could not see the clients
they administer. Resolution:

- Holders of `client_access:manage` (owners and admins) may see the **client directory**: the
  `clients` row (id, name, slug, status), in both the application and the RLS policy on `clients`.
- **Client data** (brand profiles and every later client-scoped table) still requires an explicit
  grant or the owner rule. The directory rule never extends to client data tables.
- Isolation tests cover both: an admin without a grant can list and manage a client's access,
  but receives `404` and zero rows for its client data.

## Amendment 2 (owner decision, 2026-11-11): restricted visibility of access assignments

`client_access_grants` rows were readable by every member of the organization. They are now
visible only to: the user the grant belongs to; owners and admins; and users holding a
`client_manager` grant on the same client.

**Mechanism (no recursion, no BYPASSRLS).** The rule "is the acting user a client manager of
this client?" must read the grants table from inside the grants policy. A policy that does so
directly recurses (verified in PostgreSQL 18: `stack depth limit exceeded`). Therefore:

- A new **non-login** role `larkova_rls_reader` (`NOLOGIN NOSUPERUSER NOBYPASSRLS`), created by
  the bootstrap, owns exactly one `SECURITY DEFINER` function,
  `app.acting_user_manages_client(client_id)`, with a fixed `search_path`.
- The reader role's **only** policy on `client_access_grants` exposes the acting user's own rows in
  the current organization, so the function can never observe other users' assignments and never
  re-enters the application policy.
- The application policies on `client_access_grants` are scoped `TO larkova_app, larkova_migrator`.
- The reader holds `SELECT` on three tables only; it received `CREATE` on schema `app` solely for
  the ownership transfer, revoked in the same migration (`0005`).

The statement in §1 stands: no role with `BYPASSRLS` exists outside the test suite.

**Tests (database level, as `larkova_app`):** members see only their own grants; a client manager
sees all grants of the client they manage and none of other clients; owners and admins see all
grants in their organization; other organizations see none; a demoted manager loses visibility
immediately; the reader role cannot log in, cannot bypass RLS and owns only that function.
**API level with the application gate bypassed:** the access listing shows only the caller's own
assignment, proving RLS enforces the rule on its own.
