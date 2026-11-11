# ADR-008: Task queue and background worker (Dramatiq on Redis)

- **Status:** **Conditionally accepted** (owner, 2026-11-11): the Dramatiq/Redis architecture is
  accepted, **conditional on the separate licensing decision D2** (Dramatiq is LGPLv3+, still open)
  **and on Stage 1 evidence C1–C5** below. This acceptance does not approve the dependency or its
  installation, and does not authorize Stage 1. Decision numbers:
  [M2A-DECISION-REGISTER.md](M2A-DECISION-REGISTER.md).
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
| Broker | `RedisBroker`, namespace `larkova`, on a **separate Redis logical database** from the M1 rate limiter (`TASK_BROKER_URL`, a `SecretStr`). The logical database and namespace are **organization only, not a security boundary**: any client authenticated to Redis can `SELECT` another logical database. |
| Redis credentials (D13) — **the security boundary** | Redis ACL users: `ratelimit` (keys `rl:*`) and `broker` (keys `larkova:*` plus the scripting commands Dramatiq needs, verified in Stage 1); each user receives only the command categories it needs; the default user disabled. API: `ratelimit` and `broker` (to enqueue). Worker: `broker`. Scheduler: `broker` only. The M1 `REDIS_URL` gains credentials. Isolation is proven by C2. |
| Message encoding | JSON only (never pickle); a test asserts the encoder |
| Message contents | `{task_id, organization_id, client_id, created_by_user_id, dispatch_generation}`, identifiers only, never payloads; the message grants no authority (ADR-009) |
| Actors | One `async def` actor, `execute_task`, through the `AsyncIO` middleware. The SQLAlchemy engine is created **inside** the worker's event loop, never imported from the API process. |
| Retries | Dramatiq `max_retries = 0`. **Retries are owned by the database** (D3, ADR-009). |
| Timeouts (D15) | Primary: cooperative `asyncio.wait_for` per task type (default 60 s, maximum **900 s**). Dramatiq `TimeLimit` is configured at **1,200 s** (900 s + 300 s margin); settings validation refuses to start unless it is ≥ maximum task timeout + 300 s. **`TimeLimit` is not relied on as a reliable hard stop until C1 proves it**: it interrupts actor threads with an asynchronous exception and cannot interrupt system calls, while with the `AsyncIO` middleware the coroutine runs on the event-loop thread. **Correctness never depends on it:** a run that outlives its lease cannot commit anything (ADR-009 §3–§5), and every database statement is bounded by `statement_timeout`. Handlers must be non-blocking `async` code; blocking calls in a handler are a defect. |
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

### Stage 1 acceptance conditions (all must pass before this ADR can be accepted)

| ID | Condition | Evidence required |
| --- | --- | --- |
| C1 | **Timeout behaviour with async actors.** A coroutine exceeding its cooperative timeout is cancelled; it then issues **no further database statements** (verified from `pg_stat_activity` and the statement log), its connections return to the pool rolled back, and its attempt cannot commit. Separately: whether `TimeLimit` stops a coroutine stuck past 1,200 s (test with small configured values). If it does not, the ADR is corrected to call `TimeLimit` best effort only, and the guarantee rests solely on lease fencing and `statement_timeout`. | Real Redis + PostgreSQL test |
| C2 | **Redis ACL isolation.** `ratelimit` cannot read or write `larkova:*`; `broker` cannot read or write `rl:*`; neither can run commands outside its categories (for example `FLUSHALL`, `FLUSHDB`, `CONFIG`, `KEYS`, `ACL`, `SHUTDOWN`, `DEBUG`); the default user cannot authenticate; Dramatiq works with exactly the granted `broker` permissions. Each check asserts the specific `NOPERM`/`WRONGPASS` error. | Real Redis test |
| C3 | **Shutdown.** SIGTERM stops consumption; in-flight work completes within the stop timeout or is abandoned; abandoned attempts commit nothing and are recovered through their PostgreSQL leases (`lost`, then retried or failed per ADR-009 §7a). | Docker test: stop the worker container mid-task |
| C4 | **Dependency resolution.** `uv lock` pins `dramatiq` exactly (pyproject range `>=2.2.1,<2.3`); the resolved diff of `uv.lock` adds `dramatiq` and nothing else; the existing `redis` pin is unchanged; `pip-audit` passes. | Lockfile diff and audit output in the Stage 1 report |
| C5 | **Host test approach.** `StubBroker` and an in-process `Worker` against real Redis run on the Windows host, and the same tests run in the Linux container. | Test runs on both |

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
bound to that loop): covered by Stage 1 tests. `TimeLimit` may not stop a stuck coroutine (C1);
correctness does not depend on it. Windows host behaviour: the Linux container is canonical
(C5). Licence: gated by D2.

## Follow-up decisions

- D2 (licence) before Stage 1.
- Multiple queues / priorities: deferred until a second class of work exists (M2b/M2c).
- Production Redis (TLS, managed service, ACL management): M7.
