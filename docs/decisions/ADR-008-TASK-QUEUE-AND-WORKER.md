# ADR-008: Task queue and background worker (Dramatiq on Redis)

- **Status:** Proposed (M2a Stage 0, awaiting owner review). **Acceptance is conditional on the
  owner's separate licensing decision D2** (Dramatiq is LGPLv3+); accepting the architecture does
  not accept the licence.
- **Date:** 2026-11-11
- **Deciders:** Project owner; Principal Software Architect (AI-assisted)
- **Supersedes:** — (resolves the open "queue library" decision in ADR-001 and SYSTEM_ARCHITECTURE §5)

## Context

M2a introduces durable background work: tasks are created by the API and executed outside the
HTTP request cycle by a separate worker process from the same codebase (ADR-001). The
architecture fixes these rules before any library is chosen:

- **PostgreSQL is the authority** for task state, permissions and outcomes. Redis carries only
  pointers ("look at task X"). A lost, duplicated or tampered message must never cause an
  unauthorized or duplicate committed outcome (ADR-009).
- Workers run as `larkova_app` under forced RLS, with an explicit execution context built from the
  task record (ADR-003 §4, ADR-006 §6).
- The backend is async (FastAPI, SQLAlchemy asyncio, asyncpg).
- No unnecessary dependencies (AGENTS.md rule 7).

## Decision

### Library

**Dramatiq 2.2.x with the `redis` extra** (`dramatiq[redis]`) is the only new runtime dependency
of M2a.

Facts established during planning (to be re-verified with `uv lock` in Stage 1):

| Fact | Source |
| --- | --- |
| Current release 2.2.1 (2026-09-02); active release line (2.0.0 2025-11-18 … 2.2.1) | PyPI metadata |
| **No required dependencies**; the `redis` extra requires `redis>=4.0,<9.0`, compatible with the project's `redis>=8.1,<9.0` | PyPI `requires_dist` |
| `requires-python >=3.10` (project: 3.13) | PyPI metadata |
| Licence: **LGPLv3 or later** | PyPI classifier |
| Optional `AsyncIO` middleware runs an event-loop thread for `async def` actors | Dramatiq API reference |
| `Retries` defaults to 20 retries; `TimeLimit` defaults to 10 minutes and cannot interrupt system calls | Dramatiq API reference |
| The official reference does **not** document automatic requeue of messages held by a crashed worker | Dramatiq API reference |

The last row is why the design does not depend on broker-side crash recovery: recovery is
performed from PostgreSQL by the scheduler (ADR-009, ADR-006 Amendment 3).

### Licensing gate (D2)

Dramatiq would be used unmodified, installed from PyPI and imported as a library; it is not
vendored or modified. Under LGPLv3 the obligations in that situation are principally preserving the
licence notice and allowing the library to be replaced. **This is a factual summary, not legal
advice.** The owner's explicit licensing acceptance (D2) is a hard gate before Stage 1; until then
no dependency is added.

### Configuration

| Aspect | Decision |
| --- | --- |
| Broker | `RedisBroker`, namespace `larkova`, on a **separate Redis logical database** from the M1 rate limiter (`TASK_BROKER_URL`, a `SecretStr`) |
| Redis credentials (D13) | Redis ACL users: `ratelimit` (keys `rl:*`) and `broker` (keys `larkova:*` plus the scripting commands Dramatiq needs, verified in Stage 1); the default user disabled. API: `ratelimit` and `broker` (to enqueue). Worker: `broker`. Scheduler: `broker` only. The M1 `REDIS_URL` gains credentials. |
| Message encoding | JSON only (never pickle); a test asserts the encoder |
| Message contents | `{task_id, organization_id, client_id, created_by_user_id, dispatch_generation}`, identifiers only, never payloads; the message grants no authority (ADR-009) |
| Actors | One `async def` actor, `execute_task`, through the `AsyncIO` middleware. The SQLAlchemy engine is created **inside** the worker's event loop, never imported from the API process. |
| Retries | Dramatiq `max_retries = 0`. **Retries are owned by the database** (D3, ADR-009). |
| Timeouts (D15) | Primary: cooperative `asyncio.wait_for` per task type (default 60 s, maximum **900 s**). Dramatiq `TimeLimit` is a hard backstop at **1,200 s** (900 s + 300 s margin). Settings validation refuses to start unless the hard limit ≥ maximum task timeout + 300 s. Behaviour of `TimeLimit` with async actors is verified in Stage 1. |
| Queues | One queue (`tasks`) in M2a |
| Transaction isolation (D30) | The worker's SQLAlchemy engine sets `isolation_level="READ COMMITTED"` explicitly; startup asserts `SHOW transaction_isolation` = `read committed` and refuses to start otherwise (ADR-009) |
| Database role | `larkova_app`; the M1 database-security self-check runs at worker start, and staging/production refuse to start on failure |

### Processes (Docker Compose, same image as the API)

| Service | Command | Purpose |
| --- | --- | --- |
| `worker` | `dramatiq app.workers.main` | Executes tasks |
| `scheduler` | `python -m app.workers.reconciler` | Re-dispatches due tasks and recovers expired leases, through the `dispatch` functions only, as the separate database identity `larkova_scheduler` (ADR-006 Amendment 3) |

Both depend on `migrate` completing successfully. Health: a heartbeat key in Redis with a TTL,
checked by the Compose health check. Graceful shutdown: SIGTERM stops consumption and waits for
in-flight work; anything unfinished is recovered through its database lease (ADR-009).

Docker Compose remains the canonical runtime (ADR-002). On the Windows host, tests use
`StubBroker` and an in-process `Worker` against a real `RedisBroker`; Dramatiq's process-spawning
CLI is not used on the host. Stage 1 verifies this approach first.

## Alternatives considered

| Option | Why not |
| --- | --- |
| Celery | BSD-licensed and mature, but heavy, sync-first, and more machinery than a pointer-only queue needs |
| arq | Async-native, but its own project page states maintenance-only mode |
| SAQ | Async, smaller community and track record |
| Procrastinate (PostgreSQL-only queue) | Would make dispatch transactional, but contradicts ADR-001's Redis queue; worth revisiting if the dispatch gap (ADR-009) ever matters more than Redis |
| Rely on Dramatiq retries and broker requeue | Two sources of truth for attempts; crash requeue undocumented. Rejected for database-owned retries and recovery. |

## Consequences

- One new runtime dependency (plus nothing transitive beyond the existing `redis` client).
- Dramatiq's role is deliberately thin: transport, worker process management and delayed
  delivery. Every guarantee lives in PostgreSQL, so the library could be replaced without changing
  the task model.
- Redis remains reconstructible-only (no persistence in development); lost messages are re-sent by
  the scheduler.
- New environment variables (each added to `.env.example` with a comment in the stage that uses it):
  `TASK_BROKER_URL`, `WORKER_THREADS`, `TASK_LEASE_SECONDS`, `TASK_RECONCILE_INTERVAL_SECONDS`,
  `TASK_DISPATCH_TIMEOUT_SECONDS`, `TASKS_DIAGNOSTIC_TYPES_ENABLED`, `TASK_MAX_ACTIVE_PER_CLIENT`,
  `TASK_CREATE_RATE_PER_MINUTE`; credentials for the Redis ACL users; `POSTGRES_SCHEDULER_PASSWORD`
  (ADR-006 Amendment 3).

**Risks.** Async actors run on an event-loop thread inside Dramatiq (asyncpg engines must be
bound to that loop): covered by Stage 1 tests. Windows host behaviour: the Linux container is
canonical. Licence: gated by D2.

## Follow-up decisions

- D2 (licence) before Stage 1.
- Multiple queues / priorities: deferred until a second class of work exists (M2b/M2c).
- Production Redis (TLS, managed service, ACL management): M7.
