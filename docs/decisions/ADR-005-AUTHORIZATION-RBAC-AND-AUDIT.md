# ADR-005: Authorization (RBAC with explicit permissions) and audit logging

- **Status:** Accepted (owner approval 2026-11-11)
- **Date:** 2026-11-11
- **Deciders:** Project owner; Principal Software Architect (AI-assisted)
- **Supersedes:** — (replaces the `roles` / `user_roles` tables sketched in DATA_ARCHITECTURE.md §3)

## Context

The owner approved RBAC with explicit permissions enforced on the backend, and audit logging
of authentication, permission changes, client access and sensitive operations. ADR-003 defines
two access scopes: organization membership and client grants.

## Decision

### Permissions are code-defined constants

Permissions are `resource:action` strings defined in one Python module (an `enum`). Roles are
fixed mappings from role name to permission set, also in code. Memberships and grants store
only the role name. Rationale: the complete access policy is reviewable in one file, versioned
with the code, and covered by tests. Custom, database-defined roles can be added later by ADR.

### Organization roles (`organization_memberships.role`)

| Permission | owner | admin | member |
| --- | :-: | :-: | :-: |
| `org:read` | ✓ | ✓ | ✓ |
| `org:manage` (settings) | ✓ | | |
| `members:read` | ✓ | ✓ | ✓ |
| `members:manage` (create users, change member/admin roles) | ✓ | ✓ ¹ | |
| `owners:manage` (grant/revoke owner) | ✓ | | |
| `clients:create` | ✓ | ✓ | |
| `clients:archive` | ✓ | | |
| `client_access:manage` (grant/revoke client access; see the client directory, ADR-006 Amendment 1) | ✓ | ✓ | |
| `audit:read` | ✓ | ✓ | |
| Implicit access to all clients | ✓ ² | | |

¹ Admins can create users and assign the `member` or `admin` role. They cannot create, modify, demote or remove owners.
² **Approved.** Owners have automatic `client_manager` access to every client in their
organization. This is an authorization **rule**, not a bypass:
- it is evaluated by the same `client_context` dependency as an explicit grant;
- it is enforced again by the database RLS policy, through the same owner check (ADR-006);
- every access is audited with `access_basis = owner`.

Owners have broad administrative authority, not unrestricted database access. All other
members need an explicit grant.

### Client roles (`client_access_grants.role`)

| Permission | client_manager | client_editor | client_viewer |
| --- | :-: | :-: | :-: |
| `client:read` | ✓ | ✓ | ✓ |
| `client:update` | ✓ | | |
| `brand_profile:read` | ✓ | ✓ | ✓ |
| `brand_profile:update` | ✓ | ✓ | |
| `client_access:read` (see who has access) | ✓ | | |

### Enforcement

- **Deny by default.** Every route declares either an authorization dependency or membership
  in an explicit public allow-list (`health`, `health/ready`, `system/info`, `auth/login`,
  `auth/setup`). A test enumerates all registered routes and fails if any route has neither.
- **Organization permissions:** `Depends(require_permission(Permission.X))` resolves the
  session → principal → active membership → effective permissions. Missing permission → `403`.
- **Client permissions:** client-scoped routes are nested under `/api/v1/clients/{client_id}/…`.
  `Depends(client_context(Permission.X))` verifies the grant (or owner rule), builds the
  `ExecutionContext` with that single client, and binds it to the database session (ADR-006).
  No access, unknown client, or another organization's client → **`404 not_found`**
  (the existence of other clients is never revealed).
- Repositories for client-scoped tables **require** a client context argument and always
  filter by `client_id`, in addition to RLS.
- Effective permissions are computed **per request** from the database; nothing is cached
  in the session or the browser. The frontend receives the permission list only to shape the UI.

### Privilege-escalation rules (each one tested)

- Nobody can grant a role or permission they do not hold.
- Users cannot change their own organization role or grant themselves client access.
- The last active owner cannot be removed, demoted or disabled.
- Admins cannot modify owners.
- Every privilege change increments the target's `security_stamp` (ADR-004 rotation).

### Audit logging

**Table `audit_logs`** (append-only):
`id, occurred_at, organization_id (nullable for pre-auth events), client_id (nullable),
actor_kind (user | system | agent | unauthenticated), actor_id, on_behalf_of_user_id, action,
resource (route template or entity type), target_id, outcome (success | denied | failure),
access_basis (grant | owner | null), request_id, ip_address, user_agent (truncated),
metadata (JSONB, schema-validated)`

`unauthenticated` is used only for pre-authentication events (login and setup attempts) on the
public allow-list. It is not an execution identity (ADR-003 principle A).

**Recorded events (M1):**

| Category | Actions |
| --- | --- |
| Authentication | `auth.login` (success/failure/blocked), `auth.logout`, `auth.logout_all`, `auth.password_change`, `auth.setup`, `session.rotated`, `session.revoked` |
| Users and permissions | `user.create`, `user.disable`, `user.enable`, `membership.role_change`, `membership.remove`, `client_access.grant`, `client_access.revoke` |
| Client access | `client.access` for **every** client-scoped request, allowed and denied (approved). Records acting identity, organization, client, action (HTTP method), resource (route template), timestamp, request ID, outcome and access basis. |
| Sensitive operations | `client.create`, `client.update`, `client.archive`, `brand_profile.update`, `org.update` |

Rules:
- Mutations are audited **in the same transaction** as the change (no change without its audit
  row). Denials and failed logins are written in their own transaction, because the request's
  transaction is rolled back.
- Never recorded: passwords, session tokens, CSRF tokens, setup tokens, secrets, full request
  bodies, or unnecessary personal information. Failed logins for unknown accounts store a
  SHA-256 hash of the normalised attempted email, not the raw text. `metadata` is validated
  against a per-action schema that allows only listed fields.
- **Append-only at the database level:** the application role has `INSERT` and `SELECT` on
  `audit_logs` only, with no `UPDATE`, `DELETE` or `TRUNCATE` (ADR-006). Reads are restricted to
  `audit:read` and to the caller's organization.
- Volume: per-request `client.access` rows are acceptable at M1 scale. **Partitioning, retention
  and storage cost are reviewed before the pilot (M8)** (owner decision).

## Alternatives considered

| Option | Why not |
| --- | --- |
| Database-defined roles and permissions (admin UI) | More flexibility than needed now; policy becomes data that is harder to review and test. |
| ABAC / policy engine (OPA, Casbin, Oso) | Powerful but heavy for two scopes and a handful of roles; can be adopted later behind the same dependencies. |
| `403` for inaccessible clients | Confirms that the client ID exists; `404` is safer for cross-client probing. |
| Audit via database triggers | Triggers cannot see the HTTP request, actor or outcome; denials never reach the database. |

## Consequences

- Adding a permission or role is a code change with tests, reviewed like any other change.
- Every new client-scoped route automatically gets the isolation tests (ADR-006) via route enumeration.

## Security acceptance tests (M1)

- Route coverage test: no route without an authorization dependency outside the public allow-list.
- Role matrix test: each role × each protected endpoint → expected allow/deny.
- Privilege-escalation tests for every rule above.
- Owner access: an owner reaches every client in their organization (audited with
  `access_basis = owner`) and never another organization's clients; a demoted owner loses access
  on the next request.
- Audit tests: each listed event is written with correct actor, outcome and request ID; no secret
  values appear in any audit row; the application role cannot `UPDATE` or `DELETE` audit rows.

## Amendment 1 (owner decision, 2026-11-11): 404 versus 403, and who may view access assignments

**Denial status codes** (replaces "No access ... → 404" in *Enforcement*):

| Situation | Status |
| --- | --- |
| The user has **no authorization to access the client** (no grant, not owner, not an access manager, other organization, unknown id) | **404** (existence is never revealed) |
| The user **can access the client** (grant, owner rule, or directory visibility as owner/admin) but lacks the permission for this operation | **403** |
| Missing organization permission | **403** (unchanged) |

Directory visibility (ADR-006 Amendment 1) counts as "can access the client" but carries no
permissions, so it still never grants client data. Both kinds of denial are audited as
`client.access` with outcome `denied` (403 denials record the access basis).

**Viewing access assignments** (`GET /clients/{client_id}/access`):

| Viewer | Visible assignments |
| --- | --- |
| Owners and admins (`client_access:manage`) | All assignments of every client in the organization |
| Users with a `client_manager` grant on the client (`client_access:read`) | All assignments of **that** client only |
| Everyone else | Only their own assignments (used for their own authorization); the endpoint returns 403/404 |

Enforced in the application (route gate) **and** in PostgreSQL RLS (ADR-006 Amendment 2).
Changing assignments still requires `client_access:manage`.

**Tests:** role matrix with explicit 403/404 cases for every role; audit of both denial kinds;
listing visible to owner, admin and client manager; editors, viewers and members refused.

## Amendment 2 (accepted by the owner, 2026-11-11; implementation not yet authorized): task permissions and audit

Context: ADR-009 introduces client-scoped tasks executed by a background worker on the creator's
authority. This amendment adds the permissions, their role mapping, endpoint authorization and the
audit actions. It changes nothing else in this ADR or in Amendment 1. Decision numbers:
[M2A-DECISION-REGISTER.md](M2A-DECISION-REGISTER.md).

**New client-scope permissions** (code constants in `app/modules/auth/permissions.py`):
`task:read`, `task:read_all`, `task:create`, `task:cancel`, `task:cancel_all`, `usage:read`.
The `_all` variants lift the own-tasks restriction; without them, the permission applies only to
tasks the user created (`created_by_user_id = acting user`).

| Role | Task permissions | Scope |
| --- | --- | --- |
| `client_manager` (and owners, through the owner rule) | `task:read`, `task:read_all`, `task:create`, `task:cancel`, `task:cancel_all`, `usage:read` | every task of the client |
| `client_editor` | `task:read`, `task:create`, `task:cancel` | **own tasks only**, for every read and for cancel |
| `client_viewer` | **none** (D38-A) | — |
| Owners/admins with directory visibility only | none (consistent with ADR-006 Amendment 1) | — |

**Own-tasks restriction, per endpoint** (applies to any holder of `task:read` / `task:cancel`
without the matching `_all` permission):

| Endpoint | Behaviour for own-tasks holders |
| --- | --- |
| `GET /clients/{client_id}/tasks` | the query is filtered to `created_by_user_id = acting user`; other users' tasks are never returned, counted or paginated over |
| `GET …/tasks/{task_id}`, `…/{task_id}/events`, `…/{task_id}/executions` | another user's task → **403** (the client is accessible; the operation is not, per Amendment 1) |
| `POST …/tasks/{task_id}/cancel` | another user's task → **403** |

The restriction is enforced in the application (route gate and repository filter). RLS continues
to enforce client isolation independently (ADR-006); as in M1, distinctions between client roles
are application-level.

**Viewers (D38-A, owner decision).** `client_viewer` has **no task permissions** in M2a. A viewer
cannot create tasks, so "own tasks only" would give no access, and client-wide read would let a
viewer see more than an editor. D38-A keeps the hierarchy consistent: viewer ⊆ editor ⊆ manager.
Any future viewer access to tasks is a separate, reviewed permission decision.

**Current authority (same definition as the database).** A user's authority over a client is
evaluated exactly as in ADR-009 §1: user `active`, organization membership `active`, and an owner
membership or a grant on the client. The API path already enforces it (a disabled user's session is
revoked; only an active membership is loaded), the RLS helpers enforce it (ADR-006 §4, as
clarified in Amendment 3 A3.0), and the worker and scheduler use the same rule.

**Endpoints** (under `/api/v1`; all authenticated; Pydantic schemas; CSRF protection on
POST/PUT/PATCH/DELETE; client routes go through `client_context`, so 404 = no authorization to
access the client and 403 = operation not permitted, per Amendment 1):

| Endpoint | Permission |
| --- | --- |
| `GET /task-types` | any active member of the organization, **viewers included** (see the catalogue exception below) |
| `POST /clients/{client_id}/tasks` | `task:create` **plus** the type's required permissions (`Idempotency-Key`; 202 / 200 replay / 409 key conflict / 422 / 429) |
| `GET /clients/{client_id}/tasks`, `…/{task_id}`, `…/{task_id}/events`, `…/{task_id}/executions` | `task:read` (own tasks) or `task:read_all` (all tasks) |
| `POST /clients/{client_id}/tasks/{task_id}/cancel` | `task:cancel` (own tasks) or `task:cancel_all` (all tasks); 200 / 202 / 409 |
| `GET /clients/{client_id}/usage` | `usage:read` |

**Catalogue exception (`GET /task-types`).** This endpoint is not client-scoped and returns no
client task data: only the code-defined catalogue of task types enabled in this environment (type
key, version, display name, input JSON Schema, and the permissions each type requires). It needs no
task permission, so it is available to every active organization member, viewers included, under
the existing authenticated-route rules. The D38-A restriction applies to the client task endpoints
(`/clients/{client_id}/tasks…` and `/clients/{client_id}/usage`), which return task or usage data.

**Authorization at execution time** (ADR-003 principle B, rule 3). When the worker runs a task:
effective permissions = the task type's allowed permissions ∩ the creator's **current** client
permissions, which must include `task:create` and every permission the type requires. This is
re-evaluated at claim and in every unit of work that accesses client data (ADR-009 §6), and RLS
checks the creator's live grant or owner rule on every statement. A creator who is downgraded,
loses a grant, is disabled or suspended therefore stops their queued and running work:

- still visible but insufficient permissions → claim, attempt `denied`, `running → failed`
  (`authorization_revoked`) (D23);
- no longer visible (no grant) → the worker writes nothing; the scheduler fails the task
  (`queued → failed`, `authorization_revoked`) through the narrowly permitted transition in ADR-006
  Amendment 3.

**Audit actions** (append-only `audit_logs`; metadata keys allow-listed per action; no payloads):

| Action | Actor | Allowed metadata |
| --- | --- | --- |
| `task.create` | user | `task_id`, `task_type` |
| `task.cancel` | user | `task_id`, `from_status` |
| `task.execution_denied` | `system` (`actor_id` = task type key), `on_behalf_of_user_id` = creator | `task_id`, `attempt` |
| `task.orphan_failed` | `system` (`tasks.scheduler`) | `task_id` |
| `task.lease_expired` | `system` (`tasks.scheduler`) | `task_id`, `attempt` |

Every client-scoped request is still audited as `client.access` by `client_context`. Routine
executions are recorded in `task_events`, not in the audit log, to keep audit volume proportionate.
Worker- and scheduler-side entries put the task's correlation ID in `request_id`.

**Audit transaction boundaries** (following this ADR's M1 rules: mutations are audited in the same
transaction as the change; denials in their own transaction, so they survive a rollback):

| Action | Written in | Consequence if the related state change rolls back |
| --- | --- | --- |
| `task.create` | the same transaction as the task insert and its `created` event | no task, no audit row (nothing happened) |
| `task.cancel` | the same transaction as the cancellation (or cancellation request) | no change, no audit row |
| `task.execution_denied` | **its own, independent transaction**, committed **before** the worker attempts the state change (attempt `denied`, `running → failed`) | the audit row **stands**: it records the denial decision. If the state change then fails (for example the lease was lost), recovery and the scheduler complete the failure later. When the task is no longer visible to the worker, the worker still writes this entry (outcome `denied`, metadata `reason = creator_access_lost`), because the audit insert needs no client visibility. |
| `task.orphan_failed`, `task.lease_expired` | the same transaction as the scheduler's mutation, inside the `dispatch` function | an aborted pass (D26) rolls back both; no mutation happened, so no record is lost |

**Tests:** the full role × endpoint matrix with explicit 403 and 404 cases; editors listing tasks
see only their own (other users' tasks never returned or counted); editors reading another user's
task, its events or its executions → 403; editors cancelling another user's task → 403; managers
and owners see and cancel all; viewers → 403 on every client task and usage endpoint and see no
tasks (D38-A), while `GET /task-types` returns the catalogue to them and contains no task data;
directory-only admins → 403 on task data; another
organization → 404; execution-time revocation for each of: grant removed, role downgraded, user
disabled, membership suspended (denied, failed, audited, handler never runs); a forced rollback of
the denial state change leaves the `task.execution_denied` row in place; audit rows carry the
correct actor, outcome and correlation ID and no payload values.
