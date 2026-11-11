# ADR-008: Task queue and background worker (Dramatiq on Redis)

- **Status:** **Conditionally accepted** (owner, 2026-11-11): the Dramatiq/Redis architecture is
  accepted. The licensing condition is **satisfied**: D2 was approved 2026-11-11 for the scope and
  conditions in "Licensing decision (D2)" below. Acceptance remains **conditional on evidence
  C1–C5**: proven in Stage 1, except C1d (Stage 4) and C3b (Stage 5) (S1-D2). Neither acceptance nor
  D2 authorizes any implementation stage or installing the dependency.
  Decision numbers: [M2A-DECISION-REGISTER.md](M2A-DECISION-REGISTER.md).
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

### Licensing decision (D2, approved 2026-11-11)

Dramatiq is licensed LGPLv3 or later. The owner approved its use for this scope only:

- **unmodified** Dramatiq, including the `redis` extra, installed from PyPI and imported as a library;
- used internally by Larkova's backend and worker services;
- in a **hosted SaaS** deployment, where customers access the service and do not receive copies of
  the software;
- Larkova's own application code keeps its chosen licence.

Binding conditions:

1. **No modification.** Dramatiq is never forked, patched or vendored; any modification requires a
   new licensing review.
2. **Exact version pinned** (`dramatiq[redis]==2.2.1`, C4; any version change requires review and an
   inventory update), and its licence text and copyright notices retained: the licence files shipped
   inside the installed package are never stripped from hosted environments or images. Copies of the
   licence text in the repository become part of the distribution review (condition 4) if
   distribution is ever considered.
3. **Listed in the dependency and licence inventory**
   ([DEPENDENCY_INVENTORY.md](../legal/DEPENDENCY_INVENTORY.md)), in the same commit that adds it.
4. **Distribution requires a separate review.** Before any Docker image, executable, on-premise
   installation or other copy containing Dramatiq is distributed to customers, a separate LGPL
   distribution-compliance review is required (licence notices, providing the library's source, and
   the means to replace or modify the library, as applicable to the distribution arrangement).
5. **No change of deployment model** is implied by this approval.

This is an engineering and project licensing decision, not a formal legal opinion.

### Configuration

| Aspect | Decision |
| --- | --- |
| Broker | `RedisBroker`, namespace **`larkova-tasks`** (S1-D1), on a **separate Redis logical database** from the M1 rate limiter. The logical database and namespace are **organization only, not a security boundary**: any client authenticated to Redis can `SELECT` another logical database. **`maintenance_chance=0`** (S1-D13): Dramatiq's probabilistic maintenance, including its `KEYS`-based dead-worker scan and its dead-letter expiry, never runs. Recovery is PostgreSQL's (the scheduler, Stage 5), and Redis cleanup is performed by the scheduler by exact key name (see Follow-up decisions). Connection settings are non-secret (`TASK_BROKER_HOST`, `TASK_BROKER_PORT`, `TASK_BROKER_DB`, `TASK_BROKER_USERNAME`); the password is read from a secret file (`TASK_BROKER_PASSWORD_FILE`), and **no connection URL contains credentials** (S1-D3, S1-D11). |
| Redis credentials (D13) — **the security boundary** | Redis ACL users, default user disabled. **`broker`**: keys exactly `~larkova-tasks` (Dramatiq 2.2.1 passes the bare namespace as `KEYS[1]` to its dispatch script) and `~larkova-tasks:*`. **`ratelimit`**: keys `~larkova:*`, which match the existing M1 rate-limit keys (`larkova:{scope}:acct:…`, `larkova:{scope}:ip:…`) unchanged and do not match `larkova-tasks…`. Each user receives only the commands it needs; the final command sets are fixed by C2. **`KEYS` is never granted**: ACL key patterns do not restrict it, so it would expose key names in other logical databases, including rate-limit keys that contain client IP addresses. Passwords come only from Compose **secret files** mounted at `/run/secrets/…`; Redis generates its ACL file from them at start-up on a tmpfs (mode `0600`). No password appears in environment variables, process arguments or URLs (S1-D3). Credentials per service: API `ratelimit` (and `broker` only from Stage 3, S1-D9); worker `broker`; scheduler `broker` only from Stage 5. The M1 `REDIS_URL` stays credential-free; its username and password-file path are separate settings. Isolation is proven by C2. |
| Message encoding | JSON only (never pickle); a test asserts the encoder |
| Message contents | `{task_id, organization_id, client_id, created_by_user_id, dispatch_generation}`, identifiers only, never payloads; the message grants no authority (ADR-009) |
| Actors | One `async def` actor, `execute_task`, through the `AsyncIO` middleware. The SQLAlchemy engine is created **inside** the worker's event loop, never imported from the API process. |
| Retries | Dramatiq `max_retries = 0`. **Retries are owned by the database** (D3, ADR-009). |
| Timeouts (D15) | Primary: cooperative `asyncio.wait_for` per task type (default 60 s, maximum **900 s**). Dramatiq `TimeLimit` is configured at **1,200 s** (900 s + 300 s margin), passed in **milliseconds** as `TimeLimit(time_limit=1_200_000, interval=1_000)` from a single named conversion of the seconds setting; settings validation refuses to start unless it is ≥ maximum task timeout + 300 s. **`TimeLimit` is not relied on as a reliable hard stop until C1 proves it**: it interrupts actor threads with an asynchronous exception and cannot interrupt system calls, while with the `AsyncIO` middleware the coroutine runs on the event-loop thread. **Correctness never depends on it:** a run that outlives its lease cannot commit anything (ADR-009 §3–§5), and every database statement is bounded by `statement_timeout`. Handlers must be non-blocking `async` code; blocking calls in a handler are a defect. |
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

### Acceptance conditions (all must pass before this ADR can be accepted)

C1–C5 are proven in Stage 1, except two parts that need task leases, which do not exist in
Stage 1 (S1-D2): **C1d** (a timed-out attempt cannot commit) is proven in **Stage 4**, and
**C3b** (abandoned work is recovered through PostgreSQL leases) in **Stage 5**. Stage 1 test details
are in the approved Stage 1 execution plan (revision 4).

| ID | Condition | Evidence required |
| --- | --- | --- |
| C1 | **Timeout behaviour with async actors.** A coroutine exceeding its cooperative timeout is cancelled; it then issues **no further database statements** (verified from `pg_stat_activity` and the statement log), its connections return to the pool rolled back, and the **test harness records a timeout result** (Stage 1 has no task attempts). Cancellation is checked to stop the query **on the server**; `statement_timeout` is the fallback. Separately: `TimeLimit`, tested with small values in milliseconds, is measured for **worker-thread interruption** and **event-loop task outcome** independently; if it does not stop the async work, this ADR is corrected to call `TimeLimit` best effort only. **C1d (Stage 4):** a timed-out attempt cannot commit (lease fencing, ADR-009). | Real Redis + PostgreSQL test (C1d: Stage 4 tests) |
| C2 | **Redis ACL isolation.** The **real M1 rate limiter** works with `ratelimit` and cannot touch `larkova-tasks` keys; the **real Dramatiq lifecycle** (enqueue, fetch, acknowledge, negative acknowledgement, delayed delivery, dead-letter, heartbeats, scripts) works with `broker` under its final ACL, every observed key matching `larkova-tasks` or `larkova-tasks:*`, and `broker` cannot touch `larkova:*`; neither user can run commands outside its set (for example `FLUSHALL`, `FLUSHDB`, `CONFIG`, `KEYS`, `ACL LIST`, `SHUTDOWN`, `DEBUG`); the disabled default user gets `WRONGPASS`, an unauthenticated connection `NOAUTH`; every negative test uses a fresh connection identity-checked with `ACL WHOAMI`. | Real Redis test |
| C3 | **Shutdown.** **C3a (Stage 1):** with one worker thread, a job held until its worker thread's stop request is observable completes and commits its completion marker; a message queued behind it never starts; messages enqueued after consumption has stopped are never fetched; a forced kill leaves a start marker without a completion marker. The fate of abandoned messages in Redis is recorded as evidence, not promised. **C3b (Stage 5):** abandoned attempts commit nothing and are recovered through their PostgreSQL leases (`lost`, then retried or failed per ADR-009 §7a). | Docker test (C3b: Stage 5 tests) |
| C4 | **Dependency resolution.** `pyproject.toml` declares `dramatiq[redis]==2.2.1` (an exact pin, by D2 condition 2; any version change requires review); `uv.lock` resolves it exactly; the resolved diff of `uv.lock` adds `dramatiq` and nothing else; the existing `redis` pin is unchanged; its resolved transitive runtime dependencies are reviewed for licence and copyleft implications (inventory rule); `pip-audit` passes; the inventory row is added in the same commit. | Lockfile diff, audit output and inventory diff in the Stage 1 report |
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
- New settings, each added to `.env.example` with a comment **in the stage that first uses it**
  (no setting is introduced before its consumer exists). Stage 1: `REDIS_USERNAME`,
  `REDIS_RATELIMIT_PASSWORD_FILE`, `TASK_BROKER_HOST`, `TASK_BROKER_PORT`, `TASK_BROKER_DB`,
  `TASK_BROKER_USERNAME`, `TASK_BROKER_PASSWORD_FILE`, `WORKER_THREADS`, `TASK_MAX_TIMEOUT_SECONDS`,
  `TASK_HARD_TIME_LIMIT_SECONDS`, `WORKER_STATEMENT_TIMEOUT_MS`,
  `WORKER_IDLE_IN_TRANSACTION_TIMEOUT_MS`. Later stages: lease, renewal and unit-of-work settings
  (Stage 4); `TASK_RECONCILE_INTERVAL_SECONDS`, `TASK_DISPATCH_TIMEOUT_SECONDS`,
  `TASK_BROKER_DEAD_LETTER_RETENTION_HOURS`, `POSTGRES_SCHEDULER_PASSWORD` (Stage 5; ADR-006
  Amendment 3); `TASKS_DIAGNOSTIC_TYPES_ENABLED`, `TASK_MAX_ACTIVE_PER_CLIENT`,
  `TASK_CREATE_RATE_PER_MINUTE` (Stages 2–3). Secrets are only ever file paths in configuration.
- The worker shares the `larkova_app` database role with the API (accepted design): compromising
  the worker process is equivalent, at the database level, to compromising the API's database
  role. Stage 1 verifies the worker receives no additional privilege; a separate worker role would
  need a new ADR.

**Risks.** Async actors run on an event-loop thread inside Dramatiq (asyncpg engines must be
bound to that loop): covered by Stage 1 tests. `TimeLimit` may not stop a stuck coroutine (C1);
correctness does not depend on it. Windows host behaviour: the Linux container is canonical
(C5). Licence: D2 approved for hosted, unmodified, server-side use only; any distribution to
customers needs a separate review (D2 condition 4).

## Follow-up decisions

- LGPL distribution-compliance review before any distribution of software containing Dramatiq
  (D2 condition 4).
- **Stage 5 broker cleanup by exact key names** (required because maintenance is disabled,
  S1-D13): dead workers' acknowledgement records and their message entries, and expired
  dead-letter entries (`<queue>.XQ` and `.XQ.msgs`, retention `TASK_BROKER_DEAD_LETTER_RETENTION_HOURS`,
  proposed default 168 h), never using `KEYS` or `SCAN`. The scheduler receives the `broker` secret
  only in Stage 5, and that mount is part of the Stage 5 plan. A Redis heartbeat timeout **never**
  authorizes a stale worker to commit; ADR-009's lease fencing remains authoritative.
- PostgreSQL passwords are still passed as environment variables (M1 configuration, S1-D10);
  moving them to secret files is a separate security follow-up.
- Multiple queues / priorities: deferred until a second class of work exists (M2b/M2c).
- Production Redis (TLS, managed service, ACL management): M7.
