# ADR-002: Hybrid infrastructure — local development, cloud production

- **Status:** Accepted
- **Date:** 2026-11-10
- **Deciders:** Project owner; Principal Software Architect (AI-assisted)
- **Supersedes:** —

## Context

Larkova needs a zero-cost, reproducible development environment now, and reliable,
secure, managed infrastructure once real clients and ad spend are involved (M7–M8).
No cloud accounts or paid services are to be created during early milestones.

## Decision

1. **Local development** runs entirely in **Docker Compose on Docker Desktop**:
   `web`, `api`, `migrate` (one-shot Alembic), `postgres`, `redis`, with health checks,
   a persistent PostgreSQL volume and configuration from a git-ignored `.env`.
2. **CI** runs on **GitHub Actions** with PostgreSQL and Redis service containers, so
   integration tests run against the same engines as production.
3. **Production** (M7) runs on a **cloud provider chosen by a later ADR**, using managed
   PostgreSQL, managed Redis, a secrets manager, containerised `api` and `worker`, and the
   web bundle served as static files behind a CDN.
4. **Twelve-factor configuration**: the same images and the same environment-variable
   names everywhere; only values differ per environment.
5. **No deployment workflow** exists until M7, and every deployment requires explicit owner approval.

## Alternatives considered

| Option | Why not (now) |
| --- | --- |
| Cloud-only development environments | Cost and account creation now; slower inner loop. |
| Native local installs of PostgreSQL/Redis | Version drift between developers and CI; harder onboarding. |
| Kubernetes from day one | Significant operational overhead with no current scaling need. Containers keep the option open. |
| Serverless functions | Poor fit for long-running agent runs and persistent workers. |

## Consequences

**Positive**
- `docker compose up` gives a complete stack with no external accounts.
- CI parity with production database engines.
- Cloud provider choice is deferred until requirements (data residency, cost, managed AI services) are known.

**Negative / risks**
- Docker Desktop is required locally (licensing applies to larger organisations).
- Local and cloud environments can drift. Mitigation: shared images, shared env contract,
  a staging environment before live advertising (see ROADMAP open recommendations).

## Follow-up decisions

- Cloud provider and region (M7), considering EU data residency for European clients.
- Infrastructure-as-code tooling (M7).
