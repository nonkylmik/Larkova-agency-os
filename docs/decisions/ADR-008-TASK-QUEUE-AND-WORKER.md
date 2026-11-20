# ADR-008: Task queue and background worker (Dramatiq on Redis)

- **Status:** **Conditionally accepted** (owner, 2026-11-11): the Dramatiq/Redis architecture is
  accepted. The licensing condition is **satisfied**: D2 was approved 2026-11-11 for the scope and
  conditions in "Licensing decision (D2)" below. Acceptance remains **conditional on evidence
  C1–C5**: proven in Stage 1, except C1d (Stage 4) and C3b (Stage 5) (S1-D2). Neither acceptance nor
  D2 authorizes any implementation stage or installing the dependency.
  Decision numbers: [M2A-DECISION-REGISTER.md](M2A-DECISION-REGISTER.md).
  **Amendment 1** (worker process, health and shutdown; below): design frozen by the owner
  2026-11-20 (Stage 1e plan, revision 15 final; S1e-D1–S1e-D15), with two corrections to item 2
  after the Stage 1e.1 dependency probe (allowlist entry 1, gate G1; task names, check G6a).
  Implementation is pending in commits 1e.1–1e.3, each separately authorized (S1e-D13). The
  amendment does not change the conditional acceptance above.
- **Date:** 2026-11-11 (Amendment 1: 2026-11-20)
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
| `worker` | `python -m app.workers.main` (Amendment 1) | Executes tasks |
| `scheduler` | `python -m app.workers.reconciler` | Re-dispatches due tasks and recovers expired leases, through the `dispatch` functions only, as the separate database identity `larkova_scheduler` (ADR-006 Amendment 3) |

Both depend on `migrate` completing successfully. Worker health: a local heartbeat file checked by
the `worker` service's Compose health check (Amendment 1). This mechanism is the worker's only;
Amendment 1 does not define the scheduler's health check, which belongs to the Stage 5 scheduler
plan. Worker graceful shutdown: a shutdown request stops consumption and gives worker threads up
to `WORKER_SHUTDOWN_TIMEOUT_SECONDS` to finish their current messages, within a bounded total
shutdown (Amendment 1); work still running is abandoned when the process ends and, once task
execution and lease recovery are implemented, is recovered through its database lease (ADR-009).

Docker Compose remains the canonical runtime (ADR-002). On the Windows host, tests use
`StubBroker` and an in-process `Worker` against a real `RedisBroker`; Dramatiq's process-spawning
CLI is not used (Amendment 1). Stage 1 verifies this approach first.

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
- Dramatiq's role is deliberately thin: transport, worker threads and delayed delivery; the
  process lifecycle belongs to Larkova's entrypoint (Amendment 1). Every guarantee lives in
  PostgreSQL, so the library could be replaced without changing the task model.
- Redis remains reconstructible-only (no persistence in development); lost messages are re-sent by
  the scheduler.
- New settings, each added to `.env.example` with a comment **in the stage that first uses it**
  (no setting is introduced before its consumer exists). Stage 1: `REDIS_USERNAME`,
  `REDIS_RATELIMIT_PASSWORD_FILE`, `TASK_BROKER_HOST`, `TASK_BROKER_PORT`, `TASK_BROKER_DB`,
  `TASK_BROKER_USERNAME`, `TASK_BROKER_PASSWORD_FILE`, `WORKER_THREADS`, `TASK_MAX_TIMEOUT_SECONDS`,
  `TASK_HARD_TIME_LIMIT_SECONDS`, `WORKER_STATEMENT_TIMEOUT_MS`,
  `WORKER_IDLE_IN_TRANSACTION_TIMEOUT_MS`, `WORKER_SHUTDOWN_TIMEOUT_SECONDS`,
  `WORKER_LOOP_STALL_SECONDS` (Amendment 1). Later stages: lease, renewal and unit-of-work settings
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

## Amendment 1 (2026-11-20): worker process, health and shutdown

**Status.** Design frozen by the owner on 2026-11-20 (Stage 1e plan, revision 15 final; decisions
S1e-D1–S1e-D15 in [M2A-DECISION-REGISTER.md](M2A-DECISION-REGISTER.md)). Item 2's allowlist
entry 1 and its task-name rule were corrected by the owner on 2026-11-20 after gate G1 and probe
check G6a of the Stage 1e.1 dependency probe. Implementation follows in three commits, each
separately authorized (S1e-D13): 1e.1 (in-process runtime), 1e.2 (process lifecycle) and 1e.3
(deployment). Until they are accepted, this amendment states the required design, not existing
behaviour.

**Why.** Dramatiq 2.2.1's process launcher (the `dramatiq` CLI) handles only import and
broker-connection errors from `Worker.start()`. When the worker database's boot fails with a
`MiddlewareError`, `Worker.stop()` is never called and the non-daemon event-loop thread keeps the
process alive; its shutdown waits up to 600 s by default and ends with an unbounded event-loop
join. Neither can be fixed without modifying Dramatiq, which D2 forbids.

1. **Entrypoint (S1e-D1, S1e-D8).** `python -m app.workers.main`: one process, one Dramatiq
   `Worker`, public Dramatiq API only; scaling by more containers, never child processes. Its first
   operation installs the SIGTERM and SIGINT handlers, which only record a shutdown request. The
   worker refuses to start (exit 73) unless it runs on CPython 3.12 or 3.13 with the GIL enabled,
   its heartbeat directory is exactly as required, no other `Worker` exists in the process, and
   every `TimeLimit` watchdog thread is alive after the entrypoint has emitted `process_boot`
   itself. In Compose it runs under `init: true`. `TimeLimit` remains a best-effort worker-thread
   interruption backstop, not an execution deadline.
2. **Actors and database access (S1e-D9).** Every actor is declared through Larkova's
   `worker_actor`; any other actor is refused when declared, at boot and per message. Each handler
   is bound to its message on the worker thread; a handler without message context on a worker
   thread, or whose effective time limit is outside 61–3,600 s or infinite, is refused before it
   runs. Handlers never receive the engine: each gets a handler-scoped database object usable only
   from the handler's own task and only while it runs, and every statement and transaction
   operation is refused unless issued by the task that owns the connection. A task belongs to the
   handler whose task or execution context created it, through any number of descendants.
   Handlers may not create tasks: any task other than an exactly identified library-internal one
   fails the handler, even if it has finished; a task that cannot be attributed, or whose
   attribution conflicts, fails every affected handler and stops the worker from accepting
   further handlers. A handler counts as finished only when its coroutine, every task attributed
   to it and its connections have ended. A connection counts as cleaned up only when it was
   returned without an open transaction or its driver connection is confirmed closed; otherwise
   the handler stays registered and disposal is deferred. Driver-level connection access is
   forbidden by contract and a static scan; it is not enforced at runtime.

   **Library-internal task allowlist (exact).** A task is library-internal only if both its
   coroutine's code object and its creator's code object match one of these pairs by identity.
   The creator is the first frame above `create_task` whose file is outside the standard-library
   `asyncio` package. For entry 1 there is a third identity check: the next frame above the
   creator whose file is outside the standard-library `asyncio` package (the creator's immediate
   caller outside `asyncio`) must be the code object of
   `sqlalchemy.ext.asyncio.engine.AsyncConnection.__aexit__`. Every comparison is by code-object
   identity, never by name. The allowlist is bound to SQLAlchemy 2.1.8 and asyncpg 0.32.0, a
   version test fails on any upgrade until it is revalidated, and any other task fails closed.

   | # | Coroutine | Creator | Creator's immediate caller outside `asyncio` |
   | --- | --- | --- | --- |
   | 1 | `sqlalchemy.ext.asyncio.engine.AsyncConnection.close` | `sqlalchemy.ext.asyncio.base._run_to_completion` | `sqlalchemy.ext.asyncio.engine.AsyncConnection.__aexit__` (required) |
   | 2 | `asyncpg.connection.Connection._cancel` | `asyncpg.connection.Connection._cancel_current_command` | not checked |
   | 3 | `sqlalchemy.dialects.postgresql.asyncpg.AsyncAdapt_asyncpg_connection._terminate_graceful_close` | `sqlalchemy.connectors.asyncio.AsyncAdapt_terminate.terminate` | not checked |

   **Entry 1 correction (gate G1, 2026-11-20; owner decision C2).** The frozen design (Stage 1e
   plan, revision 15 final) named entry 1's creator as "SQLAlchemy's `AsyncConnection`
   context-manager exit", which the owner fixed as the code object of
   `AsyncConnection.__aexit__`. The mandatory creator-identity gate G1 contradicted that. With
   SQLAlchemy 2.1.8, asyncpg 0.32.0 and Dramatiq 2.2.1 on CPython 3.12.14, 3.12.16, 3.13.15 and
   3.13.18 (Windows host and Linux), every close task created on exit from `async with
   engine.connect()` and `async with engine.begin()` (two per environment, ten in total) had the
   coroutine `AsyncConnection.close`, the creator `_run_to_completion` (defined in
   `sqlalchemy/ext/asyncio/base.py`, which calls `asyncio.create_task`) and, as its immediate
   caller outside `asyncio`, `AsyncConnection.__aexit__`, which awaits that helper. Entries 2 and
   3 matched the frozen pairs in every environment, and those paths created no other task.
   `_run_to_completion` is a private, general-purpose helper, so the creator alone would also
   accept code that calls it directly; requiring `AsyncConnection.__aexit__` as its immediate
   caller keeps the frozen intent (the connection's context-manager exit) and refuses any other
   caller at runtime. No other code object is accepted for entry 1.

   **Task names (S1e-D15).** The task factory forwards `create_task`'s keyword arguments to
   `asyncio.Task` unchanged. Explicitly given task names and contexts are preserved on CPython
   3.12 and 3.13. A task created without a name is the one exception: on CPython 3.13 (observed
   on 3.13.15 and 3.13.18), `create_task` sets the name of a factory-created task to the string
   `"None"`, where the default would be `"Task-N"`; CPython 3.12 (3.12.14 and 3.12.16) keeps
   `"Task-N"`. The runtime never relies on task names.
3. **Worker health (S1e-D2).** Applies to the `worker` service only, not to the scheduler.
   Replaces the Redis heartbeat key; no Redis ACL change. A heartbeat file in a directory of mode
   exactly `0700`, file mode exactly `0600`, both owned by the worker user; deleted at process
   start and at shutdown, replaced atomically, written only after the event loop has answered and
   while every worker and consumer thread is alive. The health check accepts it only if it is
   fresh and belongs to the running process (process ID and start time). It proves
   responsiveness, not task success. Compose does not act on an unhealthy status.
4. **Shutdown (S1e-D3, S1e-D7, S1e-D10).** A shutdown request (SIGTERM, or the worker's own
   degraded state) stops consumption. `WORKER_SHUTDOWN_TIMEOUT_SECONDS` (T; default 30 s, 1–600)
   is the time worker threads get to finish their current messages, not a guaranteed execution
   time; Dramatiq separately allows consumer threads up to T to stop. The whole shutdown is
   bounded at 2T + 20 s from the first request (at most 1,220 s), after which the process
   terminates; Compose `stop_grace_period` is 1,230 s. The 20 s is the shutdown budget left after
   the two joins, not an allocation to later phases. If cleanup cannot complete within the bound,
   including when Redis is unreachable, the process ends with exit 71. The engine is disposed of
   only when no worker thread is alive, no handler (with its tasks and connections) is registered,
   no connection is checked out and task tracking is intact; otherwise disposal is deferred and
   the exact state is recorded. A clean exit (0) requires every worker and consumer thread, the
   event loop and its default executor to have ended, the loop to be closed and the engine to have
   been disposed of. Every non-zero exit writes at most one best-effort diagnostic line directly
   to standard error and then terminates immediately (`os._exit`), without logging; diagnostic
   output never delays termination. Exit codes: 0 clean, 70 failed start, 71 shutdown incomplete
   or unconfirmed or degraded self-shutdown, 72 event loop stalled, 73 refused before start. Work
   still running is abandoned when the process ends and, once task execution and lease recovery
   are implemented (Stages 4–5), is recovered through its database lease (ADR-009). After
   `Worker.stop()`, the broker's Redis client is closed with `broker.client.close()`: `RedisBroker`
   does not override Dramatiq's `Broker.close()`, which does nothing, so closing the broker alone
   releases nothing.

   **Shutdown requested before `Worker.start()`.** The main thread checks for a shutdown request
   between the start-up steps. If one is seen before `Worker.start()` begins: (a) once
   `process_boot` has run, `TimeLimit`'s watchdog thread, which Dramatiq 2.2.1 provides no way to
   stop, must be inert (it holds no deadlines), otherwise exit 71; (b) once the broker has been
   built, its Redis client is closed with `broker.client.close()` (no connection exists yet:
   redis-py connects on first use); (c) no worker database engine and no event-loop thread may
   exist, and the only live threads may be the main thread, the diagnostic-writer thread and, once
   `process_boot` has run, the `TimeLimit` watchdog thread, otherwise exit 71. Only when (a)–(c)
   hold does the process exit 0 (`shutdown_before_start`). A request that arrives after this
   check is handled by the normal shutdown once `Worker.start()` has returned.
5. **Blocked event loop (S1e-D4).** A watchdog thread checks the event loop with a plain callback;
   without an answer within `WORKER_LOOP_STALL_SECONDS` (default 60 s, 10–600) the process
   terminates (exit 72). The watchdog stays active during shutdown until the event loop is
   intentionally stopped. Work in progress is abandoned and PostgreSQL rolls back its open
   transactions.
6. **Degraded worker (S1e-D9, S1e-D10).** A handler still running after its worker thread was
   released (for example after `TimeLimit`, which does not stop the handler's coroutine), a lost
   worker or consumer thread, a failed watchdog or a task-tracking fault puts the worker into a
   permanent degraded state: it accepts no further handlers and shuts itself down within the same
   bound, exiting 71.
7. **Failed start (S1e-D10).** Worker boot is bounded at 15 s (Stage 1c) and its cleanup at 10 s;
   if cleanup cannot be confirmed, the process terminates (exit 70).
8. **Operational limitation (S1e-D14).** If starting the worker's internal diagnostic-writer thread
   hangs at process start, nothing recovers automatically: the Compose health status becomes
   unhealthy, but neither the restart policy nor Compose acts on it. Recovery is manual:
   `docker compose kill worker` followed by `docker compose up -d worker` (immediate), or
   `docker compose restart --timeout 1230 worker`.
9. **Evidence (S1e-D6, S1e-D11).** The subprocess and signal evidence, C3a included, runs in the
   Linux container and in CI and is skipped on the Windows host, with that reason. Task-tracking
   evidence is required on CPython 3.12 and 3.13.
10. **Carried forward.** Stage 4 entry requirements (S1e-D12): messages refused while a worker is
    degraded must remain recoverable, not dead-lettered; acknowledgements stranded by a deadline
    exit, a loop stall, a lost thread or a forced kill must be recoverable through leases or
    Stage 5 recovery. T's 600 s maximum is revisited at Stage 4 against the lease duration
    (S1e-D7). For the later deployment and monitoring milestone: monitoring must alert on a
    persistently unhealthy worker.
