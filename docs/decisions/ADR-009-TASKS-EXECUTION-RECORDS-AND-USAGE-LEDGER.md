# ADR-009: Tasks, execution guarantees, execution records and usage ledger

- **Status:** **Accepted** (owner, 2026-11-11) at the architecture and decision-documentation level.
  Implementation is not authorized by this acceptance; every implementation detail must still be
  demonstrated by the tests this ADR requires. Decision numbers:
  [M2A-DECISION-REGISTER.md](M2A-DECISION-REGISTER.md).
- **Date:** 2026-11-11
- **Deciders:** Project owner; Principal Software Architect (AI-assisted)
- **Supersedes:** — (replaces the M2a/M2c *design sketches* for `tasks`, `task_events`,
  `agent_runs`, `agent_run_steps` and `usage_records` in DATA_ARCHITECTURE.md §3; decision D7)

## Context

M2a builds the task execution foundation that later AI employees (M2b/M2c) will use, without AI
providers, agents, integrations or approval workflows. It must provide durable work, reliable
execution and recovery, per-client isolation, identity-aware authorization at execution time,
traceable history and measured usage. Queue mechanics are in ADR-008; permissions in ADR-005
Amendment 2; database roles, RLS and provisioning in ADR-006 Amendment 3.

The behaviours below were verified on PostgreSQL 18.6 during planning (proposal revisions 6–10)
with disposable instances. Those experiments are not part of the repository; the Stage 2–5 tests
re-establish every behaviour this ADR relies on.

## Decision

### 1. Task model

- A **task** is a durable, client-scoped unit of work: `organization_id`, non-null `client_id`,
  non-null `created_by_user_id`. Organization-level tasks (no client) are out of scope.
- Only **registered, code-defined task types** exist. Each declares an input and output Pydantic
  schema (`extra="forbid"`), required permissions, allowed permissions, timeout (≤ 900 s),
  `max_attempts` (1–10) and `access`. **M2a permits only `access = read_only`** (D20).
- Types in M2a: diagnostic `echo`, `sleep`, `fail-then-succeed` (enabled only when
  `TASKS_DIAGNOSTIC_TYPES_ENABLED=true`, which settings validation refuses in staging/production),
  and `brand_profile.completeness_check` (read-only; D8).
- **Authority:** a task executes on its **creator's current authority** (D5, ADR-003 rule 3). The
  handler runs as `Principal.system("<type key>", organization_id, on_behalf_of_user_id=creator)`
  with the client in context, so RLS checks the creator's live authority on every statement.
- **Current authority (one definition, used everywhere).** The creator has current authority over
  the client if, and only if: `users.status = 'active'`, **and** an `organization_memberships` row
  for (organization, creator) has `status = 'active'`, **and** either that membership's role is
  `owner` or a `client_access_grants` row exists for (organization, client, creator). The client
  role is the grant's role, or `client_manager` for owners. This is exactly what M1's RLS helpers
  `app.acting_user_has_org_role` and `app.acting_user_has_grant` already evaluate (migration
  `0004`), what the scheduler's `dispatch.creator_has_client_access` evaluates (ADR-006 Amendment
  3), and what the worker's authority resolver evaluates. The API path is consistent: a disabled
  user's session is revoked and only an active membership is loaded. An equivalence test proves the
  three database/worker evaluations agree on every combination (§11).
- **Read scope:** which tasks a user may list or read is defined in ADR-005 Amendment 2 (decision
  D38).
- **Message** (ADR-008): `{task_id, organization_id, client_id, created_by_user_id,
  dispatch_generation}`. It grants nothing; every field is checked against the task row.

### 2. State machine (enforced by a database trigger)

The trigger function is `SECURITY INVOKER` with `search_path = pg_catalog, pg_temp`; violations raise
SQLSTATE 23514. "DB role" is `current_user` when the trigger fires.

| From → To | Who (DB role) | Conditions |
| --- | --- | --- |
| *(insert)* → `queued` | `larkova_app` (API) | `attempt_count = 0`, `dispatch_generation = 1`, no lease |
| `queued → queued` | `larkova_task_dispatcher` only (new generation) | generation exactly +1; only `dispatch_generation`, `last_dispatched_at`, `scheduled_for` and `updated_at` change. (A worker re-sending an early message with the same generation, D22, changes no row.) |
| `queued → running` | `larkova_app` (worker claim) | `attempt_count + 1`; new lease token; generation unchanged |
| `queued → cancelled` | `larkova_app` (API cancel) | `cancel_requested_at` set |
| `queued → failed` | **`larkova_task_dispatcher` only** | `error_code = 'authorization_revoked'`; attempts, generation, lease and payload unchanged; `finished_at` set; the creator has no access on the trigger's own snapshot (ADR-006 Amendment 3) |
| `running → running` | `larkova_app` (renewal, cancellation request) | same lease token |
| `running → succeeded` / `failed` / `cancelled` / `queued` | `larkova_app` (worker, lease-guarded) | lease cleared; `queued` requires generation + 1 |
| `running → queued` / `failed` / `cancelled` | `larkova_task_dispatcher` (lease recovery) | `lease_expires_at < clock_timestamp()`; `failed` only with `worker_lost` |
| any change to a finished task; anything else | nobody | rejected |

`awaiting_approval` is a reserved status value that no M2a transition reaches (D6).

In every `larkova_task_dispatcher` branch the trigger checks, in order: the role; that
`current_setting('transaction_isolation') = 'read committed'` (else SQLSTATE 25000); the fields; and
only then the access helper. Branches for `larkova_app` never reference schema `dispatch`.

**Execution-time denial (D23).** If the creator can still see the task but lacks the required
permissions, the worker claims (an attempt with outcome `denied`), records the event and audit
entry, then makes the guarded `running → failed` (`authorization_revoked`). No worker path makes
`queued → failed`.

### 3. Guarantees (normative, D14)

| Property | Guarantee |
| --- | --- |
| Message delivery | **At least once.** Messages may be duplicated or lost; lost ones are re-sent by the scheduler. |
| Dispatch | **Only the current dispatch generation can claim.** A stale-generation message is acknowledged with no attempt, no event and no row change. |
| Handler execution | **Not exactly once.** A handler may run more than once for one task, and briefly concurrently with another run. |
| Lease | **At most one valid lease holder per task at any time** (current `lease_token` and `lease_expires_at > clock_timestamp()`, by the database clock). |
| Outcome | **At most one committed final outcome, and at most one committed successful outcome**, committed only by the valid lease holder and never after cancellation was requested. |
| Stale workers | Commit nothing: no result, outcome, step, event or usage entry. |
| Attempts vs outcomes | An **attempt** is one successful claim (one `task_executions` row). A **retry** is a new attempt after a retryable failure; a re-delivered message is not a retry. The **final outcome** is the task's terminal status. `UNIQUE (task_id) WHERE status = 'succeeded'` on `task_executions` prevents two successful attempts. |

Handler side effects: M2a handlers have none outside the database. Future external side effects
require idempotency keys derived from `(task_id, step key)`.

### 4. Guarded writes: lock first, then decide with `clock_timestamp()`

- `now()` is the transaction start time and is never used for lease decisions.
- A time condition inside a single `UPDATE … WHERE` is **not safe**: under READ COMMITTED, PostgreSQL
  keeps a `WHERE` result evaluated before a row-lock wait unless the blocker committed a change to
  that row (verified: a single-statement guard committed after the lease expired when the blocker
  rolled back).
- **Pattern for every lease-sensitive write:** (1) `SELECT … FROM tasks WHERE id = :id FOR UPDATE`
  (all waiting happens here); (2) the guarded `UPDATE` with `clock_timestamp()`, which can no longer
  wait; (3) commit immediately. The lock lasts until commit, and recovery needs the same lock.
- One repository helper implements this; a code-scan test fails on any worker write to task-system
  tables that bypasses it. The helper's lock statement also asserts READ COMMITTED (D30).

| Path | Guard (evaluated after the lock) |
| --- | --- |
| Claim | `status='queued' AND dispatch_generation=:gen AND scheduled_for <= clock_timestamp() AND cancel_requested_at IS NULL`; sets `lease_expires_at = clock_timestamp() + :lease` |
| Renewal | `status='running' AND lease_token=:t AND lease_expires_at > clock_timestamp()`; returns `cancel_requested_at` |
| Step write | same lease guard |
| Final success / failure / cancel / retry | lease guard (success also `cancel_requested_at IS NULL`), in the order of §5 |
| API cancel | state only: queued → cancelled (200); running → `cancel_requested_at` (202); finished → 409 |

Worker writes are lease-guarded; API writes are state-guarded (the API never holds a lease);
scheduler writes are lock-, state- and time-guarded (ADR-006 Amendment 3). Recorded times use
`clock_timestamp()`.

### 5. Final-transaction order

| # | Statement |
| --- | --- |
| S1 | `SELECT status, lease_token, lease_expires_at, cancel_requested_at, last_event_seq FROM tasks WHERE id=:id FOR UPDATE` |
| — | Application pre-check against the locked row (a shortcut, not the authority); on failure, roll back |
| S2 | `UPDATE task_executions SET status='succeeded', finished_at=clock_timestamp(), … WHERE id=:exec AND task_id=:id AND status='running'` (exactly 1 row) |
| S3 | `INSERT task_events` with `sequence = last_event_seq + 1` |
| S4 | `INSERT usage_entries` (`task.execution_ms`) |
| **S5** | **Guarded `UPDATE tasks SET status='succeeded', … WHERE id=:id AND status='running' AND lease_token=:t AND lease_expires_at > clock_timestamp() AND cancel_requested_at IS NULL AND last_event_seq=:seq-1`: the last SQL statement** |
| — | 1 row → `COMMIT` immediately. 0 rows, or any error in S1–S5 → **roll back the entire transaction** |

After a rollback, a **separate** transaction (same template) commits `running → cancelled` if the
lease is still valid and cancellation was requested; otherwise nothing is written and recovery takes
over. The same template applies to final failure, final cancel and retry (the retry's guarded
transition also issues the new dispatch generation; its delayed message is sent only after commit).
The claim transaction is: lock, guarded claim, then the attempt, event and `task.attempt` usage
inserts, then commit; it creates the lease, so no lease check precedes it.

### 6. Transaction boundaries and isolation

**The rule:** no database transaction spans the handler's execution. A handler runs **outside any
transaction**, and touches client data only through **units of work**, each a separate, short,
bounded transaction.

**Unit of work (definition).** `execution.unit_of_work()` is one **new** `run_in_context`
transaction, `READ ONLY` in M2a, wrapping **one bounded read operation** (one service-function call,
for example "load the brand profile"). A handler that needs several reads uses several units, one
after another; units never nest and never overlap within one attempt. Each unit:

1. begins a new transaction under the delegated context (RLS applies to every statement);
2. **checks the lease** (current token, `status='running'`, `lease_expires_at > clock_timestamp()`)
   and **re-resolves the creator's current authority and effective permissions** (§1, ADR-005
   Amendment 2) inside the same transaction; on failure it raises `LeaseLost` or
   `AuthorizationLost` before any client-data statement runs;
3. runs the operation, which may contain **only database statements**: no external I/O, no
   sleeping, no awaiting other work;
4. commits (read-only) and returns plain data to the handler.

**Bounds.** Every statement is limited by `statement_timeout` (default 5 s) and every unit by
`TASK_UNIT_OF_WORK_MAX_SECONDS` (default 10 s, enforced with `asyncio.wait_for` plus
`idle_in_transaction_session_timeout` ≤ that value), both set per connection on the worker engine
(D16), never on the shared `larkova_app` role. A unit exceeding its bound is cancelled and rolled
back, and the attempt fails as `unit_of_work_timeout` (permanent, §7a).

**Connections.** Within one attempt, at most two connections are in use at once: (a) the current
unit of work **or** a claim, step or final transaction (these never overlap within an attempt), and
(b) the lease-renewal connection. Lease renewal runs every `lease/3` on its **own connection and
transaction**. Pool size: worker threads × 2.

### 6a. Authorization freshness during execution

| Change to the creator's authority | Detected by | Effect |
| --- | --- | --- |
| Loses client **visibility** (grant removed, user disabled, membership suspended or removed, owner demoted without a grant) | RLS on **every statement**; the next lease renewal; the next unit's step 2 | No client data is returned to any statement whose snapshot follows the revocation's commit. Renewal finds the task invisible, so the handler is cancelled and nothing is written by the worker (it cannot see the row). The lease expires, recovery requeues the task with a new generation, and the next scheduler pass fails it `authorization_revoked` (ADR-006 Amendment 3). |
| Keeps visibility but loses a **required permission** (role change) | The next unit's step 2 and **every lease renewal** (renewal re-resolves effective permissions, not only RLS) | The handler is cancelled; the worker makes the guarded `running → failed` (`authorization_revoked`, attempt `denied`), with the audit entry of ADR-005 Amendment 2. |

**Maximum staleness, stated exactly.**

- **Visibility changes (RLS):** take effect for every statement whose snapshot is taken after the
  revocation commits. No such statement returns client data. This does not depend on timing.
- **Permission-only changes:** detected at the **earlier** of the next unit-of-work start (step 2)
  and the next lease renewal. Renewals are scheduled every 20 s, so the **nominal bound is 20 s**.
  Under load a renewal can run late, but the **hard bound is the lease duration (60 s)**: if no
  renewal succeeds within the lease, the lease expires, the attempt is `lost`, and nothing it
  produced can be committed.
- **In-flight read:** a unit already past step 2 when the change commits may finish its bounded
  read (≤ 10 s), but that data can never be committed as a task result once the attempt is denied
  or its lease is lost (§4, §5).

**Lease lost while a unit is running.**

1. The renewal transaction finds the lease invalid and cancels the handler's `asyncio` task.
2. Cancellation propagates into the in-progress unit: its awaiting query is cancelled, the
   transaction is rolled back (it is read-only, so nothing can be committed), and the connection
   returns to the pool.
3. No further unit starts; the final transaction's guard (§5) rejects any result, step, event or
   usage entry from the attempt.
4. If query cancellation is slow, `statement_timeout` (5 s) and the unit bound (10 s) still end the
   statement; correctness does not depend on how fast cancellation is.

Stage 4 verifies with real PostgreSQL that cancelling a coroutine awaiting an asyncpg query stops
the query (no further statements from that attempt in `pg_stat_activity` or the statement log).
- **READ COMMITTED is required (D30):** set explicitly by the worker engine, asserted at startup and
  in the guarded-write helper. The analysis above is valid only under READ COMMITTED; under
  REPEATABLE READ guarded writes would fail with serialization errors rather than commit wrongly, but
  the guarantees are specified and tested only for READ COMMITTED.

### 7. Timeouts, retries, generations, recovery

- Timeouts (D15): cooperative timeout default 60 s, maximum 900 s; Dramatiq `TimeLimit` 1,200 s
  (a backstop not relied on until ADR-008 condition C1 proves it); lease 60 s, renewed every 20 s;
  startup refuses unless lease ≥ 3 × renewal interval. Correctness rests on lease fencing and
  `statement_timeout`, not on `TimeLimit`.
- Retries (D3): exponential backoff with jitter, 5 s base, 5 min cap, written to `scheduled_for`.
  The same formula exists in Python and in the scheduler's SQL; both are tested against one table.
- Dispatch generations (D19): created at 1; every new dispatch (scheduler re-send, retry, lease
  recovery) increments it under the row lock, and the message is sent after commit. On a claim that
  updates nothing, the worker classifies the locked row: generation mismatch → acknowledge, no
  write; current generation but not yet due → re-send with the remaining delay, same generation
  (D22); cancelled, finished or invisible → acknowledge.
- Recovery: the scheduler re-dispatches due queued tasks with stale dispatch and recovers expired
  leases through two `dispatch` functions; each pass is all-or-nothing (D26). Details and privileges:
  ADR-006 Amendment 3.
- Limits: per-client cap on active tasks (429); per-user creation rate limit.

### 7a. Idempotency and outcome semantics

**Idempotency key** (`POST /clients/{client_id}/tasks`):

- Header `Idempotency-Key`, optional; 1–128 characters from `[A-Za-z0-9._:-]`; otherwise 422.
- **Scope:** unique per **(client, creator, key)**: partial unique index `UNIQUE (client_id,
  created_by_user_id, idempotency_key) WHERE idempotency_key IS NOT NULL`. The same key from a
  different user, or in a different client, is independent.
- **Lifetime:** as long as the task row exists (no expiry in M2a).
- **Request fingerprint:** SHA-256 (hex) of the canonical JSON of `{type, type_version, title,
  payload}`, where `payload` is the **validated** Pydantic model dumped with `mode="json"`, and
  canonical JSON means UTF-8, keys sorted, separators `,` and `:`, no insignificant whitespace.
  Semantically equal inputs therefore produce the same fingerprint.
- **Replay:** same key, same fingerprint → **200** with the existing task, whatever its status
  (including `failed` or `cancelled`; a client wanting a new run uses a new key). Same key,
  different fingerprint → **409** `idempotency_key_conflict`; nothing is created or changed.
- **Concurrent identical requests:** the unique index decides; the loser catches the unique
  violation, re-reads the winner's row in a new transaction, and returns 200 (same fingerprint) or
  409 (different).
- Without a key, every request creates a new task.

**Error classes and outcomes.** `attempt_count` is incremented at claim, so **every** claimed
attempt counts toward `max_attempts`, whatever its outcome.

| Event during an attempt | Attempt status | Task transition | Retried? | Task `error_code` when final |
| --- | --- | --- | --- | --- |
| Handler returns valid output | `succeeded` | `running → succeeded` | — | — |
| `RetryableTaskError`, or an unexpected exception (recorded as `internal_error`, sanitized) | `failed` | `running → queued` with backoff if `attempt_count < max_attempts`, else `running → failed` | yes, until exhausted | the last attempt's code; event data `reason = attempts_exhausted` |
| Cooperative timeout | `timed_out` | as the row above (retryable unless the type sets `retry_on_timeout = false`) | yes, until exhausted | `timeout` |
| `PermanentTaskError`; output fails its schema; input fails its schema at execution; `handler_write_forbidden`; `unit_of_work_timeout` | `failed` | `running → failed` | no | the error's code |
| Worker lost (lease expired; recovered by the scheduler) | `lost` (no duration) | `running → queued` with backoff if attempts remain, else `running → failed` | yes, until exhausted | `worker_lost` |
| Cancellation requested while running | `cancelled` | `running → cancelled` | no | — |
| Cancellation while queued (API) | no attempt | `queued → cancelled` | no | — |
| Authorization lost, task still visible (§6a; D23) | `denied` | `running → failed` | **never** | `authorization_revoked` |
| Authorization lost, task invisible (§6a) | `lost` (via recovery) | recovery requeues; the scheduler then makes `queued → failed` | **never** (the scheduler fails it before any new claim) | `authorization_revoked` |
| Stale or mismatched message | no attempt | none | — | — |

Error codes are a closed set defined in code (`internal_error`, `timeout`, `worker_lost`,
`authorization_revoked`, `handler_write_forbidden`, `unit_of_work_timeout`, `invalid_input`,
`invalid_output`, plus each type's declared permanent codes); error messages are sanitized and at
most 500 characters.

### 8. Handler write boundary (D20, D21)

- M2a handlers are read-only: the registry rejects `read_write` types at startup; `unit_of_work()`
  runs `SET TRANSACTION READ ONLY` (any write → SQLSTATE 25006, attempt fails as
  `handler_write_forbidden`); `brand_profile.completeness_check` requires `brand_profile:read` only.
- Task-system writes (attempts, steps, events, usage, task state) happen outside the handler's
  transaction, through §4.
- **Rule for future handlers that modify client data** (not built in M2a; each needs separate
  approval): a lease and authorization check at the start of a transaction is **not sufficient**. The
  transaction must (a) take the task row lock with the lock-first pattern and check the lease with
  `clock_timestamp()` before its first client-data write, holding the lock until commit, and (b) pass
  a **deferred constraint trigger that re-checks the lease at commit time** (current token,
  `status='running'`, `lease_expires_at > clock_timestamp()`). Writes record `(task_id, attempt)`.

### 9. Execution records (D7)

| Table | Contents |
| --- | --- |
| `tasks` | identity, `type`, `type_version`, `title`, `status`, `payload` (≤ 64 KiB), `result` (≤ 256 KiB), `error_code`, `error_message`, `idempotency_key`, `request_fingerprint`, `created_by_user_id`, `correlation_id`, `attempt_count`, `max_attempts`, `timeout_seconds`, `scheduled_for`, `last_dispatched_at`, `dispatch_generation`, `last_event_seq`, lease fields, cancellation fields, timestamps |
| `task_events` (append-only) | per-task `sequence` (unique), `event_type`, `from_status`, `to_status`, actor kind/id, `on_behalf_of_user_id`, `execution_id`, `correlation_id`, allow-listed `data`, `occurred_at` |
| `task_executions` | `attempt_number` (unique per task), `executor_kind` (`handler`; `agent` reserved for M2c), `executor_ref`, principal, `worker_id`, `lease_token`, `correlation_id`, `status` (`running`/`succeeded`/`failed`/`timed_out`/`cancelled`/`lost`/`denied`), timestamps, `duration_ms`, sanitized error (≤ 500 chars); partial unique index on successful attempts |
| `task_execution_steps` (append-only) | `sequence`, `kind` (`handler_step`; `model_call`/`tool_call` added by migration in M2b/M2c), name, status, timestamps, size-capped input/output (≤ 32 KiB) |

One correlation ID (the originating `X-Request-ID`) links request, task, message, attempts, steps,
events, audit and logs. Tracebacks go to server logs only. For M2c an agent run becomes an attempt
with `executor_kind='agent'` plus a one-to-one detail table, so the core is not rebuilt. No
agent-specific functionality is built in M2a.

### 10. Usage ledger (D17)

`usage_entries` (append-only): `organization_id`, `client_id`, `task_id`, `execution_id`, `meter`
(code registry with a `CHECK`), `quantity` (`BIGINT ≥ 0`), `unit`, `provider`/`model` (reserved,
empty in M2a), `cost_micros`/`currency` (empty in M2a; both or neither), `source = 'measured'`,
`recorded_at`; `UNIQUE (execution_id, meter)`.

- `task.attempt` is recorded at claim, in the claim transaction.
- `task.execution_ms` is recorded only by the guarded final write; lost attempts get no duration
  (none was measured). The ledger records committed, measured usage, not all compute a stale worker
  may have used.
- No prices or costs are recorded; the UI states "No billable usage recorded."

### 11. Testing requirements (binding)

- Every guarantee in §3–§8 has a real PostgreSQL test (race tests repeated 200 times), including the
  deterministic lock-wait test in which a transaction starts before lease expiry, waits past it, and
  its guarded write is rejected, with the control check that `now()` was still before expiry.
- **Harness rule:** every `psql` invocation uses `ON_ERROR_STOP=1`, and every SQL outcome is checked
  individually. A test that continues past a failed statement is not valid evidence. (During
  planning, one run without this rule produced false results and was discarded.)
- Timing tests use barriers and condition-based waits on the database clock, never fixed sleeps for
  ordering.
- **Lease lost during a unit of work:** a unit is held at a barrier mid-read; the lease is expired
  and recovered by the scheduler; the barrier is released. Verify that the in-progress unit is
  cancelled and rolled back (no statement from that attempt runs after the renewal failure, per
  `pg_stat_activity` and the statement log), that no further unit starts, and that no result,
  step, event or usage entry from that attempt is committed after the loss.
- **Authorization freshness:** for each change in §6a (grant removed, user disabled, membership
  suspended, role downgraded) made while a handler is between units and while a unit is in
  progress: the stated detection point and effect occur, within the stated bound.
- **Current-authority equivalence:** for every combination of user status (active/disabled) ×
  membership status (active/suspended/absent) × membership role (owner/admin/member) × grant
  (present/absent), `app.client_access_allowed()` (with the context set), `dispatch.
  creator_has_client_access()` and the worker's resolver return the same answer; disabled users and
  suspended memberships are refused **at the database level** (RLS returns no rows) even when a grant
  row still exists.
- **Idempotency:** replay with the same key (200, same task, every status); conflicting body (409,
  nothing changed); same key by another user or in another client (independent); concurrent
  identical requests (one task); fingerprint stability under key reordering and equivalent JSON.
- **Outcome table (§7a):** one test per row, including attempts exhausted after mixed outcomes
  (`failed`, `timed_out`, `lost`).

## Alternatives considered

| Option | Why not |
| --- | --- |
| Separate `agent_runs` / `usage_records` tables as sketched in DATA_ARCHITECTURE | Would need rebuilding for non-agent work; a generic attempt record with `executor_kind` serves both (D7) |
| Retries in the queue library | Two sources of truth for attempt counts (D3) |
| `now()` or single-statement time guards | Wrong after lock waits (verified) |
| Holding one transaction for the whole task | Long-held locks and connections; stale-lease writes harder to fence |
| Exactly-once handler execution | Not achievable with at-least-once delivery and crash recovery; the guarantee is defined on committed outcomes instead |

## Consequences

- Five new tenant tables, each with forced RLS (ADR-006 Amendment 3).
- DATA_ARCHITECTURE.md, SYSTEM_ARCHITECTURE.md §5 and the roadmap's M2a wording are updated when
  this ADR is accepted.
- Handlers are more constrained than a typical job framework (read-only, guarded writes outside the
  handler); this is the price of the stated guarantees.
- **Risks:** database clock jumps can expire or extend leases early or late; at worst an extra
  retry, never two outcomes (production time sync: M7). Database growth from events and usage:
  partitioning and retention reviewed before the pilot.

## Follow-up decisions

- Write-capable handlers and the commit-time fencing trigger (with the first such handler).
- Approval workflow and the `awaiting_approval` transitions (M2c).
- Manual retry (deferred, D10). Multiple queues, priorities, chaining (later milestones).
