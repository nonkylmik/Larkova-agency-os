# ADR-003: Identity and access model

- **Status:** Accepted (owner approval 2026-11-11)
- **Date:** 2026-11-11
- **Deciders:** Project owner; Principal Software Architect (AI-assisted)
- **Supersedes:** — (refines the identity entities in DATA_ARCHITECTURE.md §3)

## Context

Larkova will have several human users, several customer accounts and, later, autonomous
AI employees and background workers acting at the same time. "Who is allowed to do what"
cannot be answered with a single user ID. The owner asked for four concepts to be kept
explicitly separate:

1. **User identity**: who is authenticated.
2. **Organization membership**: which agency organization the user belongs to.
3. **Client authorization**: which customer accounts the user may access.
4. **Execution identity**: which agent or worker performs an operation, on behalf of whom.

ADR-004 (authentication), ADR-005 (authorization), ADR-006 (database isolation) all build
on the model defined here.

## Decision

### 1. User identity: `users`

A global, authenticated human identity. It carries credentials and account status only;
it grants **no** access by itself.

`id, email (unique, case-insensitive), display_name, password_hash, status (active | disabled),
security_stamp, created_at, updated_at, last_login_at`

- `security_stamp` is an integer incremented whenever credentials or privileges change; it
  drives session rotation and invalidation (ADR-004).
- A disabled user cannot authenticate and all their sessions are revoked.

### 2. Organization membership: `organizations`, `organization_memberships`

The **organization** is the agency (Larkova). It is the outer tenancy boundary: every client,
grant and audit record belongs to exactly one organization.

`organizations: id, name, slug, created_at`
`organization_memberships: id, organization_id, user_id, role (owner | admin | member), status (active | suspended), created_at`

- M1 runs with **one** organization, created by the bootstrap command. The schema supports
  more without redesign (e.g. a future partner or white-label agency).
- A user with no active membership can authenticate but can access nothing.

### 3. Client authorization: `clients`, `client_access_grants`

**Clients** are Larkova's customers and belong to one organization. Access to a client's
data is granted explicitly per user.

`clients: id, organization_id, name, slug (unique per organization), status, ...`
`client_access_grants: id, organization_id, client_id, user_id, role (client_manager | client_editor | client_viewer), granted_by_user_id, created_at`

- Unique `(client_id, user_id)`; composite FK `(organization_id, client_id)` → `clients(organization_id, id)`
  so a grant can never point at another organization's client.
- Organization role ≠ client access. Being an org `admin` lets you *manage* grants; it does
  not by itself let you *read* client data.
- **Owner exception (approved):** an active organization **owner** has automatic access to every
  client of that organization. This is an *authorization rule*, not a bypass: it is evaluated by
  the same application check and the same RLS policy as an explicit grant, and every access is
  audited with `access_basis = owner` (ADR-005, ADR-006). All other members need explicit grants.

### 4. Execution identity: `Principal` and `ExecutionContext`

Every operation, whether an HTTP request, a CLI command, or (later) a worker job or agent run,
executes under exactly one explicit **execution context**:

```
Principal
  kind:                 user | system | agent        (agent reserved for M2c)
  id:                   user id, system job name, or agent run id
  organization_id
  on_behalf_of_user_id: None for kind=user; required for agent; optional for system
  permissions:          effective permission set (computed, never stored on the principal)

ExecutionContext
  principal
  client_id:            None, or exactly one client
  request_id / task_id: correlation for logs and audit
```

Rules:

1. **Explicit, never ambient.** The context is created at the entry point (request
   dependency, CLI command, job start) and passed down. It is never inherited from a pooled
   database connection, a global, or a previous request or job. `contextvars` may carry it only
   within a single request or job scope.
2. **One client per transaction.** Client-scoped data is only reachable with a `client_id` in
   the context. Cross-client operations (e.g. agency-wide reports) are separate, explicitly
   privileged services that iterate clients one context at a time.
3. **Delegation narrows, never widens.** A delegated principal (agent, system job acting for a
   user) gets the *intersection* of its own allowed permissions and the delegating user's
   permissions, **evaluated at execution time**, not at enqueue time. Revoking a user's
   access therefore also stops work queued on their behalf.
4. **Everything is attributable.** Audit records store `actor_kind`, `actor_id` and
   `on_behalf_of_user_id` (ADR-005).
5. **Database enforcement uses the same context.** The context is projected into
   transaction-local PostgreSQL settings (ADR-006), so row-level security sees the same
   identity the application authorised.

In M1 only `user` and `system` principals exist. `system` principals have no user permissions
and no client context unless a job definition explicitly declares one.

### 5. Binding principles (owner-mandated)

These apply to every milestone, including workers (M2a) and AI employees (M2c onward):

- **A. No implicit identity.** Every operation has an explicit acting identity. There are no
  anonymous background jobs and no ambiguous agent contexts: a `system` principal is always a
  named job (`id` = registered job name), and an `agent` principal always carries its agent run ID
  and `on_behalf_of_user_id`. Unauthenticated requests can reach only the public allow-list
  (ADR-005); everything else requires an established principal.
- **B. Authorization at execution time.** Permissions are evaluated when an operation actually
  executes: per request, and per job execution. Checks done when a task was created or queued
  are never relied on by themselves.
- **C. Fail closed.** If the identity, organization, client context, permissions or database
  security context cannot be established, or are invalid, the operation fails. There is never a
  fallback to broader privileges, a default client, or an unscoped query.

## Alternatives considered

| Option | Why not |
| --- | --- |
| Single-tenant model (users ↔ clients directly, no organization) | Simpler today, but conflates "works at the agency" with "may see this customer", and makes a second agency or client-side users a redesign. |
| Organization role implies access to all clients | Violates least privilege; one compromised admin account exposes every customer. |
| Agents act with the triggering user's full identity | Agents would silently gain everything the user can do; no way to restrict or audit agent-specific actions. |
| Store execution context on the DB connection (`SET`, session-level) | Pooled connections would leak one client's context into the next request or job. |

## Consequences

**Positive:** clear answers to "who, in which organization, for which client, executed by
whom"; the same model serves requests, CLI, workers and agents; audit is unambiguous.

**Negative:** more tables and joins than a flat model; every entry point must construct a
context (mitigated by shared dependencies/helpers and tests that every route declares one).

## Follow-up

- DATA_ARCHITECTURE.md and SECURITY_ARCHITECTURE.md are updated to this model once accepted.
- Agent principals (M2c) and worker job contexts (M2a) are specified in their milestones,
  following rules 1–5 above.
