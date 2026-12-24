# Architecture Decision Records

Significant, hard-to-reverse technical decisions are recorded here. Architectural
decisions are never changed silently: a change means a new ADR that supersedes the old one.

| ADR | Title | Status |
| --- | --- | --- |
| [ADR-001](ADR-001-ARCHITECTURE.md) | Modular monolith with React, FastAPI and PostgreSQL | Accepted |
| [ADR-002](ADR-002-INFRASTRUCTURE.md) | Hybrid infrastructure — local development, cloud production | Accepted |
| [ADR-003](ADR-003-IDENTITY-AND-ACCESS-MODEL.md) | Identity and access model (user, organization, client, execution identity) | Accepted |
| [ADR-004](ADR-004-AUTHENTICATION-AND-SESSIONS.md) | Authentication and sessions | Accepted |
| [ADR-005](ADR-005-AUTHORIZATION-RBAC-AND-AUDIT.md) | Authorization (RBAC) and audit logging | Accepted; Amendment 2 (task permissions) Accepted 2026-11-11 |
| [ADR-006](ADR-006-CLIENT-DATA-ISOLATION.md) | Client data isolation (RLS + application authorization) | Accepted; Amendment 3 (task tables, scheduler identity, provisioning) Accepted 2026-11-11 |
| [ADR-007](ADR-007-API-CONTRACT-AND-TYPE-GENERATION.md) | API contract and generated TypeScript types | Accepted |
| [ADR-008](ADR-008-TASK-QUEUE-AND-WORKER.md) | Task queue and background worker (Dramatiq on Redis) | **Conditionally accepted** 2026-11-11: licensing decision D2 approved (scoped, with conditions); subject to Stage 1 evidence C1–C5 |
| [ADR-009](ADR-009-TASKS-EXECUTION-RECORDS-AND-USAGE-LEDGER.md) | Tasks, execution guarantees, execution records and usage ledger | Accepted 2026-11-11 |

Acceptance of the M2a records is at the architecture and decision-documentation level; it does not
authorize implementation, dependency installation or any M2a stage.

Owner decisions cited by the M2a records (D1–D39) are listed in the
[M2a decision register](M2A-DECISION-REGISTER.md).

## Format

File name: `ADR-NNN-SHORT-TITLE.md`.

```markdown
# ADR-NNN: Title

- **Status:** Proposed | Accepted | Superseded by ADR-XXX | Deprecated
- **Date:** YYYY-MM-DD
- **Deciders:** …
- **Supersedes:** ADR-XXX | —

## Context
What problem or force requires a decision?

## Decision
What we will do, stated precisely.

## Alternatives considered
Options and why they were not chosen.

## Consequences
Positive, negative and risks with mitigations.

## Follow-up decisions
Decisions this one defers or creates.
```
