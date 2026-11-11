# ADR-001: Modular monolith with React, FastAPI and PostgreSQL

- **Status:** Accepted
- **Date:** 2026-11-10
- **Deciders:** Project owner; Principal Software Architect (AI-assisted)
- **Supersedes:** —

## Context

Larkova Agency OS will grow into a multi-client platform running many AI employees,
background tasks, external advertising integrations and an agency dashboard. Right now
it has one team, no production traffic and fast-changing requirements.

We need an architecture that:
- lets a small team move quickly with strong consistency guarantees,
- keeps domain boundaries clear enough to scale the codebase,
- has first-class support for AI/LLM tooling,
- keeps the option to extract services later.

## Decision

1. **Modular monolith backend** in **Python 3.12+ / FastAPI**, with domain modules under
   `apps/api/app/modules/*` that communicate through service interfaces, not each other's
   tables. A separate **worker process** from the same codebase handles background work (from M2).
2. **PostgreSQL** as the single system of record; **SQLAlchemy 2.x** ORM; **Alembic** migrations.
3. **Redis** for caching and the job queue; never as a source of truth.
4. **React + TypeScript SPA** (Vite, Tailwind CSS, shadcn/ui pattern, React Router, TanStack Query).
5. **API-first**: the versioned REST API (`/api/v1`) and its OpenAPI schema are the contract.
6. **Monorepo** containing apps, agent definitions, shared packages, infrastructure and docs.

## Alternatives considered

| Option | Why not (now) |
| --- | --- |
| Microservices | Operational overhead and distributed-consistency problems with no current scaling need. Clear module boundaries keep extraction possible later. |
| Node/TypeScript backend | Viable, but Python has the strongest AI/ML and LLM-provider ecosystem, which is central to the product. |
| Django | Excellent batteries, but FastAPI + Pydantic gives typed, async-first, schema-driven APIs that match the API-first and structured-agent-I/O goals better. |
| Next.js full-stack | Couples UI and backend runtime; the product is an authenticated dashboard where SSR/SEO adds little. |
| MongoDB / document store | The domain is relational (clients, tasks, runs, approvals, audit) and needs transactions and constraints. JSONB covers schemaless payloads. |

## Consequences

**Positive**
- One deployable backend, one database: simple local development, transactions across modules, easy debugging.
- Strong typing end-to-end (Pydantic ↔ OpenAPI ↔ TypeScript).
- Python access to every major AI SDK.

**Negative / risks**
- Module boundaries are enforced by convention and review, not by the network. Mitigation:
  layering rules in `AGENTS.md`, code review, and (later) import-linting.
- A single process can be affected by a noisy module. Mitigation: long-running work runs in
  workers, not in request handlers.
- Python CPU-bound throughput is limited. Acceptable: workloads are I/O bound (LLM and ad-platform APIs).

## Follow-up decisions

- Task queue library (M2a).
- Authentication/session strategy (M1).
- Frontend API type generation approach (M1).
