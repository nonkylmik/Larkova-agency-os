"""Integration tests: C1 timeout evidence (Stage 1d; ADR-008 C1, ADR-009 §7).

Three mechanisms are measured separately, against real PostgreSQL (``<POSTGRES_DB>_test``):

1. **Cooperative cancellation** (``app.workers.timeouts.run_with_cooperative_timeout``),
   C1-a to C1-e and outside cancellation: the deadline cancels the coroutine at its
   ``await``; asyncpg then sends a CancelRequest and PostgreSQL stops the query. Evidence:
   the server's own clock (``pg_stat_activity``: ``query_start``, ``state_change``,
   ``clock_timestamp()``) shows the query stopping within 2 s, far below the 5 s
   ``statement_timeout``, so the fallback did not end it.
2. **``statement_timeout``** (C1-f), on its own: with no cooperative timeout, and with the
   CancelRequest disabled, only the server's 5 s limit ends the query (>= 4.5 s).
   SQLSTATE 57014 is used by both a CancelRequest and a statement timeout, so the
   mechanisms are told apart by timing, by the server's message and by the C1-f(ii)
   contrast, not by the SQLSTATE.
3. **Dramatiq ``TimeLimit``** (T1-T4), with small millisecond values: the worker-thread
   interruption, the event-loop coroutine's fate, the database query's end and any
   later work are recorded as separate layers.

Everything here is test-only (S1-D4): harness actors on fresh queues, the harness marker
table in ``_test``, and the T2/T4 actor that deliberately swallows ``CancelledError``.
That is a misbehaviour production handlers must never have; it exists only to show that
interrupting a worker thread does not stop async work. Lease fencing, the actual
correctness boundary, is proven in Stage 4 (C1d), not here.

The ``TimeLimit`` watchdog thread starts only on ``after_process_boot`` (emitted by
Dramatiq's process launcher) and never stops, so this module starts one shared instance
and swaps it into every test broker. Measured values are appended to the file named by
``LARKOVA_C1_EVIDENCE_FILE`` if that variable is set.
"""

import asyncio
import inspect
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import asyncpg
import asyncpg.connect_utils
import dramatiq
import pytest
from dramatiq.broker import Broker
from dramatiq.brokers.stub import StubBroker
from dramatiq.middleware import TimeLimit
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.workers.broker import create_task_broker, task_broker_middleware
from app.workers.database import WORKER_APPLICATION_NAME
from app.workers.runtime import WorkerDatabase, get_worker_engine, install_worker_database
from app.workers.timeouts import (
    CooperativeOutcome,
    CooperativeResult,
    run_with_cooperative_timeout,
)
from tests.integration.conftest import admin_engine
from tests.integration.test_worker_runtime import worker_connections
from tests.worker_support import (
    BackendObserver,
    CoroutineTracker,
    ProcessRecorder,
    Sample,
    StatementRecorder,
    assert_event_loop_terminated,
    coroutine_tracker,
    event_loop_threads,
    record_evidence,
    running_query,
    running_worker,
    server_stop,
    stopped_after_running,
    wait_for,
)

__all__ = ["coroutine_tracker"]  # the tracker fixture, imported for this module

SLEEP_SQL = "SELECT pg_sleep(30)"
SLEEP_FRAGMENT = "pg_sleep(30)"
COOPERATIVE_TIMEOUT_SECONDS = 0.5
# C1-a/b: the server stops the query within this bound, far below statement_timeout (5 s).
CANCELLATION_BOUND_SECONDS = 2.0
# C1-f: only statement_timeout ends the query; nothing ends it earlier.
FALLBACK_LOWER_BOUND_SECONDS = 4.5
FALLBACK_UPPER_BOUND_SECONDS = 7.0
STABILITY_WINDOW_SECONDS = 2.0
# TimeLimit: the shared watchdog checks every 50 ms. Cooperative-timeout actors get a
# 60 s limit so TimeLimit stays out of their way; T actors get 300 ms.
TIME_LIMIT_INTERVAL_MS = 50
COOPERATIVE_ACTOR_TIME_LIMIT_MS = 60_000
T_ACTOR_TIME_LIMIT_MS = 300
# T2/T4: how long the orphaned coroutine keeps going after swallowing its cancellation.
ORPHAN_CONTINUES_SECONDS = 1.5
T3_LOOP_BLOCK_SECONDS = 2.0
OBSERVE_SECONDS = 10.0


# --- Fixtures -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def shared_time_limit() -> TimeLimit:
    """One TimeLimit whose watchdog is running, as Dramatiq's launcher would start it.

    Its daemon thread cannot be stopped, so it is started once per module and counted in
    every test's thread baseline. Brokers get it in place of their own (unstarted) one.
    """
    time_limit = TimeLimit(
        time_limit=COOPERATIVE_ACTOR_TIME_LIMIT_MS, interval=TIME_LIMIT_INTERVAL_MS
    )
    time_limit.after_process_boot(None)
    assert time_limit.manager.is_alive()
    return time_limit


@pytest.fixture(autouse=True)
def _nothing_left_running(
    live_settings: Settings, coroutine_tracker: CoroutineTracker, shared_time_limit: TimeLimit
) -> Iterator[None]:
    assert not event_loop_threads()
    baseline = threading.active_count()
    yield
    assert_event_loop_terminated()
    coroutine_tracker.assert_clean()
    assert wait_for(lambda: threading.active_count() <= baseline, 5.0), "threads leaked"
    assert wait_for(lambda: worker_connections(live_settings) == 0, 5.0), (
        "a larkova-worker database connection is still open"
    )


@pytest.fixture
def queue() -> str:
    return f"t-{uuid.uuid4().hex[:12]}"


def _use_shared_time_limit(broker: Broker, shared: TimeLimit) -> None:
    index = next(i for i, m in enumerate(broker.middleware) if isinstance(m, TimeLimit))
    broker.middleware[index] = shared


@pytest.fixture(params=["stub", "redis"])
def broker(
    request: pytest.FixtureRequest,
    live_settings: Settings,
    queue: str,
    shared_time_limit: TimeLimit,
) -> Iterator[Broker]:
    if request.param == "stub":
        stub = StubBroker(middleware=task_broker_middleware())
        _use_shared_time_limit(stub, shared_time_limit)
        yield stub
        stub.close()
        return
    if live_settings.task_broker_password_file is None:
        pytest.fail("integration tests need TASK_BROKER_PASSWORD_FILE (see secrets/README.md)")
    redis_broker = create_task_broker(live_settings)
    _use_shared_time_limit(redis_broker, shared_time_limit)
    try:
        yield redis_broker
    finally:
        redis_broker.flush(queue)  # test clean-up: DEL of this test's queue keys only
        redis_broker.close()
        redis_broker.client.close()


@dataclass
class Harness:
    broker: Broker
    queue: str
    settings: Settings
    markers: str
    recorder: StatementRecorder
    processes: ProcessRecorder
    shared: dict[str, Any] = field(default_factory=dict)

    def actor(
        self, name: str, fn: Callable[[], Awaitable[None]], time_limit_ms: int
    ) -> dramatiq.Actor[[], None]:
        return dramatiq.actor(  # type: ignore[no-any-return]
            broker=self.broker,
            queue_name=self.queue,
            actor_name=f"{self.queue}-{name}",
            time_limit=time_limit_ms,
        )(fn)

    def wait(self, key: str, timeout: float = OBSERVE_SECONDS) -> Any:
        assert wait_for(lambda: key in self.shared, timeout), (key, self.shared)
        return self.shared[key]

    def insert(self) -> Any:
        return text(f"INSERT INTO {self.markers} (label) VALUES (:label)")  # noqa: S608


@pytest.fixture
def harness(broker: Broker, queue: str, live_settings: Settings, harness_schema: str) -> Harness:
    recorder = StatementRecorder()
    install_worker_database(broker, WorkerDatabase(live_settings, engine_factory=recorder))
    processes = ProcessRecorder()
    broker.add_middleware(processes)
    return Harness(broker, queue, live_settings, harness_schema, recorder, processes)


# --- Shared helpers -------------------------------------------------------------------------


async def _with_admin(settings: Settings, fn: Callable[[AsyncEngine], Awaitable[Any]]) -> Any:
    engine = admin_engine(settings)
    try:
        return await fn(engine)
    finally:
        await engine.dispose()


def _observe(settings: Settings, pid: int, done: Callable[[Sample], bool]) -> list[Sample]:
    return asyncio.run(
        _with_admin(settings, lambda a: BackendObserver(a).until(pid, done, OBSERVE_SECONDS))
    )


def _sample(settings: Settings, pid: int) -> Sample:
    return asyncio.run(_with_admin(settings, lambda a: BackendObserver(a).sample(pid)))


def _labels(settings: Settings, markers: str, prefix: str) -> list[str]:
    async def query(admin: AsyncEngine) -> list[str]:
        async with admin.connect() as conn:
            rows = await conn.execute(
                text(f"SELECT label FROM {markers} WHERE label LIKE :p"),  # noqa: S608
                {"p": f"{prefix}-%"},
            )
            return sorted(row.label for row in rows)

    return asyncio.run(_with_admin(settings, query))


def _worker_in_transaction(settings: Settings) -> int:
    async def query(admin: AsyncEngine) -> int:
        async with admin.connect() as conn:
            return int(
                await conn.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE application_name = :name "
                        "AND datname = current_database() AND state LIKE 'idle in transaction%'"
                    ),
                    {"name": WORKER_APPLICATION_NAME},
                )
            )

    return asyncio.run(_with_admin(settings, query))


def _outcome(result: object) -> str:
    if isinstance(result, CooperativeResult):
        return f"{result.outcome.value} (returned_after_deadline={result.returned_after_deadline})"
    return repr(result)


def _guarded(h: Harness, body: Callable[[], Awaitable[None]]) -> Callable[[], Awaitable[None]]:
    """Wrap a harness actor body: record any exception and when it finished."""

    async def actor_body() -> None:
        try:
            await body()
        except BaseException as exc:
            h.shared.setdefault("error", exc)
            raise
        finally:
            h.shared["done"] = time.monotonic()

    actor_body.__name__ = body.__name__
    return actor_body


def _sleep_under_deadline(h: Harness, label: str) -> dramatiq.Actor[[], None]:
    """C1-a/c/d: BEGIN; INSERT 'before'; pg_sleep(30); INSERT 'after' (never reached)."""

    async def sleep_under_deadline() -> None:
        engine = get_worker_engine()

        async def work() -> None:
            async with engine.begin() as conn:
                h.shared["pid"] = await conn.scalar(text("SELECT pg_backend_pid()"))
                await conn.execute(h.insert(), {"label": f"{label}-before"})
                await conn.execute(text(SLEEP_SQL))
                await conn.execute(h.insert(), {"label": f"{label}-after"})  # never runs
                h.shared["reached_after"] = True

        h.shared["started"] = time.monotonic()
        result = await run_with_cooperative_timeout(
            work,
            max_timeout_seconds=h.settings.task_max_timeout_seconds,
            timeout_seconds=COOPERATIVE_TIMEOUT_SECONDS,
        )
        h.shared["returned"] = time.monotonic()
        h.shared["checked_out"] = engine.sync_engine.pool.checkedout()
        h.shared["result"] = result

    return h.actor(
        "sleep", _guarded(h, sleep_under_deadline), time_limit_ms=COOPERATIVE_ACTOR_TIME_LIMIT_MS
    )


def _checkout_probe(h: Harness) -> dramatiq.Actor[[], None]:
    """The next checkout after a timeout: it must succeed, in a transaction of its own."""

    async def checkout_probe() -> None:
        async with get_worker_engine().connect() as conn:
            row = (
                await conn.execute(text("SELECT pg_backend_pid() AS pid, now() AS xact_start"))
            ).one()
            h.shared["probe_pid"] = row.pid
            h.shared["probe_xact_start"] = row.xact_start  # the server's clock

    return h.actor("probe", checkout_probe, time_limit_ms=COOPERATIVE_ACTOR_TIME_LIMIT_MS)


def _connection_path(h: Harness, pid: int) -> tuple[str, list[str], Sample]:
    """Which of the two D1d-4 paths happened, from pool events and the server's view.

    Call it while the worker is still running: stopping it disposes of the engine, which
    closes every pooled connection and would hide the difference.
    """
    events = h.recorder.pool_events(pid)
    if "invalidate" in events or "close" in events:
        assert wait_for(lambda: not _sample(h.settings, pid).present, 5.0), (
            "an invalidated connection's backend must be gone"
        )
        return "invalidated and discarded", events, _sample(h.settings, pid)
    assert "checkin" in events, events
    after = _sample(h.settings, pid)
    assert after.present and after.state == "idle" and after.xact_start is None, after
    return "rolled back and returned to the pool", events, after


def _statements_after(sent: list[str], fragment: str) -> list[str]:
    index = max(i for i, s in enumerate(sent) if fragment in s)
    return sent[index + 1 :]


# --- C1-a: cooperative cancellation stops the query on the server ----------------------------


def test_c1_a_cooperative_cancellation_stops_the_query_on_the_server(harness: Harness) -> None:
    h = harness
    label = uuid.uuid4().hex
    scenario = _sleep_under_deadline(h, label)
    with running_worker(h.broker):
        scenario.send()
        pid = h.wait("pid")
        samples = _observe(h.settings, pid, stopped_after_running(SLEEP_FRAGMENT))
        h.wait("done")

    assert "error" not in h.shared, h.shared.get("error")
    result = h.shared["result"]
    assert result.outcome is CooperativeOutcome.TIMED_OUT
    assert not result.returned_after_deadline
    assert "reached_after" not in h.shared

    stop = server_stop(samples, SLEEP_FRAGMENT)
    # Server clock: the query ran for well under statement_timeout (5 s), so the
    # CancelRequest, not the fallback, ended it.
    assert stop.best_seconds < CANCELLATION_BOUND_SECONDS, stop.summary()
    assert stop.upper_bound_seconds < CANCELLATION_BOUND_SECONDS, stop.summary()
    assert _labels(h.settings, h.markers, label) == []  # 'before' rolled back

    record_evidence(
        "C1-a",
        broker=type(h.broker).__name__,
        outcome=_outcome(result),
        helper_returned_after_s=round(h.shared["returned"] - h.shared["started"], 3),
        **stop.summary(),
    )


# --- C1-b: a lock wait is cancelled on the server -------------------------------------------


def test_c1_b_a_lock_wait_is_cancelled_on_the_server(harness: Harness) -> None:
    """The administrator holds an uncommitted row; the worker's INSERT of the same key
    waits on its lock. After the cancellation the wait ends, and once the administrator
    rolls back, no worker row appears (the INSERT is not still waiting)."""
    h = harness
    label = uuid.uuid4().hex
    key = str(uuid.uuid4())
    insert_key = text(f"INSERT INTO {h.markers} (id, label) VALUES (:id, :label)")  # noqa: S608

    async def insert_locked_key() -> None:
        engine = get_worker_engine()

        async def work() -> None:
            async with engine.begin() as conn:
                h.shared["pid"] = await conn.scalar(text("SELECT pg_backend_pid()"))
                await conn.execute(insert_key, {"id": key, "label": f"{label}-worker"})

        h.shared["result"] = await run_with_cooperative_timeout(
            work,
            max_timeout_seconds=h.settings.task_max_timeout_seconds,
            timeout_seconds=COOPERATIVE_TIMEOUT_SECONDS,
        )

    scenario = h.actor(
        "lock", _guarded(h, insert_locked_key), time_limit_ms=COOPERATIVE_ACTOR_TIME_LIMIT_MS
    )
    waiting_on_lock = lambda s: running_query("INSERT")(s) and s.wait_event_type == "Lock"  # noqa: E731

    async def hold_lock_and_observe(admin: AsyncEngine) -> list[Sample]:
        async with admin.connect() as holder:
            await holder.begin()
            await holder.execute(insert_key, {"id": key, "label": f"{label}-holder"})
            scenario.send()
            assert await asyncio.to_thread(wait_for, lambda: "pid" in h.shared)
            seen = False

            def done(sample: Sample) -> bool:
                nonlocal seen
                seen = seen or waiting_on_lock(sample)
                return seen and not waiting_on_lock(sample)

            samples = await BackendObserver(admin).until(h.shared["pid"], done, OBSERVE_SECONDS)
            assert await asyncio.to_thread(wait_for, lambda: "done" in h.shared)
            await holder.rollback()
        return samples

    with running_worker(h.broker):
        samples = asyncio.run(_with_admin(h.settings, hold_lock_and_observe))
        time.sleep(0.5)  # an INSERT still waiting would now succeed

    assert "error" not in h.shared, h.shared.get("error")
    assert h.shared["result"].outcome is CooperativeOutcome.TIMED_OUT
    waited = [s for s in samples if waiting_on_lock(s)]
    assert waited, "the worker was never seen waiting on the lock"
    stop = server_stop(samples, "INSERT")
    assert stop.best_seconds < CANCELLATION_BOUND_SECONDS, stop.summary()
    assert _labels(h.settings, h.markers, label) == []  # neither the holder's nor the worker's

    record_evidence(
        "C1-b",
        broker=type(h.broker).__name__,
        wait_event=waited[-1].wait_event_type,
        outcome=_outcome(h.shared["result"]),
        **stop.summary(),
    )


# --- C1-c: no further statements after the cancellation --------------------------------------


def test_c1_c_no_further_statements_after_cancellation(harness: Harness) -> None:
    h = harness
    label = uuid.uuid4().hex
    scenario = _sleep_under_deadline(h, label)
    with running_worker(h.broker):
        scenario.send()
        pid = h.wait("pid")
        _observe(h.settings, pid, stopped_after_running(SLEEP_FRAGMENT))
        h.wait("done")
        recorded_before_window = len(h.recorder.for_pid(pid))
        # Server side: over a fixed window, the backend's last statement and state stay put.
        window = asyncio.run(
            _with_admin(
                h.settings,
                lambda a: BackendObserver(a).until(
                    pid, lambda s: False, STABILITY_WINDOW_SECONDS, interval=0.05
                ),
            )
        )
        recorded_after_window = len(h.recorder.for_pid(pid))

    assert "error" not in h.shared, h.shared.get("error")
    assert h.shared["result"].outcome is CooperativeOutcome.TIMED_OUT

    # Client side: everything this backend was sent, in order.
    sent = h.recorder.sent(pid)
    after = _statements_after(sent, SLEEP_FRAGMENT)
    assert all(s.strip().rstrip(";").upper() == "ROLLBACK" for s in after), sent
    assert not any("INSERT" in s for s in after), sent  # the 'after' INSERT never ran
    assert recorded_after_window == recorded_before_window, "statements during the window"

    states = {(s.present, s.state, s.query, s.state_change, s.xact_start) for s in window}
    assert len(states) == 1, states  # nothing ran on that backend during the window
    assert "reached_after" not in h.shared
    assert _labels(h.settings, h.markers, label) == []

    record_evidence(
        "C1-c",
        broker=type(h.broker).__name__,
        statements_sent=sent,
        statements_after_cancelled_query=after,
        pool_events=h.recorder.pool_events(pid),
        window_seconds=STABILITY_WINDOW_SECONDS,
        window_samples=len(window),
        backend_during_window={
            "present": window[0].present,
            "state": window[0].state,
            "query": window[0].query,
        },
    )


# --- C1-d: connection outcome after cancellation (D1d-4) -------------------------------------


def test_c1_d_connection_outcome_after_cancellation(harness: Harness) -> None:
    h = harness
    label = uuid.uuid4().hex
    scenario = _sleep_under_deadline(h, label)
    probe = _checkout_probe(h)
    with running_worker(h.broker):
        scenario.send()
        pid = h.wait("pid")
        _observe(h.settings, pid, stopped_after_running(SLEEP_FRAGMENT))
        h.wait("done")
        assert wait_for(lambda: not running_query(SLEEP_FRAGMENT)(_sample(h.settings, pid)))
        path, events, after = _connection_path(h, pid)
        in_transaction = _worker_in_transaction(h.settings)
        probe.send()
        h.wait("probe_pid")

    assert "error" not in h.shared, h.shared.get("error")
    assert h.shared["result"].outcome is CooperativeOutcome.TIMED_OUT
    # Always required, whichever path: nothing checked out, no open transaction,
    # the backend idle and clean or gone, and the next checkout works.
    assert h.shared["checked_out"] == 0
    assert in_transaction == 0
    assert (not after.present) or (after.state == "idle" and after.xact_start is None), after
    # The probe's transaction began after the post-cancellation sample (server clock):
    # it is a new transaction, not a leftover one.
    assert h.shared["probe_xact_start"] > after.now

    record_evidence(
        "C1-d",
        broker=type(h.broker).__name__,
        connection_path=path,
        pool_events_before_shutdown=events,
        backend_after={"present": after.present, "state": after.state, "query": after.query},
        pool_checked_out_after=h.shared["checked_out"],
        next_checkout_pid_reused=h.shared["probe_pid"] == pid,
    )


# --- C1-e: cancelled between statements, with a transaction open ------------------------------


def test_c1_e_cancellation_between_statements_rolls_back(harness: Harness) -> None:
    h = harness
    label = uuid.uuid4().hex

    async def idle_in_transaction() -> None:
        engine = get_worker_engine()

        async def work() -> None:
            async with engine.begin() as conn:
                h.shared["pid"] = await conn.scalar(text("SELECT pg_backend_pid()"))
                await conn.execute(h.insert(), {"label": f"{label}-before"})
                h.shared["in_transaction"] = True
                await asyncio.sleep(30)  # not a database wait
                await conn.execute(h.insert(), {"label": f"{label}-after"})  # never runs

        h.shared["result"] = await run_with_cooperative_timeout(
            work,
            max_timeout_seconds=h.settings.task_max_timeout_seconds,
            timeout_seconds=COOPERATIVE_TIMEOUT_SECONDS,
        )
        h.shared["checked_out"] = engine.sync_engine.pool.checkedout()

    scenario = h.actor(
        "idle", _guarded(h, idle_in_transaction), time_limit_ms=COOPERATIVE_ACTOR_TIME_LIMIT_MS
    )
    with running_worker(h.broker):
        scenario.send()
        pid = h.wait("pid")
        h.wait("in_transaction")
        during = _sample(h.settings, pid)
        h.wait("done")
        path, events, after = _connection_path(h, pid)
        in_transaction = _worker_in_transaction(h.settings)

    assert "error" not in h.shared, h.shared.get("error")
    assert h.shared["result"].outcome is CooperativeOutcome.TIMED_OUT
    assert during.state == "idle in transaction" and during.xact_start is not None, during
    assert h.shared["checked_out"] == 0 and in_transaction == 0
    assert (not after.present) or (after.state == "idle" and after.xact_start is None), after
    sent = h.recorder.sent(pid)
    tail = sent[sent.index(next(s for s in reversed(sent) if "INSERT" in s)) + 1 :]
    assert all(s.strip().rstrip(";").upper() == "ROLLBACK" for s in tail), sent
    assert _labels(h.settings, h.markers, label) == []

    record_evidence(
        "C1-e",
        broker=type(h.broker).__name__,
        backend_during={"state": during.state},
        backend_after={"present": after.present, "state": after.state},
        statements_after_last_insert=tail,
        connection_path=path,
        pool_events_before_shutdown=events,
    )


# --- Outside cancellation through the helper -------------------------------------------------


def test_outside_cancellation_propagates_and_stops_the_query(harness: Harness) -> None:
    h = harness

    async def cancelled_from_outside() -> None:
        engine = get_worker_engine()

        async def work() -> None:
            async with engine.begin() as conn:
                h.shared["pid"] = await conn.scalar(text("SELECT pg_backend_pid()"))
                await conn.execute(text(SLEEP_SQL))

        task = asyncio.create_task(
            run_with_cooperative_timeout(
                work, max_timeout_seconds=h.settings.task_max_timeout_seconds, timeout_seconds=10
            )
        )
        while "pid" not in h.shared:  # noqa: ASYNC110 - set by the work coroutine
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)  # the query is running
        task.cancel()
        try:
            h.shared["result"] = await task
        except asyncio.CancelledError:
            h.shared["result"] = "CancelledError"  # this test-only actor is not cancelled

    scenario = h.actor(
        "outside",
        _guarded(h, cancelled_from_outside),
        time_limit_ms=COOPERATIVE_ACTOR_TIME_LIMIT_MS,
    )
    with running_worker(h.broker):
        scenario.send()
        pid = h.wait("pid")
        samples = _observe(h.settings, pid, stopped_after_running(SLEEP_FRAGMENT))
        h.wait("done")

    assert "error" not in h.shared, h.shared.get("error")
    assert h.shared["result"] == "CancelledError"  # never converted into TIMED_OUT
    stop = server_stop(samples, SLEEP_FRAGMENT)
    assert stop.best_seconds < CANCELLATION_BOUND_SECONDS, stop.summary()
    record_evidence("outside-cancellation", broker=type(h.broker).__name__, **stop.summary())


# --- C1-f: statement_timeout, the independent fallback ---------------------------------------


async def _observe_engine_backend(
    settings: Settings, shared: dict[str, Any], admin: AsyncEngine
) -> list[Sample]:
    while "pid" not in shared:  # noqa: ASYNC110 - set by the work coroutine
        await asyncio.sleep(0.005)
    return await BackendObserver(admin).until(
        shared["pid"], stopped_after_running(SLEEP_FRAGMENT), OBSERVE_SECONDS
    )


def test_c1_f_i_statement_timeout_ends_a_query_on_its_own(live_settings: Settings) -> None:
    """No cooperative timeout at all: only the server's 5 s statement_timeout ends it."""
    shared: dict[str, Any] = {}

    async def run(admin: AsyncEngine) -> tuple[list[Sample], DBAPIError, float]:
        engine = StatementRecorder()(live_settings)
        try:
            observer = asyncio.create_task(_observe_engine_backend(live_settings, shared, admin))
            async with engine.connect() as conn:
                shared["pid"] = await conn.scalar(text("SELECT pg_backend_pid()"))
                started = time.monotonic()
                with pytest.raises(DBAPIError) as caught:
                    await conn.execute(text(SLEEP_SQL))
                elapsed = time.monotonic() - started
                await conn.rollback()
            return await observer, caught.value, elapsed
        finally:
            await engine.dispose()

    samples, error, elapsed = asyncio.run(_with_admin(live_settings, run))
    stop = server_stop(samples, SLEEP_FRAGMENT)

    assert getattr(error.orig, "sqlstate", None) == "57014"
    assert "statement timeout" in str(error.orig)  # the server's reason, not a CancelRequest
    assert live_settings.worker_statement_timeout_ms == 5000
    assert FALLBACK_LOWER_BOUND_SECONDS <= stop.best_seconds < FALLBACK_UPPER_BOUND_SECONDS, (
        stop.summary()
    )
    record_evidence(
        "C1-f(i)",
        sqlstate=error.orig.sqlstate,  # type: ignore[union-attr]
        message=str(error.orig).splitlines()[-1],
        client_elapsed_s=round(elapsed, 3),
        **stop.summary(),
    )


def test_c1_f_ii_without_a_cancel_request_statement_timeout_still_ends_it(
    live_settings: Settings,
) -> None:
    """The cooperative deadline fires, but asyncpg's CancelRequest is disabled, so the
    server is never told: the query runs on until statement_timeout ends it.

    This is also the contrast that attributes C1-a's early stop to the CancelRequest: here
    the client invalidates and closes its connection long before 4.5 s, yet the server
    keeps running the query, so closing the connection does not stop it.

    VERSION-SPECIFIC: replaces asyncpg 0.32.0's private ``asyncpg.connect_utils._cancel``
    (called by ``Connection._cancel``) for the duration of this test only, through
    ``monkeypatch.context()``. It must be revalidated whenever asyncpg changes.
    """
    assert asyncpg.__version__ == "0.32.0", (
        "C1-f(ii) patches asyncpg's private connect_utils._cancel: revalidate it for "
        f"asyncpg {asyncpg.__version__}"
    )
    original = asyncpg.connect_utils._cancel
    assert inspect.iscoroutinefunction(original)
    assert "backend_pid" in inspect.signature(original).parameters
    cancel_requests_suppressed: list[float] = []
    shared: dict[str, Any] = {}

    async def no_cancel_request(**kwargs: Any) -> None:
        cancel_requests_suppressed.append(time.monotonic())  # nothing is sent to the server

    recorder = StatementRecorder()

    async def run(admin: AsyncEngine) -> list[Sample]:
        engine = recorder(live_settings)
        try:
            observer = asyncio.create_task(_observe_engine_backend(live_settings, shared, admin))

            async def work() -> None:
                async with engine.begin() as conn:
                    shared["pid"] = await conn.scalar(text("SELECT pg_backend_pid()"))
                    await conn.execute(text(SLEEP_SQL))

            shared["started"] = time.monotonic()
            try:
                shared["result"] = await run_with_cooperative_timeout(
                    work,
                    max_timeout_seconds=live_settings.task_max_timeout_seconds,
                    timeout_seconds=COOPERATIVE_TIMEOUT_SECONDS,
                )
            except Exception as exc:  # recorded as evidence, asserted below
                shared["result"] = exc
            shared["returned"] = time.monotonic()
            return await observer
        finally:
            await engine.dispose()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(asyncpg.connect_utils, "_cancel", no_cancel_request)
        samples = asyncio.run(_with_admin(live_settings, run))
    assert asyncpg.connect_utils._cancel is original  # restored

    assert cancel_requests_suppressed, "the cooperative deadline never tried to cancel"
    stop = server_stop(samples, SLEEP_FRAGMENT)
    assert FALLBACK_LOWER_BOUND_SECONDS <= stop.best_seconds < FALLBACK_UPPER_BOUND_SECONDS, (
        stop.summary()
    )
    # When the client gave up on the connection, relative to the start (client clock).
    pool = {
        s.text: round(s.at - shared["started"], 3)
        for s in recorder.for_pid(shared["pid"])
        if s.source == "pool" and s.text in ("invalidate", "close")
    }
    assert pool.get("close", FALLBACK_LOWER_BOUND_SECONDS) < FALLBACK_LOWER_BOUND_SECONDS, pool
    record_evidence(
        "C1-f(ii)",
        helper_outcome=_outcome(shared["result"]),
        helper_returned_after_s=round(shared["returned"] - shared["started"], 3),
        cancel_request_suppressed_after_s=round(
            cancel_requests_suppressed[0] - shared["started"], 3
        ),
        client_connection_events_s=pool,
        **stop.summary(),
    )


# --- T1-T4: Dramatiq TimeLimit, measured separately -----------------------------------------


def _layers(h: Harness, actor: str, extra: dict[str, Any]) -> dict[str, Any]:
    processed = h.processes.outcome(actor)
    assert processed is not None
    start = processed.started

    def rel(key: str) -> float | None:
        return round(h.shared[key] - start, 3) if key in h.shared else None

    return {
        "broker": type(h.broker).__name__,
        "worker_thread": {
            "exception": processed.exception,
            "message": processed.message,
            "released_after_s": round(processed.finished - start, 3),
        },
        **{key: rel(key) for key in extra.get("times", ())},
        **{k: v for k, v in extra.items() if k != "times"},
    }


def test_t1_time_limit_with_a_cooperative_coroutine(harness: Harness) -> None:
    h = harness

    async def sleeps() -> None:
        engine = get_worker_engine()
        try:
            async with engine.begin() as conn:
                h.shared["pid"] = await conn.scalar(text("SELECT pg_backend_pid()"))
                await conn.execute(text(SLEEP_SQL))
        except asyncio.CancelledError:
            h.shared["coroutine_cancelled"] = time.monotonic()
            raise
        finally:
            h.shared["coroutine_finished"] = time.monotonic()

    actor = h.actor("t1", sleeps, time_limit_ms=T_ACTOR_TIME_LIMIT_MS)
    with running_worker(h.broker):
        actor.send()
        pid = h.wait("pid")
        samples = _observe(h.settings, pid, stopped_after_running(SLEEP_FRAGMENT))
        assert wait_for(lambda: h.processes.outcome(actor.actor_name) is not None)

    processed = h.processes.outcome(actor.actor_name)
    assert processed is not None
    assert processed.exception == "TimeLimitExceeded"  # the worker thread was interrupted
    assert "coroutine_cancelled" in h.shared  # the loop task was cancelled
    stop = server_stop(samples, SLEEP_FRAGMENT)
    assert stop.best_seconds < CANCELLATION_BOUND_SECONDS, stop.summary()
    record_evidence(
        "T1",
        **_layers(
            h,
            actor.actor_name,
            {"times": ("coroutine_cancelled", "coroutine_finished"), **stop.summary()},
        ),
    )


def _swallows_cancellation(h: Harness, label: str) -> dramatiq.Actor[[], None]:
    """TEST-ONLY misbehaviour (T2/T4): catches CancelledError and then writes and commits.

    Production handlers must never suppress cancellation. This exists only to show that
    interrupting the worker thread does not stop async work."""

    async def swallows_cancellation() -> None:
        engine = get_worker_engine()
        try:
            async with engine.begin() as conn:
                h.shared["pid"] = await conn.scalar(text("SELECT pg_backend_pid()"))
                await conn.execute(text(SLEEP_SQL))
        except asyncio.CancelledError:
            h.shared["coroutine_cancelled"] = time.monotonic()  # swallowed (test only)
        await asyncio.sleep(ORPHAN_CONTINUES_SECONDS)
        async with engine.begin() as conn:
            await conn.execute(h.insert(), {"label": f"{label}-after-time-limit"})
        h.shared["later_work_committed"] = time.monotonic()

    return h.actor("t2", swallows_cancellation, time_limit_ms=T_ACTOR_TIME_LIMIT_MS)


def test_t2_time_limit_does_not_stop_async_work_that_ignores_cancellation(
    harness: Harness,
) -> None:
    h = harness
    label = uuid.uuid4().hex
    actor = _swallows_cancellation(h, label)
    with running_worker(h.broker):
        actor.send()
        pid = h.wait("pid")
        samples = _observe(h.settings, pid, stopped_after_running(SLEEP_FRAGMENT))
        h.wait("later_work_committed")  # let the orphan finish before the worker stops

    processed = h.processes.outcome(actor.actor_name)
    assert processed is not None
    # Layer 1: the worker thread gave up waiting and moved on ...
    assert processed.exception == "RuntimeError", processed
    assert "Timed out while waiting for coroutine" in (processed.message or "")
    # Layer 2: ... the loop task was cancelled, but swallowed it ...
    assert "coroutine_cancelled" in h.shared
    # Layer 3: the database query itself was stopped by the cancellation ...
    stop = server_stop(samples, SLEEP_FRAGMENT)
    assert stop.best_seconds < CANCELLATION_BOUND_SECONDS, stop.summary()
    # Layer 4: ... and the coroutine then wrote and COMMITTED after the time limit.
    assert processed.finished < h.shared["later_work_committed"]
    assert _labels(h.settings, h.markers, label) == [f"{label}-after-time-limit"]
    record_evidence(
        "T2",
        **_layers(
            h,
            actor.actor_name,
            {"times": ("coroutine_cancelled", "later_work_committed"), **stop.summary()},
        ),
    )


def test_t3_time_limit_with_a_coroutine_blocking_the_loop(harness: Harness) -> None:
    h = harness

    async def blocks_the_loop() -> None:
        h.shared["started"] = time.monotonic()
        time.sleep(T3_LOOP_BLOCK_SECONDS)  # noqa: ASYNC251 - deliberately blocks the loop
        h.shared["loop_unblocked"] = time.monotonic()
        try:
            await asyncio.sleep(0)
            h.shared["continued_past_first_await"] = time.monotonic()
        except asyncio.CancelledError:
            h.shared["cancelled_at_first_await"] = time.monotonic()
            raise
        finally:
            h.shared["coroutine_finished"] = time.monotonic()

    actor = h.actor("t3", blocks_the_loop, time_limit_ms=T_ACTOR_TIME_LIMIT_MS)
    with running_worker(h.broker):
        actor.send()
        h.wait("coroutine_finished")
        assert wait_for(lambda: h.processes.outcome(actor.actor_name) is not None)

    processed = h.processes.outcome(actor.actor_name)
    assert processed is not None
    # The worker thread is released while the loop is still blocked: neither TimeLimit nor
    # the cancellation it requests can act on a coroutine that does not yield.
    assert processed.exception == "RuntimeError", processed
    assert processed.finished < h.shared["loop_unblocked"]
    record_evidence(
        "T3",
        **_layers(
            h,
            actor.actor_name,
            {
                "times": (
                    "loop_unblocked",
                    "cancelled_at_first_await",
                    "continued_past_first_await",
                    "coroutine_finished",
                ),
            },
        ),
    )


def test_t4_the_worker_thread_moves_on_while_the_orphan_still_runs(harness: Harness) -> None:
    h = harness
    label = uuid.uuid4().hex
    orphan = _swallows_cancellation(h, label)

    async def next_message() -> None:
        h.shared["next_message_ran"] = time.monotonic()

    probe = h.actor("t4-next", next_message, time_limit_ms=COOPERATIVE_ACTOR_TIME_LIMIT_MS)
    with running_worker(h.broker, threads=1):
        orphan.send()
        h.wait("pid")
        assert wait_for(lambda: h.processes.outcome(orphan.actor_name) is not None)
        probe.send()
        h.wait("next_message_ran")
        next_ran_while_orphan_running = "later_work_committed" not in h.shared
        h.wait("later_work_committed")
        assert wait_for(lambda: h.processes.outcome(probe.actor_name) is not None)

    first = h.processes.outcome(orphan.actor_name)
    second = h.processes.outcome(probe.actor_name)
    assert first is not None and second is not None
    assert first.exception == "RuntimeError" and second.exception is None
    assert first.thread == second.thread  # the single worker thread, reused
    assert next_ran_while_orphan_running
    assert h.shared["next_message_ran"] < h.shared["later_work_committed"]
    record_evidence(
        "T4",
        broker=type(h.broker).__name__,
        worker_thread=first.thread,
        next_message_ran_while_orphan_running=next_ran_while_orphan_running,
        orphan_committed_after_next_message_s=round(
            h.shared["later_work_committed"] - h.shared["next_message_ran"], 3
        ),
    )
