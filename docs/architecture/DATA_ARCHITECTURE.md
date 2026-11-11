# Data Architecture

> **Superseded in part by accepted ADRs (2026-11-11):** identity, organizations, client grants,
> sessions and audit fields follow [ADR-003](../decisions/ADR-003-IDENTITY-AND-ACCESS-MODEL.md),
> [ADR-004](../decisions/ADR-004-AUTHENTICATION-AND-SESSIONS.md) and
> [ADR-005](../decisions/ADR-005-AUTHORIZATION-RBAC-AND-AUDIT.md) (code-defined roles replace the
> `roles`/`user_roles` tables below). Isolation follows
> [ADR-006](../decisions/ADR-006-CLIENT-DATA-ISOLATION.md): RLS is **mandatory**, not optional.
> This document is rewritten to match during M1 implementation.
>
> Status: **design only.** M0 ships an empty baseline migration and no domain tables.
> Entities below are implemented milestone by milestone (see [ROADMAP](../ROADMAP.md)),
> each through its own Alembic migration and with tests.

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
| Append-only | `task_events`, `audit_logs` and cost entries are never updated or deleted by the application. |

## 2. Entity overview

```mermaid
erDiagram
    users }o--o{ roles : "user_roles"
    users ||--o{ client_memberships : has
    clients ||--o{ client_memberships : has
    clients ||--|| brand_profiles : has
    agent_definitions ||--o{ agent_instances : "instantiated as"
    clients ||--o{ agent_instances : "assigned to"
    clients ||--o{ tasks : owns
    tasks ||--o{ task_events : records
    tasks ||--o{ agent_runs : "executed by"
    agent_instances ||--o{ agent_runs : performs
    agent_runs ||--o{ usage_records : meters
    clients ||--o{ campaigns : owns
    campaigns ||--o{ creatives : uses
    approvals }o--|| tasks : "may gate"
    clients ||--o{ integrations : connects
    integrations ||--o{ analytics_snapshots : produces
    clients ||--o{ leads : "prospects for"
    users ||--o{ audit_logs : "actor of"
```

## 3. Entities

### Identity and access (M1)

**users**: platform users (agency staff, later client users).
`id, email (unique, citext), password_hash, display_name, status (active|disabled), last_login_at, created_at, updated_at`

**roles**: named permission sets (e.g. `owner`, `admin`, `operator`, `client_viewer`).
`id, key (unique), name, description`; permissions are code-defined constants mapped to roles (`role_permissions`).

**user_roles**: global role assignments. `user_id, role_id`.

**client_memberships**: scopes a user to specific clients with a client-level role.
`id, user_id, client_id, role (text), created_at`. This is the basis of client data isolation.

### Clients (M1)

**clients**: the agency's customers; the tenancy root.
`id, name, slug (unique), status (prospect|active|paused|offboarded), primary_contact_email, timezone, created_at, updated_at`

**brand_profiles**: one per client; grounds every AI output in the client's brand.
`id, client_id (unique), positioning, voice_and_tone, audiences (JSONB), value_propositions (JSONB), forbidden_claims (JSONB), visual_guidelines (JSONB), version, updated_at`

### AI workforce (M2c / M3)

**agent_definitions**: versioned, declarative definition of an AI employee (sourced from `agents/`).
`id, key (e.g. research.market_analyst), version, department, display_name, instructions_ref, model_policy (JSONB), allowed_tools (JSONB), requires_approval_for (JSONB), status (draft|active|retired), checksum, created_at`. Unique `(key, version)`.

**agent_instances**: an agent definition enabled for a specific client, with client-specific configuration.
`id, client_id, agent_definition_id, config (JSONB), status (enabled|disabled), created_at`

**agent_runs**: one execution of an agent instance for a task.
`id, client_id, task_id, agent_instance_id, agent_definition_version, status (running|succeeded|failed|cancelled), started_at, finished_at, input (JSONB), output (JSONB), error (JSONB), parent_run_id (nullable, for delegation)`

**agent_run_steps** *(planned detail)*: ordered model calls and tool calls within a run, with permission decisions recorded.

**usage_records**: append-only cost ledger.
`id, client_id, agent_run_id (nullable), provider, model, input_tokens, output_tokens, cost_micros, currency, recorded_at`

### Tasks (M2a)

**tasks**: a durable unit of work, human- or agent-initiated.
`id, client_id, type, title, status (queued|running|awaiting_approval|succeeded|failed|cancelled), priority, payload (JSONB), result (JSONB), idempotency_key (unique per client), created_by_user_id (nullable), created_by_run_id (nullable), parent_task_id (nullable), attempts, scheduled_for, created_at, updated_at`

**task_events**: append-only state history.
`id, task_id, client_id, event_type (created|started|progress|approval_requested|succeeded|failed|retried|cancelled), from_status, to_status, data (JSONB), actor_type (user|agent|system), actor_id, occurred_at`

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

### Audit (M1 onwards)

**audit_logs**: append-only security and compliance trail.
`id, occurred_at, actor_type (user|agent|system), actor_id, client_id (nullable), action (e.g. client.update, approval.decide, integration.connect), target_type, target_id, request_id, ip_address, metadata (JSONB)`
Never contains secrets or full credential payloads.

## 4. Client isolation strategy

1. **Schema**: `client_id NOT NULL` on every client-owned table, indexed, usually leading composite indexes.
2. **Application**: repositories take a required client context; there is no "query all clients"
   method outside explicitly privileged admin services.
3. **Tests**: each client-scoped repository has a cross-client access test.
4. **Database (optional, later)**: PostgreSQL Row-Level Security as defence in depth, evaluated by ADR before production.

## 5. What exists in M0

- `app/database/base.py`: declarative `Base` with naming convention.
- `migrations/versions/0001_baseline.py`: an intentionally empty baseline revision that
  proves the migration pipeline works end-to-end.
- No domain tables.
