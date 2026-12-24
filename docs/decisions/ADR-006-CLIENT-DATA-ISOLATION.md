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

## Amendment 3 (accepted by the owner, 2026-11-11; implementation not yet authorized): task tables, scheduler identity and provisioning

Context: ADR-009 adds five client-scoped tables and a scheduler that must find stale work across
all clients without being able to read client content. Under forced RLS a process without an acting
user sees no client rows, so the scheduler needs a narrowly privileged path. This amendment defines
that path, the provisioning that creates it, and the assertions that keep it narrow. The behaviours
cited were verified on PostgreSQL 18.6 during planning (proposal revisions 6–10) and during this
revision, on disposable instances; the Stage 2–5 tests re-establish each of them. §1's statement
that no role with `BYPASSRLS` exists outside the test suite still holds. Decision numbers:
[M2A-DECISION-REGISTER.md](M2A-DECISION-REGISTER.md).

### A3.0 Clarification of §4 (documentation only; no behaviour change)

§4 summarises `app.client_access_allowed()` as "holds a grant … or is an active owner". The
implemented helpers (migration `0004`) are stricter, and this is the binding definition:

- `app.acting_user_has_org_role(roles)`: a membership in the current organization for the acting
  user with `organization_memberships.status = 'active'` **and** `users.status = 'active'` **and**
  a role in `roles`.
- `app.acting_user_has_grant(client)`: a grant on the client in the current organization for the
  acting user, joined to that user's membership with `status = 'active'` **and** the user with
  `status = 'active'`.
- `app.client_access_allowed()`: a client is in context **and** (owner by the first helper **or**
  a grant by the second).

So a disabled user, or a user whose membership is suspended or removed, is refused by RLS even if a
grant row survives. M1 has no test exercising these status conditions **at the database level**;
M2a Stage 2 adds them (A3.7). The accepted M1 sections are not edited.

### A3.1 New tenant tables

`tasks`, `task_events`, `task_executions`, `task_execution_steps`, `usage_entries`: each carries
`organization_id` and `client_id`, has RLS **enabled and forced** with the same `client_isolation`
condition as `brand_profiles` (§4), and uses composite foreign keys (`(client_id, task_id) →
tasks(client_id, id)`, and so on). `task_events`, `task_execution_steps` and `usage_entries` are
append-only for `larkova_app` (`INSERT`/`SELECT` only). The catalog test (§5) covers them
automatically. **Every policy on these five tables is scoped to named roles** (`TO larkova_app,
larkova_migrator` for the application policies; `TO larkova_task_dispatcher` for the dispatcher's),
never `TO PUBLIC`, so no policy applies to a role it was not written for.

### A3.2 Database identities

| Role | Login | Membership | Privileges |
| --- | --- | --- | --- |
| `larkova_app` (existing) | yes | unchanged | no `USAGE` on schema `dispatch`; no `EXECUTE` on any `dispatch.*` function |
| `larkova_scheduler` (new) | yes | **member of no role**; no committed `SET`/`INHERIT` membership on it | `CONNECT` explicit on the application database (and effective through `PUBLIC` on maintenance databases, permitted); **no effective `TEMPORARY` or `CREATE` on any connectable database**; `USAGE` on `dispatch`; `EXECUTE` on the two definer functions only; **no table privileges**; owns nothing; `NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT` |
| `larkova_task_dispatcher` (new) | **no** | no committed `SET`/`INHERIT` membership on it | owns the three `dispatch` functions; `USAGE` on `dispatch` (no `CREATE`); `USAGE` on `public`; column grants below; `NOSUPERUSER NOBYPASSRLS NOINHERIT` |

`POSTGRES_SCHEDULER_PASSWORD` is given only to the `migrate` and `scheduler` containers.

### A3.3 Schema `dispatch`, functions and policies

Schema `dispatch` is owned by the migrator; `REVOKE ALL FROM PUBLIC`; `USAGE` for exactly
`larkova_scheduler` and `larkova_task_dispatcher`. (The dispatcher needs `USAGE` because the trigger
calls the helper while running as the dispatcher; `larkova_app` never needs it.)

| Function | Type (after finalize) | `EXECUTE` |
| --- | --- | --- |
| `dispatch.claim_due_dispatches(p_limit, p_sweep_id)` | `SECURITY DEFINER`, volatile | owner and `larkova_scheduler` |
| `dispatch.recover_expired_leases(p_limit, p_sweep_id)` | `SECURITY DEFINER`, volatile | owner and `larkova_scheduler` |
| `dispatch.creator_has_client_access(user, org, client)` | `SECURITY INVOKER`, `STABLE` | owner only |

All three: `search_path = pg_catalog, pg_temp`, schema-qualified names, no `PUBLIC` access. Both
definer functions begin with `IF current_setting('transaction_isolation') <> 'read committed' THEN
RAISE … USING ERRCODE = 'invalid_transaction_state'`. They loop over candidates locked with
`FOR UPDATE SKIP LOCKED`, re-check every condition with `clock_timestamp()` **after** each lock, and
decide each transition in a single statement (for example `UPDATE … SET status='failed' … WHERE
id = :id AND status='queued' AND NOT dispatch.creator_has_client_access(…)`). They return pointer
columns only (`task_id`, `organization_id`, `client_id`, `created_by_user_id`,
`dispatch_generation`; recovery also `outcome`). **No exception handler:** any error, including a
trigger rejection, aborts the whole pass, the pass is retried at the next interval on fresh
snapshots, and no messages are sent for an aborted pass (D26).

**The access helper (exact definition).** `dispatch.creator_has_client_access(p_user, p_org,
p_client)` returns true if, and only if: `users.status = 'active'` for `p_user`; **and** an
`organization_memberships` row (`p_org`, `p_user`) has `status = 'active'`; **and** either that
membership's role is `owner`, or a `client_access_grants` row (`p_org`, `p_client`, `p_user`)
exists. (That the client belongs to `p_org` is already guaranteed by the task row's composite
foreign key `(organization_id, client_id) → clients`, so the helper needs no access to `clients`.)
This is the same rule as A3.0 and ADR-009 §1, with
the user, organization and client passed as arguments instead of read from the context. A test
proves equivalence with `app.client_access_allowed()` on every combination (A3.7).

**RLS semantics this design relies on (verified on PostgreSQL 18.6):**

1. With an `UPDATE` policy but **no applicable `SELECT` policy**, an `UPDATE … WHERE` silently
   affects **zero rows** (exit status 0).
2. When an `UPDATE` reads existing rows, the **updated** row must also satisfy the role's `SELECT`
   policies: with `SELECT USING (status = 'running')` and `UPDATE … WITH CHECK (status = 'lost')`,
   every `running → lost` update **fails** ("new row violates row-level security policy"), even
   without `RETURNING`. Each `SELECT` policy therefore admits the **target** states as well as the
   source states.
3. An `UPDATE` of a row outside its `USING` condition silently affects zero rows.

Consequently the `dispatch` functions **assert the row count of every statement** and raise on any
unexpected count (aborting the pass, D26), and use `RETURNING` only on statements whose resulting
rows are admitted by the `SELECT` policy.

**Complete privilege and policy matrix for `larkova_task_dispatcher`** (this role has no other
privilege on any table; there are no `DELETE` privileges and no `INSERT`/`DELETE` policies beyond
those listed):

| Table | Privileges (column-level) | `SELECT` policy | `UPDATE` `USING` | `UPDATE` `WITH CHECK` | `INSERT` `WITH CHECK` |
| --- | --- | --- | --- | --- | --- |
| `tasks` | `SELECT` and `UPDATE` on scheduling columns only: `id`, `organization_id`, `client_id`, `created_by_user_id`, `status`, `attempt_count`, `max_attempts`, `scheduled_for`, `last_dispatched_at`, `dispatch_generation`, `last_event_seq`, `lease_token`, `lease_owner`, `lease_expires_at`, `cancel_requested_at`, `error_code`, `error_message`, `finished_at`, `updated_at` (`UPDATE` on the mutable subset only). **No privilege on `payload`, `result`, `title`** or any other column. | `status IN ('queued','running','failed','cancelled')` (sources and targets of its transitions; `succeeded` rows are never visible) | `status IN ('queued','running')` | `status IN ('queued','failed','cancelled')` | — (no `INSERT`) |
| `task_executions` | `SELECT (id, task_id, organization_id, client_id, status, lease_token)`; `UPDATE (status, finished_at, error_code)` | `status IN ('running','lost')` | `status = 'running'` | `status = 'lost'` | — |
| `task_events` | `INSERT` on the event columns only; no `SELECT` (sequences come from `tasks.last_event_seq`) | — (none; inserts use no `RETURNING`) | — | — | `actor_kind = 'system' AND actor_id = 'tasks.scheduler' AND event_type IN ('dispatched','retry_scheduled','lost','failed','cancelled')` |
| `audit_logs` | `INSERT` only | — (none; no `RETURNING`) | — | — | `actor_kind = 'system' AND actor_id = 'tasks.scheduler' AND action IN ('task.orphan_failed','task.lease_expired') AND organization_id IS NOT NULL` |
| `client_access_grants` | `SELECT (organization_id, client_id, user_id)` | `true` (limited by the column grant) | — | — | — |
| `organization_memberships` | `SELECT (organization_id, user_id, role, status)` | `true` (limited by the column grant) | — | — | — |
| `users` (no RLS) | `SELECT (id, status)` | n/a | — | — | — |

**How the matrix applies to an `UPDATE`** (point 2 above): the **old row** must satisfy the
`SELECT` policy **and** `UPDATE USING`; the **new row** must satisfy `UPDATE WITH CHECK` **and** the
`SELECT` policy. For `task_executions`: old row `running` (in `SELECT`, equals `USING`) → new row
`lost` (equals `WITH CHECK`, in `SELECT`). Every other source state is invisible or outside `USING`
(zero rows, which the row-count assertion turns into an error); every other target state violates
`WITH CHECK` (error). For `tasks`: old row `queued` or `running`; new row `queued`, `failed` or
`cancelled`; the trigger then admits only the specific transitions of ADR-009 §2.

The trigger (ADR-009 §2) further restricts which transitions these updates may make. Any statement
referencing `payload`, `result` or `title`, including inside a `dispatch` function, fails with
SQLSTATE 42501, because the function runs with the dispatcher's privileges (tested).

**`PUBLIC`-scoped M1 policies (D39).** Permissive policies apply to every role they name, and M1's
policies on `audit_logs` and `organization_memberships` are scoped to `PUBLIC` (migration `0004`).
A policy only matters for a role that also holds the corresponding privilege. For the dispatcher:

| M1 policy | Dispatcher privilege | Effect on the dispatcher |
| --- | --- | --- |
| `organization_memberships.tenant_read` (`SELECT`) | `SELECT` (four columns) | OR-ed with its own `USING (true)`: adds nothing |
| `organization_memberships` write policies | none | none |
| `audit_logs.tenant_read` (`SELECT`) | none | none |
| **`audit_logs.tenant_write` (`INSERT`)** | **`INSERT`** | **`WITH CHECK (organization_id IS NOT DISTINCT FROM app.current_organization_id())`. The scheduler sets no organization context, so this would let the dispatcher insert audit rows with a NULL organization and any action, bypassing its own policy above.** |

**D39 (approved by the owner, 2026-11-11: principle and the exact SQL below).** Only
`audit_logs.tenant_write` is changed. `audit_logs.tenant_read` is left as is, because the dispatcher
holds no `SELECT` on `audit_logs` and re-scoping it would change an M1 object for no effect.

```sql
-- migration 0008, upgrade (run as larkova_migrator, the table owner)
ALTER POLICY tenant_write ON audit_logs TO larkova_app, larkova_migrator;
-- downgrade
ALTER POLICY tenant_write ON audit_logs TO PUBLIC;
```

The policy's `WITH CHECK` expression is unchanged; only its role list changes. This is the
technique migration `0005` used for `client_access_grants`.

**Effect on M1 audit behaviour:** none for the roles that write audit rows. `larkova_app` (API, CLI,
and from M2a the worker) and `larkova_migrator` keep exactly the same insert rule, including M1's
NULL-organization pre-authentication events (login and setup attempts), which are inserted with no
organization in context. The bootstrap superuser is unaffected (superusers bypass RLS). The
`larkova_rls_reader` role holds no `audit_logs` privilege, so it is unaffected. The only role whose
effective rule changes is `larkova_task_dispatcher`: after D39 its inserts must satisfy its own
policy alone.

**D39 regression tests:**

1. `pg_policies` shows `tenant_write` on `audit_logs` with roles exactly `{larkova_app,
   larkova_migrator}` and an unchanged `WITH CHECK` expression; `tenant_read` unchanged (`{public}`).
2. As `larkova_app`: an insert with the organization in context succeeds; a NULL-organization
   pre-authentication insert with no organization in context succeeds; an insert for another
   organization fails. Same results before and after the migration.
3. As `larkova_migrator`: the same three cases, with the same results before and after.
4. The complete M1 audit test suite passes unchanged after the migration.
5. As `larkova_task_dispatcher` (rolled-back superuser `SET ROLE` in the isolated test database):
   a NULL-organization insert fails, an insert with any action other than `task.orphan_failed` or
   `task.lease_expired` fails, and an insert with another actor fails. A valid `tasks.scheduler`
   insert with an organization succeeds.
6. Downgrade restores `{public}`, and test 2 still passes after the downgrade.
7. **Privilege inventory.** The two tiers of assertion A11 (A3.6) are computed and must match
   exactly: **direct** insert capability is held by exactly the superusers, `larkova_migrator`,
   `larkova_app` and `larkova_task_dispatcher`; the only **indirect** path is
   `larkova_scheduler` calling the two approved `dispatch` functions. Any other role, function, view
   or rule fails the test with its name and path. This backs the statement that only the
   dispatcher's behaviour changes with an inventory rather than an assumption about which roles
   exist. The test runs the inventory as `larkova_app` **and** as `larkova_scheduler`, and asserts
   identical results and unchanged privileges for both.

This widens §5's rule "No `SECURITY DEFINER` functions outside the `app` schema helpers" to
include the two reviewed definer functions in schema `dispatch` (D18). An allow-list catalog test
enforces the complete set.

### A3.4 Snapshot behaviour and READ COMMITTED (normative)

**Precondition:** the guarantees below hold **only under READ COMMITTED**, which is enforced by the
scheduler and worker engines (explicit setting plus startup assertion), by both dispatch functions,
and by the trigger's dispatcher branches (ADR-009 §2). A role-level isolation default is set only
for convenience and is not relied on.

Under READ COMMITTED (verified):

1. A `STABLE` function uses the snapshot of the statement that calls it.
2. Each statement of the volatile PL/pgSQL trigger function, including its `IF` expression, takes a
   **new** snapshot when it starts.
3. So in a scheduler transition `UPDATE`, the `WHERE` helper call uses the `UPDATE`'s snapshot S_u
   and the trigger's helper call uses a later snapshot S_t; a commit landing between them is seen by
   S_t but not S_u.
4. A `WHERE` result evaluated before a row-lock wait is kept after the wait, even across an
   EvalPlanQual re-check; therefore every decision is made after the row lock is held.
5. Under REPEATABLE READ the trigger's helper does **not** see a grant committed after the
   transaction's first snapshot; hence the requirement.

**Guaranteed:** `queued → failed` commits only if both S_u and S_t, each taken after the row lock,
found no access. The trigger sees a grant **if, and only if, its commit is visible to S_t**; a grant
not yet visible is ordered after the failure (decisions are not retroactive). When the trigger sees
access it raises 23514 and the whole pass rolls back. The trigger's check is defence in depth against
a defective scheduler function; the system does not rely on it to detect re-grants.

**Concurrent revocation:** a dispatch is a pointer and confers no authority. Execution authority is
decided later on fresh snapshots: at claim (RLS and the application check), in every unit of work,
and at every lease renewal. A revocation committed after the scheduler's check therefore produces no
attempt and no handler run, and a later pass fails the task; one committed during a run returns no
client data to any later snapshot, and stops the run nominally within one renewal interval (20 s),
at most within the lease duration (60 s) (ADR-009 §6a).

### A3.5 Provisioning

**P-INV (D29).** The bootstrap administrator is a superuser, or holds `ADMIN OPTION`, as an
admin-only membership (`admin_option`, no `inherit`, no `set`), on every managed role:
`larkova_migrator`, `larkova_app`, `larkova_rls_reader`, `larkova_scheduler`,
`larkova_task_dispatcher`. It is never assumed, and it is checked differently for the two cases:

| Case | Check | How the authority arises |
| --- | --- | --- |
| **The role already exists** | Before any change: `rolsuper(current_user) OR pg_has_role(current_user, role, 'MEMBER WITH ADMIN OPTION')` | The admin created it earlier (PostgreSQL 16+ adds the admin-only row automatically), or a holder of authority over it (provider/superuser, or its creating admin) ran once `GRANT <role> TO <admin> WITH ADMIN OPTION, INHERIT FALSE, SET FALSE`. Without it, M1's own `ALTER ROLE … PASSWORD` already fails on an existing role (verified); the check makes that explicit and explained. |
| **The role does not exist yet** (for example `larkova_scheduler` and `larkova_task_dispatcher` on the first M2a bootstrap) | Before any change: `rolsuper(current_user) OR rolcreaterole(current_user)`. After creating it, **inside the same transaction**: the admin holds exactly an admin-only membership on it (no `inherit`, no `set`). | Bootstrap creates it after `SET LOCAL createrole_self_grant = ''`. That parameter is user-settable; if it were `set, inherit`, PostgreSQL would also give the creator a standing `SET`/`INHERIT` membership (verified). Pinning it empty yields exactly the admin-only row (verified). `CREATE ROLE` is transactional, so a later failure leaves no role and no membership row (verified). |

**Database ACL authority (D27′, D32)** is a separate authority: changing a database's `PUBLIC`
privileges requires acting as its owner (`rolsuper OR pg_has_role(current_user, datdba, 'USAGE')`).
`CREATEROLE` and P-INV confer none. A `REVOKE` without that authority does **not** fail: PostgreSQL
emits only a warning, exits 0, changes nothing for `PUBLIC`, and still rewrites the database's ACL
(verified). Bootstrap therefore never issues one without the preflight.

**PUBLIC privileges cannot be withheld from a single role** (privileges are additive). Denying the
scheduler `TEMPORARY` on a database requires removing it from `PUBLIC` there. `pg_hba.conf` rules
and per-role database settings were considered and rejected (not catalog-verifiable / session-
overridable).

**Bootstrap, in one transaction:**

| Step | Action | On failure |
| --- | --- | --- |
| 1 | P-INV check for **existing** managed roles (`ADMIN OPTION`), and `CREATEROLE` (or superuser) authority for **missing** ones | raise; no change |
| 1b | `SET LOCAL createrole_self_grant = ''`; create each missing managed role with its fixed attributes (`larkova_scheduler`: `LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT`, password from `POSTGRES_SCHEDULER_PASSWORD`; `larkova_task_dispatcher`: `NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT`); verify the admin's membership on each new role is exactly admin-only (A9). The roles now exist for steps 2b–7. | raise → rollback (role creation is undone) |
| 2 | Inventory application database(s) (`POSTGRES_DB`, plus `_test` when bootstrapping tests) and every database with `datallowconn`, with OIDs | — |
| 2b | **Scheduler privilege-source check (D34, D35).** From `aclexplode(coalesce(datacl, acldefault('d', datdba)))`, list every entry granting `TEMPORARY` or `CREATE` that reaches the scheduler: direct; `PUBLIC` (with grantor); through roles g with `pg_has_role(scheduler, g, 'USAGE')` or `'SET'`; plus superuser status and `datdba`. **Non-application databases:** the only permitted source is a `PUBLIC` **`TEMPORARY`** entry granted by the owner; **any `CREATE` source fails**. **Application databases:** `PUBLIC` entries granted by the owner (removed by `REVOKE ALL … FROM PUBLIC`) and the scheduler's explicit `CONNECT` from bootstrap; anything else fails, including a `PUBLIC` grant by a non-owner (not removed by the owner's revoke, verified). | raise **before any change**, with a diagnostic per database (privilege, source type, grantee, grantor, why it cannot be removed). Bootstrap never removes grants or memberships it did not create, and never revokes `CREATE`. |
| 3 | Target set T: non-application databases where the scheduler holds `TEMPORARY` (from owner-granted `PUBLIC` entries only, after 2b) | — |
| 4 | Authority preflight over the application database(s) and every database in T | raise before any change, listing every failing database, its owner and the remedy |
| 5 | **Capability-based impact prediction (D33, D37)** for every login role that is not a superuser, **the bootstrap administrator included**. With E(t) = the `TEMPORARY` entries on t minus the owner-granted `PUBLIC` entries to be removed, and Reach(r) = {r} ∪ {g : `pg_has_role(r, g, 'SET')`} (chains included), r keeps capability on t if r or some g in Reach(r) is a superuser, or E(t) still holds a `PUBLIC` entry, or some g in Reach(r) satisfies `pg_has_role(g, e.grantee, 'USAGE')` for an entry e in E(t). r is affected if capable now and not afterwards. `has_database_privilege(login)` alone is never used (it misses `SET ROLE` paths, verified). Losses by Larkova's managed roles are expected by design; **every other affected (role, database) pair must match a scoped acknowledgement** (D36). | raise before any change, listing each unacknowledged pair and the exact entries to add after review |
| 6 | Refresh existing roles' attributes and passwords (no memberships); application database `REVOKE ALL … FROM PUBLIC` (M1, unchanged); scheduler `CONNECT`; `REVOKE TEMPORARY ON DATABASE t FROM PUBLIC` for t in T. No `CREATE` revoke. | any error → rollback |
| 7 | **Verify in the same transaction:** (a) measured capability (r superuser, or `has_database_privilege(g, t, 'TEMPORARY')` or superuser for some g in Reach(r)) — the actually-affected pairs must **exactly equal** the prediction and each be expected or acknowledged; (b) A1–A11, with **A8 the final effective-privilege check** | raise → **rollback of the whole bootstrap** (database ACL changes are transactional, verified) |
| 8 | Commit | — |

**Scoped acknowledgements (D36):** `DB_PUBLIC_TEMPORARY_ACKNOWLEDGEMENTS`, a JSON list of
`{role, role_oid, database, database_oid, reason}` (`reason` required), empty by default. OIDs pin
identity: a database or role recreated under the same name needs a fresh entry. Stale entries are
reported, never applied to any other pair.

**Dedicated cluster (D31):** Larkova runs on a dedicated PostgreSQL cluster/instance. A10 enforces it
continuously from `DB_CLUSTER_ACKNOWLEDGED_ROLES` (`{role, role_oid, reason}`, empty by default):
accepting a role as a tenant of the cluster and accepting a privilege loss on a particular database
are separate reviews. Dev and CI satisfy it (only Larkova roles; every database owned by the
bootstrap superuser). New databases start with default `PUBLIC` privileges (`CONNECT`, `TEMPORARY`),
so A8 detects them and re-running bootstrap fixes them, subject to the same preflights.

**Remedy when authority is missing (D32):** the database owner or provider applies `REVOKE
TEMPORARY ON DATABASE <db> FROM PUBLIC` once, after its own impact review; bootstrap then finds the
database compliant and changes nothing there. If that is impossible, staging and production refuse to
start (A8) until resolved at M7. Larkova never changes database ownership to get around it.
`CONNECT` is never revoked.

**Migration 0008 (migrator):** creates schema `dispatch` and `USAGE` grants, the three functions as
`SECURITY INVOKER` owned by the migrator with `REVOKE ALL FROM PUBLIC` and **no `EXECUTE` grants**,
the column grants and the policies. Until finalize, the functions are neither definer functions nor
callable by the scheduler.

**Finalize (bootstrap administrator), one transaction after every upgrade or downgrade (D25):**

- Superuser: `ALTER FUNCTION … OWNER TO larkova_task_dispatcher` (×3); `ALTER FUNCTION …
  SECURITY DEFINER` (×2); `GRANT EXECUTE … TO larkova_scheduler` (×2); A1–A11; commit. No
  memberships or `CREATE` grant are needed.
- Non-superuser (A9 checked first):

  ```sql
  GRANT larkova_migrator        TO <admin> WITH INHERIT TRUE, SET FALSE;  -- authority over current owner
  GRANT larkova_task_dispatcher TO <admin> WITH INHERIT TRUE, SET TRUE;   -- become/act as new owner
  GRANT CREATE ON SCHEMA dispatch TO larkova_task_dispatcher;             -- new owner needs CREATE
  ALTER FUNCTION … OWNER TO larkova_task_dispatcher;   -- x3
  ALTER FUNCTION … SECURITY DEFINER;                   -- x2
  GRANT EXECUTE ON FUNCTION … TO larkova_scheduler;    -- x2
  REVOKE CREATE ON SCHEMA dispatch FROM larkova_task_dispatcher;
  REVOKE larkova_task_dispatcher FROM <admin>;
  REVOKE larkova_migrator        FROM <admin>;
  -- A1–A11 after the revokes; any failure raises -> ROLLBACK
  ```

  Verified, including with a pre-existing migrator role: committed membership rows are identical
  before and after; a failure part-way leaves zero `SET`/`INHERIT` rows. A schema owner may drop
  functions it does not own, so later migrations drop and recreate them and finalize runs again.

**Membership invariant:** no committed `pg_auth_members` row grants `SET` or `INHERIT` on
`larkova_task_dispatcher` or `larkova_scheduler`, and the scheduler is a member of no role. In dev and
CI there are no rows naming either role; on managed databases only the automatic admin-only rows for
allow-listed administrators. Any `SET`/`INHERIT` membership exists only uncommitted, inside finalize.

**Known difference (D24):** M1's bootstrap grants `larkova_rls_reader` to `larkova_migrator`
permanently (for migration 0005's ownership transfer). The new roles do not follow that pattern.
M1 is left unchanged; aligning it is a separate future amendment.

### A3.6 Privilege assertions

One routine, run in bootstrap step 7, finalize, API readiness and scheduler startup (readiness
`not_ready` in development; startup refused in staging/production), and via
`python -m app.database.security --audit`:

| ID | Assertion |
| --- | --- |
| A1 | No committed `INHERIT`/`SET` membership on either new role; admin-only rows only for allow-listed administrators (none in dev/CI); the scheduler is a member of no role (this covers `SET ROLE` paths that `has_database_privilege` cannot see); `pg_has_role(r, role, 'USAGE' / 'SET')` false for every other role (catches indirect chains) |
| A2 | Dispatcher: no login, no `BYPASSRLS`, not superuser, no `CREATE` on any schema |
| A3 | `USAGE` on `dispatch`: exactly the owner, the scheduler and the dispatcher |
| A4 | `EXECUTE`: definer functions exactly owner + scheduler; helper owner only; never `PUBLIC` |
| A5 | All three functions owned by the dispatcher, `search_path = pg_catalog, pg_temp`, `SECURITY DEFINER` on exactly the two expected functions |
| A6 | Every `SECURITY DEFINER` function in the database is on the reviewed allow-list with its expected owner |
| A7 | Scheduler: no table privileges, owns nothing, not superuser, no `BYPASSRLS` |
| A8 | For every database with `datallowconn`: the scheduler's effective `TEMPORARY` and `CREATE` are false (`PUBLIC` included); effective `CONNECT` is permitted. **Final effective-privilege check.** |
| A9 | P-INV holds, and the administrator's committed memberships on managed roles are admin-only |
| A10 | Every non-superuser login role is managed, the bootstrap administrator, or listed in `DB_CLUSTER_ACKNOWLEDGED_ROLES` (name and OID) |
| A11 | **Audit-log insert inventory** (D39 test 7), in two tiers. **(a) Direct capability**: roles that can insert into `audit_logs` themselves, by their own or inherited privilege, through `PUBLIC`, or by `SET ROLE` to a role that can (`pg_has_role(r, g, 'SET')`, the D37 rule), are **exactly** the superusers, `larkova_migrator`, `larkova_app` and `larkova_task_dispatcher`. `larkova_scheduler` has **no** direct capability. **(b) Approved indirect capability**: the `SECURITY DEFINER` functions whose owner has direct capability are **exactly** `dispatch.claim_due_dispatches` and `dispatch.recover_expired_leases` (owner `larkova_task_dispatcher`); the only non-owner, non-superuser role with `EXECUTE` on them is `larkova_scheduler`; and no view or rule references `audit_logs`. Through this path the scheduler can only cause those two functions' inserts, which the dispatcher's `INSERT` policy restricts to `actor_id = 'tasks.scheduler'`, the actions `task.orphan_failed` and `task.lease_expired`, and a non-NULL organization (A3.3, D39). It cannot insert arbitrary audit rows. |

**How the assertions run (binding).** API readiness runs them as `larkova_app`, scheduler startup
as `larkova_scheduler`, and bootstrap and finalize as the bootstrap administrator. **No identity
receives any privilege in order to run them.** Every check reads only `pg_catalog` (for example
`pg_roles`, `pg_auth_members`, `pg_class`, `pg_namespace`, `pg_proc`, `pg_depend`, `pg_database`,
`pg_policy`) and calls the privilege-inquiry functions (`has_table_privilege`,
`has_function_privilege`, `has_database_privilege`, `has_schema_privilege`, `pg_has_role`) with
**OIDs obtained from those catalogs**, never with schema-qualified names. This is required, not
stylistic: resolving `'public.audit_logs'` by name fails for `larkova_scheduler` with "permission
denied for schema public", because it has no `USAGE` on `public` (measured). By the same mechanism,
`'dispatch.…'` names would fail for `larkova_app`, which has no `USAGE` on `dispatch` (inferred, not
separately measured; the OID-based form avoids the issue either way). Verified on PostgreSQL 18.6 with
the designed privileges: the OID-based A11 inventory returned the identical, correct result under
both identities; the name-based form failed for the scheduler; and neither identity's privileges
changed (the scheduler still had no `USAGE` on `public` and no `INSERT` on `audit_logs`, and its
direct `INSERT` and `SELECT` attempts were refused).

### A3.7 Required tests (real PostgreSQL; harness rule of ADR-009 §11)

- **Dispatcher security:** `larkova_app` gets 42501 calling any `dispatch` function (and cannot
  succeed by changing `search_path`); sees no cross-client rows in the five tables under any context;
  cannot `SET ROLE` to either new role. The scheduler gets 42501 on every table and every
  temporary-object, table or schema creation in every connectable database. Function properties,
  access lists, return columns, the definer allow-list. Before finalize, the scheduler cannot execute
  the functions.
- **Trigger and transitions:** `queued → failed` refused (23514) for `larkova_app`, the migrator, the
  dispatcher with a creator who still has access, and with any other error code or changed field; the
  role check precedes any `dispatch` reference; the full transition matrix per role.
- **Policy matrix:** for each row and command of the A3.3 matrix, the permitted transition succeeds
  with the expected row count, and every other one either fails or affects zero rows, which the
  function's row-count assertion turns into an error. This includes regression tests for the
  measured semantics: a missing `SELECT` policy yields zero rows; a `SELECT` policy that omits the
  target state makes the `UPDATE` fail. Statements referencing `payload`, `result` or `title` fail
  with 42501 inside the functions. With D39 applied, the dispatcher cannot insert an audit row with
  a NULL organization or any other action, and `larkova_app`/`larkova_migrator` audit behaviour is
  unchanged.
- **Current authority at the database level (A3.0):** with a surviving grant row, a disabled user,
  a suspended membership and a removed membership each make RLS return no rows from
  `brand_profiles` and the five task tables, and make `dispatch.creator_has_client_access` return
  false; the equivalence matrix of ADR-009 §11 passes.
- **Role creation:** first bootstrap by a non-superuser admin creates the two new roles with
  admin-only membership; with a session-level `createrole_self_grant = 'set, inherit'`, bootstrap
  still produces admin-only membership; a failure after role creation leaves neither role nor
  membership row; an admin without `CREATEROLE` is refused before any change.
- **Snapshots and isolation:** a real concurrent re-grant committed while the transition `UPDATE`
  waits on a row lock makes the trigger raise 23514 (READ COMMITTED); a pass that hits a real
  mid-pass error changes nothing and sends nothing; dispatch functions and trigger branches raise
  25000 under REPEATABLE READ and SERIALIZABLE; engines refuse to start when misconfigured.
- **Provisioning (managed-privilege simulation on a disposable PostgreSQL with a non-superuser
  `CREATEROLE` admin, D28; never the shared dev cluster):** P-INV with fresh roles, a migrator
  created by the provider, one created by another admin, and a standing `INHERIT`/`SET` membership;
  provider-owned databases (refusal before any change, `datacl` byte-identical); partial authority;
  the verification backstop; the owner remedy; impact for a non-superuser administrator who keeps
  `TEMPORARY` through ownership and one who loses it (refusal without acknowledgement, success with
  it); unrelated logins with inherited, `SET`-only, chained `SET` and `PUBLIC`-only paths (prediction
  = measurement = real attempts); `CREATE` sources on maintenance and application databases;
  acknowledgement scoping for a new database and a database recreated under the same name; A10;
  finalize superuser, non-superuser and failure cases.

### A3.8 Consequences

- One new login role and one non-login role; one new schema; three new functions; bootstrap and
  finalize grow fail-closed preflights.
- Deployment prerequisite: a dedicated PostgreSQL cluster/instance (D31).
- **Risks:** hosted providers may restrict `CREATEROLE` delegation or refuse to apply the maintenance
  database revoke; P-INV, A8, A9 and readiness then fail closed, and staging/production do not start
  on that platform until resolved at M7. OID-pinned acknowledgements require a fresh review after any
  database or role recreation, by design.
