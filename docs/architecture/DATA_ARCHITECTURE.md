# Data Architecture

> Status: **M1 implemented** for identity, organizations, clients, brand profiles, sessions,
> setup tokens and audit logs (migrations `0002`–`0004`). Later entities are design only and are
> implemented milestone by milestone, each with its own migration and tests.
> Binding decisions: [ADR-003](../decisions/ADR-003-IDENTITY-AND-ACCESS-MODEL.md) to
> [ADR-006](../decisions/ADR-006-CLIENT-DATA-ISOLATION.md). The M2a task entities below are
> **accepted design, not yet implemented** ([ADR-009](../decisions/ADR-009-TASKS-EXECUTION-RECORDS-AND-USAGE-LEDGER.md),
> [ADR-006 Amendment 3](../decisions/ADR-006-CLIENT-DATA-ISOLATION.md)); they are created in M2a
> Stage 2 onward.

## 1. Conventions

| Convention | Rule |
| --- | --- |
| Primary keys | `id UUID` (generated server-side). Not enumerable across clients. |
| Timestamps | `created_at`, `updated_at` as `TIMESTAMPTZ`, UTC. |
| Tenancy | Every client-owned row carries `client_id UUID NOT NULL` → `clients.id`. |
| Soft delete | Only where retention rules require it (`deleted_at`); otherwise hard delete. |
| Enumerations | Stored as text with `CHECK` constraints (easy to evolve), mirrored as Python enums. |
| Money | Integer minor units (`amount_micros` for API costs, `amount_cents` for spend) plus ISO-4217 `currency`. Never floats. |
| JSON | `JSONB` only for genuinely schemaless payloads (model I/O, provider metadata), always validated by a Pydantic schema on write. |
| Naming | snake_case, plural table names; constraint names follow the convention in `app/database/base.py`. |
| Append-only | `task_events`, `task_execution_steps`, `usage_entries` and `audit_logs` are never updated or deleted by the application. |

## 2. Entity overview

```mermaid
erDiagram
    organizations ||--o{ organization_memberships : has
    users ||--o{ organization_memberships : "member of"
    organizations ||--o{ clients : owns
    users ||--o{ client_access_grants : holds
    clients ||--o{ client_access_grants : grants
    users ||--o{ user_sessions : has
    clients ||--|| brand_profiles : has
    agent_definitions ||--o{ agent_instances : "instantiated as"
    clients ||--o{ agent_instances : "assigned to"
    clients ||--o{ tasks : owns
    tasks ||--o{ task_events : records
    tasks ||--o{ task_executions : "attempted as"
    task_executions ||--o{ task_execution_steps : contains
    task_executions ||--o{ usage_entries : meters
    agent_instances ||--o{ task_executions : "performs (M2c, executor_kind agent)"
    clients ||--o{ campaigns : owns
    campaigns ||--o{ creatives : uses
    approvals }o--|| tasks : "may gate"
    clients ||--o{ integrations : connects
    integrations ||--o{ analytics_snapshots : produces
    clients ||--o{ leads : "prospects for"
    users ||--o{ audit_logs : "actor of"
```

## 3. Entities

### Identity and access (implemented, M1)

**users**: global identity; grants no access by itself.
`id, email (unique, lower-case), display_name, password_hash (null until setup), status (active|disabled), security_stamp, created_at, updated_at, last_login_at`. No RLS (accessed only by the auth service).

**organizations**: the agency; outer tenancy boundary. `id, name, slug (unique), created_at`. RLS.

**organization_memberships**: `id, organization_id, user_id, role (owner|admin|member), status (active|suspended), created_at`; unique `(organization_id, user_id)`. RLS.

Roles and permissions are **code constants** (`app/modules/auth/permissions.py`), not tables (ADR-005).

**user_sessions**: `id, user_id, token_hash (SHA-256, unique), csrf_token, security_stamp, created_at, last_seen_at, idle_expires_at, absolute_expires_at, revoked_at, revoked_reason, ip_address, user_agent`. No RLS.

**user_setup_tokens**: `id, user_id, token_hash (unique), created_by_user_id, created_at, expires_at, used_at, invalidated_at`. No RLS.

**platform_bootstrap**: singleton (`id = 1`) recording the first-owner bootstrap: `organization_id, owner_user_id, created_at`. No RLS.

### Clients (implemented, M1)

**clients**: `id, organization_id, name, slug, status (active|archived), created_at, updated_at`; unique `(organization_id, slug)` and `(organization_id, id)` (target of composite FKs). RLS: directory rows for owners/admins, otherwise grant holders.

**client_access_grants**: `id, organization_id, client_id, user_id, role (client_manager|client_editor|client_viewer), granted_by_user_id, created_at`; unique `(client_id, user_id)`; composite FK `(organization_id, client_id) → clients`. RLS: visible to the assignee, owners/admins and client managers of that client (ADR-006 Amendment 2); only owners/admins write, never for themselves.

**brand_profiles**: client DATA, one per client. `id, organization_id, client_id (unique), positioning, voice_and_tone, audiences, value_propositions, forbidden_claims (JSONB lists), version, updated_by_user_id, updated_at`; composite FK to clients. RLS: exactly the client in context, and only with a grant or the owner rule verified by the database.

### AI workforce (M2c / M3)

**agent_definitions**: versioned, declarative definition of an AI employee (sourced from `agents/`).
`id, key (e.g. research.market_analyst), version, department, display_name, instructions_ref, model_policy (JSONB), allowed_tools (JSONB), requires_approval_for (JSONB), status (draft|active|retired), checksum, created_at`. Unique `(key, version)`.

**agent_instances**: an agent definition enabled for a specific client, with client-specific configuration.
`id, client_id, agent_definition_id, config (JSONB), status (enabled|disabled), created_at`

**Agent runs (M2c):** an agent run is a `task_executions` attempt with `executor_kind = 'agent'`, plus
a one-to-one agent detail table defined in M2c; model and tool calls are `task_execution_steps`
kinds added by migration in M2b/M2c; model usage is recorded in `usage_entries` (ADR-009, decision
D7). The separate `agent_runs`, `agent_run_steps` and `usage_records` tables sketched here earlier
are superseded.

### Tasks and execution records (M2a; accepted design, ADR-009)

All five tables carry `organization_id` and `client_id`, use composite foreign keys, and have RLS
enabled and forced with role-scoped policies (ADR-006 Amendment 3). The normative column lists,
state machine, guarantees and constraints are in
[ADR-009](../decisions/ADR-009-TASKS-EXECUTION-RECORDS-AND-USAGE-LEDGER.md) §2 and §9–§10.

**tasks**: a durable, client-scoped unit of work, created by a user and executed on the creator's
current authority. Status `queued|running|awaiting_approval (reserved, unreachable in M2a)|succeeded|failed|cancelled`;
`payload`/`result` (size-capped JSONB); `idempotency_key` unique per (client, creator);
`attempt_count`, `max_attempts`, `scheduled_for`, `dispatch_generation`, `last_event_seq`, lease and
cancellation fields.

**task_events** (append-only): per-task `sequence`, `event_type`, `from_status`, `to_status`, actor,
`execution_id`, `correlation_id`, allow-listed `data`, `occurred_at`.

**task_executions**: one row per attempt (`attempt_number` unique per task), `executor_kind`
(`handler`; `agent` reserved for M2c), principal, `lease_token`, status
`running|succeeded|failed|timed_out|cancelled|lost|denied`; at most one successful attempt per task.

**task_execution_steps** (append-only): ordered steps within an attempt, size-capped input/output.

**usage_entries** (append-only): measured usage per attempt and meter (`task.attempt`,
`task.execution_ms` in M2a), unique `(execution_id, meter)`; `provider`, `model`, `cost_micros` and
`currency` reserved and empty in M2a.

### Marketing (M4–M5)

**campaigns**: `id, client_id, name, objective, status (draft|planned|awaiting_approval|active|paused|completed), channels (JSONB), budget_cents, currency, start_date, end_date, created_at, updated_at`

**creatives**: `id, client_id, campaign_id (nullable), type (copy|image|video|landing_page), status (draft|in_review|approved|rejected|published), content (JSONB), asset_uri, produced_by_run_id (nullable), version, created_at`

**approvals**: human decisions gating sensitive actions.
`id, client_id, subject_type (task|creative|campaign|outreach), subject_id, requested_by_run_id, requested_action, status (pending|approved|rejected|expired), decided_by_user_id, decided_at, decision_note, expires_at, created_at`

### Integrations and analytics (M5)

**integrations**: a client's connection to an external platform.
`id, client_id, provider (e.g. meta_ads, google_ads), status (pending|connected|error|revoked), external_account_id, credential_ref (pointer into secrets storage — never the secret itself), scopes (JSONB), connected_at, last_synced_at`

**analytics_snapshots**: periodic performance metrics.
`id, client_id, integration_id, campaign_id (nullable), period_start, period_end, metrics (JSONB: impressions, clicks, spend_cents, conversions, …), captured_at`

### Sales (M6)

**leads**: prospective agency customers.
`id, source, company_name, contact_name, contact_email, status (new|researched|qualified|contacted|meeting|won|lost), score, notes, consent_basis, owner_user_id, created_at, updated_at`
Leads are agency-level (not client-scoped) because the agency is selling for itself.

### Audit (implemented, M1)

**audit_logs**: append-only. `id, occurred_at, organization_id, client_id, actor_kind (user|system|agent|unauthenticated), actor_id, on_behalf_of_user_id, action, resource, target_id, outcome (success|denied|failure), access_basis (grant|owner|directory), request_id, ip_address, user_agent, metadata (allow-listed keys)`. Application role: INSERT/SELECT only. RLS: organization-scoped.

## 4. Client isolation strategy (implemented, M1)

1. **Schema**: tenant columns on every tenant table; composite FKs; per-organization uniqueness.
2. **Application**: the client gate (`client_context`) and organization permissions; repositories load data under the bound context.
3. **Database**: RLS enabled **and forced** on all tenant tables, with policies that verify the grant/owner/directory rules themselves (ADR-006, migration `0004`).
4. **Tests**: `tests/integration/test_isolation.py` proves refusal at the database level and with each layer disabled in turn.
