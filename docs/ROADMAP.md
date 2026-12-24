# Larkova Agency OS — Development Roadmap

> Owner: project owner (final decision authority).
> Status of this document: **approved sequence**; changes require owner approval
> and an update to this file.

## Guiding rule

**No AI employee is built before the platform can safely run one.**

An agent runtime needs four things to exist first:

1. **Identity and permissions**: who is acting, and what they are allowed to do (M1).
2. **Client context**: which client's data an action belongs to, with isolation enforced (M1).
3. **A task system**: durable, queued, retryable units of work with state (M2, first).
4. **Execution records**: every run, tool call, token and cost recorded and auditable (M2, first).

Only after these are in place does Larkova get a model gateway and runtime (rest of M2),
and only after that does it get AI employees (M3+), **one department at a time**.

The first major technical achievement is a reliably running infrastructure (M0),
not an impressive demo.

## Standing rules (owner-approved 2026-11-11)

- **Security in every milestone.** Each milestone defines its own security requirements
  and ships tests for them. M7 is external review and hardening, not where security starts.
- **Staging before live advertising.** A staging environment must exist before any live
  advertising account is connected or any external campaign execution is enabled (M5).
- **No real client data in staging without 2FA.** Staging may hold only synthetic data until
  two-factor authentication is implemented and tested (ADR-004).
- **Binding identity principles** (ADR-003): no implicit identity, authorization at execution
  time, fail closed.
- **HTTP security headers before external staging.** No staging (or any externally reachable)
  deployment until real HTTP security headers are served: TLS with HSTS, the production
  Content-Security-Policy plus `frame-ancestors`, `Referrer-Policy`, `X-Content-Type-Options`
  (owner decision 2026-11-11; implementation is outside M1).

## What's next

**AI agents are next on the roadmap.** No agent exists yet. The path to them follows the guiding
rule above:

1. **M2a, in progress:** finish the task system and execution records.
2. **M2b:** the AI provider gateway.
3. **M2c:** the agent runtime, which runs the first test agent end to end.
4. **M3:** the first specialised AI employees, one department at a time.

Also planned for the next big update, not yet assigned to a milestone: chats, a new plan system,
UI fixes, and a core update that will be announced later.

## Milestone sequence

| Milestone | Objective | Depends on | Status |
| --- | --- | --- | --- |
| **M0** | Project foundation | — | Complete (owner accepted 2026-11-11) |
| **M1** | Authentication, RBAC and client management | M0 | Complete (owner accepted 2026-11-11; commit `5ed42ad`) |
| **M2** | Task system, execution records, AI provider gateway and agent runtime | M1 | M2a: design accepted (ADR-005 Am. 2, ADR-006 Am. 3, ADR-008 conditional, ADR-009); Stage 1 plan approved; stages 1a–1d built, Stage 1e in progress, authorized commit by commit. M2b and M2c (agent runtime): not started |
| **M3** | COO and first specialized AI employees | M2 | Not started |
| **M4** | Marketing and creative production | M3 | Not started |
| **M5** | Campaign management and approvals | M4 | Not started |
| **M6** | Sales and lead generation | M5 | Not started |
| **M7** | Cloud deployment and security hardening | M6 | Not started |
| **M8** | First commercial pilot | M7 | Not started |

A milestone starts only when the previous milestone's exit criteria are met and
the owner has approved starting it.

---

## M0 — Project foundation

**Goal:** a reproducible, documented, tested monorepo where every service starts
and reports its health.

- Monorepo structure, governance (`AGENTS.md`, `CLAUDE.md`), architecture docs and ADRs.
- FastAPI backend: configuration, logging, error handling, DB and Redis connectivity,
  Alembic, health/readiness/system-info endpoints.
- React dashboard shell: routing, layout, live system status, honest placeholders.
- Docker Compose: web, api, migrate, PostgreSQL, Redis with health checks.
- CI: lint, format, type-check, tests, build, secret and dependency scanning.

**Exit criteria:** the acceptance checklist in the M0 brief, verified by running the checks.

## M1 — Authentication, RBAC and client management

**Goal:** know *who* is acting and *on whose behalf*, and enforce it.

- Users, roles, permissions; secure password hashing; session/token strategy (ADR required).
- Role-based authorization enforced in the API layer, not only the UI.
- Clients and brand profiles (CRUD), with every client-scoped table carrying `client_id`.
- Client data isolation enforced in the repository/query layer and covered by tests
  that prove one client's data cannot be read through another client's context.
- Audit log foundation: append-only record of security-relevant actions.
- Frontend: login, protected routes, client list and detail pages.
- Generated API types for the frontend (OpenAPI → TypeScript) in `packages/shared-types`.

**Exit criteria:** authenticated, authorised, client-scoped CRUD with isolation tests passing.

### M1 acceptance (2026-11-11)

**Accepted by the owner.** Accepted implementation commit: `5ed42ad` on branch
`feature/m1-identity-access` (nine implementation stages after the ADR commit `92f6fe8`). Not yet
pushed or merged to `main`.

Verification evidence at acceptance: gitleaks clean on all committed history; Docker stack rebuilt
without cache, with dependency recovery verified for both fresh and stale web containers; backend
190/190 tests passing against real PostgreSQL and Redis; frontend 35/35 tests passing on the host
and in the container; migrations (down/up cycle, no model drift), readiness, API contract and
production builds passing; no vulnerabilities in production dependencies.

**Conditions that remain in force:**

1. Two-factor authentication must be implemented before real client data enters staging.
2. HTTP security headers must be verified before external staging deployment.
3. The moderate `minimatch` advisory (development tooling only, via ESLint and
   typescript-eslint) is accepted temporarily. It must stay out of production dependencies and
   the browser bundle, no high or critical vulnerabilities are accepted, dependency monitoring
   stays enabled, and it is reassessed when a compatible upstream fix is released. ESLint is not
   downgraded to clear it.
4. GitHub CI and Dependabot activation remain unverified until the repository is pushed and
   configured on GitHub.
5. Minor UI items remain recorded for future work: client rename UI, a dedicated audit-log page,
   and wrapping of busy mobile member rows.

M1 acceptance does not authorize M2a, or any push, merge or deployment.

## M2 — Task system, execution records, AI provider gateway and agent runtime

M2 is split into ordered phases. **Each phase must be complete before the next starts.**

### M2a — Task system and execution records (no AI)

Design accepted 2026-11-11: [ADR-009](decisions/ADR-009-TASKS-EXECUTION-RECORDS-AND-USAGE-LEDGER.md),
[ADR-008](decisions/ADR-008-TASK-QUEUE-AND-WORKER.md) (conditional on evidence C1–C5),
[ADR-005 Amendment 2](decisions/ADR-005-AUTHORIZATION-RBAC-AND-AUDIT.md),
[ADR-006 Amendment 3](decisions/ADR-006-CLIENT-DATA-ISOLATION.md); decisions in the
[M2a decision register](decisions/M2A-DECISION-REGISTER.md).

- Tasks and task events (state machine: queued → running → succeeded / failed / cancelled;
  `awaiting_approval` reserved and unreachable in M2a), enforced by the database.
- Background worker (Dramatiq 2.2.1 on Redis) and a scheduler with its own database identity;
  database-owned retries, idempotency keys, timeouts, leases and recovery.
- Execution records: one record per attempt (`task_executions`) and its steps, with inputs and
  outputs stored; generic enough for agent runs in M2c (`executor_kind`), without agent
  functionality in M2a.
- Usage ledger: measured, non-AI usage per client, task and attempt; no prices or costs in M2a
  (token and provider-cost meters arrive with M2b).
- Proven with deterministic, non-AI task types (read-only handlers).
- Delivered in stages, each separately authorized by the owner, one commit at a time.

### M2b — AI provider gateway

- Provider-agnostic interface (OpenAI, Anthropic, others interchangeable).
- Credentials resolved from secrets management, never from code or the database in plaintext.
- Rate limiting, timeouts, retries, structured output validation.
- Every call writes to the cost ledger.

### M2c — Agent runtime

- Agent definitions (versioned, declarative) loaded from `agents/` via the registry.
- Runtime executes an agent as a task: context assembly → model call → tool calls → result.
- Tool permission enforcement: an agent can only call tools its definition and the
  client's configuration allow.
- Human approval checkpoints for any externally visible action.
- Evaluation harness for agent output quality.

**Exit criteria:** a test agent runs end-to-end as a queued task, with full execution
record, cost tracking, permission enforcement and an approval checkpoint.

## M3 — COO and first specialized AI employees

- COO agent: decomposes a client objective into tasks and routes them to departments.
- First departments (proposed: Research and Strategy), built and evaluated one at a time.
- Workforce page shows real agent definitions, runs and status.

## M4 — Marketing and creative production

- Content and Creative departments; creative asset storage; brand-profile grounding.
- Creative Studio page: briefs, drafts, revisions, approval status.

## M5 — Campaign management and approvals

- Campaign planning entities; approval workflows for client-facing and spend-related actions.
- Advertising integrations against **sandbox/test accounts only** until a staging
  environment exists (standing rule). Live accounts and external campaign execution
  require staging plus explicit owner approval.

## M6 — Sales and lead generation

- Leads, pipeline, prospect research. Any outreach requires explicit approval and
  compliance with applicable law (e.g. GDPR, CAN-SPAM).

## M7 — Cloud deployment and security hardening

- Production infrastructure (provider chosen via ADR), managed PostgreSQL and Redis,
  secrets manager, backups, monitoring, alerting.
- Security review, penetration testing, incident response plan.

## M8 — First commercial pilot

- One pilot client under close human supervision, with clear success metrics.

---

## Decision log

| Date | Decision |
| --- | --- |
| 2026-11-11 | Approved: staging environment before live ad accounts or external campaign execution. |
| 2026-11-11 | Approved: security requirements and tests in every milestone (see `docs/architecture/SECURITY_ARCHITECTURE.md`). |
| 2026-11-11 | M0 accepted by owner based on local verification; the GitHub Actions run on GitHub itself is still unverified. |
| 2026-11-11 | M1 approved, on condition that ADRs come first and are reviewed before implementation. M2a and AI runtime work stay out of scope. No push, merge, deploy, accounts or expenses without separate approval. Security tests and evidence are part of M1 acceptance. |
| 2026-11-11 | Approved M1 direction: server-side cookie sessions stored in PostgreSQL; Argon2id; CSRF tokens plus Origin/Referer validation; session rotation and invalidation; RBAC with explicit permissions; PostgreSQL RLS plus application authorization; OpenAPI-generated TypeScript types; audit logging. |
| 2026-11-11 | Approved RLS requirements: dedicated non-owner, non-superuser, no-BYPASSRLS app role; FORCE RLS; transaction-local context; fail closed on missing or invalid context. |
| 2026-11-11 | Approved isolation test matrix (each layer tested on its own), including background workers and database jobs not inheriting context through pooled connections. |
| 2026-11-11 | ADR-003 to ADR-007 accepted. Rulings: one-time setup links (hashed, 24 h, single use); owner automatic client access, enforced by app authorization **and** RLS and always audited; sessions 30 min idle / 12 h absolute (never extended); 2FA required before real client data enters staging; `openapi-fetch` with generated types; every client-scoped request audited. Principles A (no implicit identity), B (authorization at execution time) and C (fail closed) are binding. M1 implementation not yet authorized. |
| 2026-11-11 | M1 implementation authorized in six tested stages. Owner condition: prove the database itself prevents cross-client access, not only the API. |
| 2026-11-11 | ADR-006 Amendment 1 (owner decision): owners/admins see the client directory; client data still requires a grant or the owner rule. |
| 2026-11-11 | M1 review decisions: restrict access-assignment visibility in the app and RLS (ADR-006 Amendment 2); 404 for no client authorization, 403 for a missing operation permission (ADR-005 Amendment 1); 2FA remains a hard prerequisite before real client data enters staging; HTTP security headers are a hard prerequisite before external staging deployment; the TypeScript 6 workaround for the OpenAPI generator is not accepted as permanent (options under review). |
| 2026-11-11 | TypeScript pinned to exactly 5.9.3 (Option A); the npm `overrides` workaround for `openapi-typescript` is removed. `openapi-typescript` and `openapi-fetch` stay (ADR-007 unchanged). Upgrade once the generator supports TypeScript 6/7. |
| 2026-11-11 | **M1 accepted** by the owner at commit `5ed42ad`, with five standing conditions (see "M1 acceptance"). M2a is not yet authorized; it is planned and reviewed separately. |
| 2026-11-11 | M2a planning authorized and completed (proposal revisions 1–10). ADR-005 Amendment 2, ADR-006 Amendment 3 and ADR-009 accepted; ADR-008 conditionally accepted (evidence C1–C5). Decisions D1–D39 recorded in the M2a decision register. |
| 2026-11-11 | D2 approved: Dramatiq (LGPLv3+), unmodified, for hosted server-side use only, with five binding conditions; dependency and licence inventory created. |
| 2026-11-11 | M2a Stage 1 execution plan (revision 4) approved, with decisions S1-D1–S1-D13. Implementation is authorized commit by commit; the owner reviews every commit before the next. |
| 2026-12-24 | Roadmap status updated at the owner's request: AI agents are next on the roadmap. The milestone sequence and the per-commit authorization rule for M2a are unchanged. |
