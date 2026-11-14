"""Test-only helpers for the worker runtime (S1-D4). Never imported by application code.

- ``EngineSpy``: an engine factory that wraps ``create_worker_engine`` and records where
  and when engines are created and disposed of, into a shared ``EventLog``.
- ``running_worker``: starts an in-process Dramatiq ``Worker`` and **always** calls
  ``stop()``, also when ``start()`` raised (the approved rule for a failed boot).
- ``assert_event_loop_terminated``: the AsyncIO loop thread is gone, not merely stopped.
- ``coroutine_tracker``: records every coroutine ``WorkerDatabase`` submits to the loop
  (boot and disposal). After the worker has stopped, none may still be unstarted
  (dropped: "coroutine ... was never awaited") or suspended (cut off: "Task was destroyed
  but it is pending!"). This checks the condition itself; the warning and the log line
  are emitted only at garbage collection, which pytest's per-phase warning capture and
  ``pytest.raises`` tracebacks can delay past any in-test check.

Stage 1d (C1 timeout evidence):

- ``StatementRecorder``: an engine factory that records, per backend process ID, what the
  worker's connections send (client side). Application statements come from SQLAlchemy's
  ``before_cursor_execute``; BEGIN/COMMIT/ROLLBACK and other unprepared statements come
  from asyncpg's per-connection query logger, which does not see prepared statements
  (SQLAlchemy's path). Pool events show whether a connection was reset and returned, or
  invalidated and closed.
- ``BackendObserver``: samples ``pg_stat_activity`` for one backend, with the server's own
  clock, through the administrator connection (read only; server side).
- ``ProcessRecorder``: records each message's worker-thread outcome (the exception, if any).
- ``record_evidence``: appends measured values to the JSON-lines file named by
  ``LARKOVA_C1_EVIDENCE_FILE``, if set, for the stage report.
"""

import asyncio
import datetime
import inspect
import json
import os
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
from dramatiq import Worker
from dramatiq.asyncio import EventLoopThread, get_event_loop_thread
from dramatiq.broker import Broker
from dramatiq.middleware import Middleware
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.core.config import Settings
from app.workers.database import create_worker_engine

WAIT_SECONDS = 10.0


def wait_for(condition: Callable[[], bool], timeout: float = WAIT_SECONDS) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


@dataclass
class Event:
    name: str
    thread: str
    details: dict[str, Any] = field(default_factory=dict)


class EventLog:
    """Thread-safe, ordered record of lifecycle events from every thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.events: list[Event] = []

    def add(self, name: str, **details: Any) -> None:
        with self._lock:
            self.events.append(Event(name, threading.current_thread().name, details))

    def names(self) -> list[str]:
        with self._lock:
            return [event.name for event in self.events]

    def first(self, name: str) -> Event:
        with self._lock:
            return next(event for event in self.events if event.name == name)

    def index(self, name: str) -> int:
        return self.names().index(name)

    def last_index(self, name: str) -> int:
        names = self.names()
        return len(names) - 1 - names[::-1].index(name)


class _SpyEngine(AsyncEngine):
    _larkova_spy: "EngineSpy"

    async def dispose(self, close: bool = True) -> None:
        spy = self._larkova_spy
        loop = asyncio.get_running_loop()
        with spy.lock:
            spy.dispose_calls += 1
        spy.events.add("engine.dispose", loop=loop, loop_running=loop.is_running())
        if spy.before_dispose is not None:
            await spy.before_dispose()
        await super().dispose(close)
        if spy.after_dispose is not None:
            await spy.after_dispose()
        spy.events.add("engine.disposed")


class EngineSpy:
    """Engine factory recording creation and disposal (count, loop, thread)."""

    def __init__(
        self,
        events: EventLog | None = None,
        *,
        factory: Callable[[Settings], AsyncEngine] = create_worker_engine,
        before_dispose: Callable[[], Awaitable[None]] | None = None,
        after_dispose: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.events = events or EventLog()
        self._factory = factory
        self.before_dispose = before_dispose
        self.after_dispose = after_dispose
        self.lock = threading.Lock()
        self.created: list[AsyncEngine] = []
        self.dispose_calls = 0

    def __call__(self, settings: Settings) -> AsyncEngine:
        loop = asyncio.get_running_loop()
        engine = _SpyEngine(self._factory(settings).sync_engine)
        engine._larkova_spy = self
        with self.lock:
            self.created.append(engine)
        self.events.add("engine.create", loop=loop, loop_running=loop.is_running())
        return engine


class LifecycleRecorder(Middleware):
    """Records worker and worker-thread lifecycle hooks and the AsyncIO loop's state."""

    def __init__(self, events: EventLog, label: str) -> None:
        self.events = events
        self.label = label

    def _loop_state(self) -> dict[str, Any]:
        thread = get_event_loop_thread()
        return {
            "loop_thread": thread,
            "loop_running": bool(thread and thread.is_alive() and thread.loop.is_running()),
        }

    def before_worker_boot(self, broker: Broker, worker: Worker) -> None:
        self.events.add(f"{self.label}.before_worker_boot", **self._loop_state())

    def after_worker_thread_boot(self, broker: Broker, thread: object) -> None:
        self.events.add("worker_thread.boot")

    def before_worker_thread_shutdown(self, broker: Broker, thread: object) -> None:
        self.events.add("worker_thread.shutdown")

    def after_worker_shutdown(self, broker: Broker, worker: Worker) -> None:
        state = self._loop_state()
        alive = [t for t in threading.enumerate() if isinstance(t, EventLoopThread)]
        self.events.add(f"{self.label}.after_worker_shutdown", loop_threads=len(alive), **state)


@contextmanager
def running_worker(broker: Broker, threads: int = 1) -> Iterator[Worker]:
    """Start an in-process worker; stop it in every case, including a failed start."""
    worker = Worker(broker, worker_threads=threads, worker_timeout=50)
    try:
        worker.start()
        yield worker
    finally:
        worker.stop()


def event_loop_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if isinstance(t, EventLoopThread)]


class CoroutineTracker:
    """Records the coroutines WorkerDatabase submits to the loop and checks their fate."""

    SUBMITTED = ("_boot_on_loop", "_dispose_bounded", "_dispose_on_loop")

    def __init__(self) -> None:
        self.coroutines: list[Coroutine[Any, Any, Any]] = []
        # Set by a test whose scenario is a deliberately unconfirmed disposal (B6).
        self.allow_cut_off = False

    def install(self, monkeypatch: pytest.MonkeyPatch, cls: type) -> None:
        for name in self.SUBMITTED:
            monkeypatch.setattr(cls, name, self._recording(getattr(cls, name)))

    def _recording(self, original: Callable[..., Any]) -> Callable[..., Any]:
        tracker = self

        def recording(self: Any, *args: Any, **kwargs: Any) -> Any:
            coroutine = original(self, *args, **kwargs)
            tracker.coroutines.append(coroutine)
            return coroutine

        return recording

    def _in_state(self, state: str) -> list[str]:
        return [c.cr_code.co_name for c in self.coroutines if inspect.getcoroutinestate(c) == state]

    def never_started(self) -> list[str]:
        return self._in_state(inspect.CORO_CREATED)

    def cut_off(self) -> list[str]:
        return self._in_state(inspect.CORO_SUSPENDED)

    def assert_clean(self) -> None:
        dropped = self.never_started()
        for coroutine in self.coroutines:  # avoid a second report at garbage collection
            if inspect.getcoroutinestate(coroutine) == inspect.CORO_CREATED:
                coroutine.close()
        assert not dropped, f"coroutines dropped without ever running: {dropped}"
        if not self.allow_cut_off:
            assert not self.cut_off(), f"coroutines cut off mid-run: {self.cut_off()}"


@pytest.fixture
def coroutine_tracker(monkeypatch: pytest.MonkeyPatch) -> CoroutineTracker:
    from app.workers.runtime import WorkerDatabase

    tracker = CoroutineTracker()
    tracker.install(monkeypatch, WorkerDatabase)
    return tracker


def assert_event_loop_terminated() -> None:
    assert get_event_loop_thread() is None, "AsyncIO's global loop thread is still set"
    assert wait_for(lambda: not event_loop_threads(), 5.0), "an event-loop thread is alive"


# --- Stage 1d: C1 timeout evidence -------------------------------------------------------


def record_evidence(scenario: str, **values: Any) -> None:
    """Append measured values for the stage report; a no-op unless the file is named."""
    path = os.environ.get("LARKOVA_C1_EVIDENCE_FILE")
    if not path:
        return
    line = json.dumps({"scenario": scenario, **values}, default=str, sort_keys=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


@dataclass
class Statement:
    at: float  # time.monotonic() in this process
    pid: int | None
    source: str  # "sqlalchemy", "asyncpg", "error" or "pool"
    text: str
    exception: str | None = None


def _server_pid(dbapi_connection: Any) -> int | None:
    driver = getattr(dbapi_connection, "_connection", None)  # SQLAlchemy's asyncpg adapter
    return driver.get_server_pid() if driver is not None else None


class StatementRecorder:
    """Engine factory recording, per backend, every statement the worker sends."""

    POOL_EVENTS = ("checkout", "checkin", "reset", "invalidate", "soft_invalidate", "close")

    def __init__(self, factory: Callable[[Settings], AsyncEngine] = create_worker_engine) -> None:
        self._factory = factory
        self._lock = threading.Lock()
        self.statements: list[Statement] = []
        self._pids: dict[int, int | None] = {}  # id(connection record) -> backend pid

    def _add(self, pid: int | None, source: str, text_: str, exc: str | None = None) -> None:
        with self._lock:
            self.statements.append(Statement(time.monotonic(), pid, source, text_, exc))

    def __call__(self, settings: Settings) -> AsyncEngine:
        engine = self._factory(settings)
        self.attach(engine)
        return engine

    def attach(self, engine: AsyncEngine) -> None:
        sync_engine = engine.sync_engine

        @event.listens_for(sync_engine, "connect")
        def on_connect(dbapi_connection: Any, record: Any) -> None:
            pid = _server_pid(dbapi_connection)
            self._pids[id(record)] = pid

            def log(query: Any) -> None:
                exc = type(query.exception).__name__ if query.exception else None
                self._add(pid, "asyncpg", query.query, exc)

            dbapi_connection._connection.add_query_logger(log)

        @event.listens_for(sync_engine, "before_cursor_execute")
        def before(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
            self._add(_server_pid(conn.connection.dbapi_connection), "sqlalchemy", statement)

        @event.listens_for(sync_engine, "handle_error")
        def on_error(context: Any) -> None:
            pid = None
            if context.connection is not None and not context.connection.invalidated:
                pid = _server_pid(context.connection.connection.dbapi_connection)
            exc = type(context.original_exception).__name__
            self._add(pid, "error", context.statement or "", exc)

        for name in self.POOL_EVENTS:
            event.listen(sync_engine, name, self._pool_listener(name))

    def _pool_event(self, name: str, dbapi_connection: Any, record: Any) -> None:
        pid = self._pids.get(id(record)) if record is not None else None
        if pid is None and dbapi_connection is not None:
            pid = _server_pid(dbapi_connection)
        self._add(pid, "pool", name)

    def _pool_listener(self, name: str) -> Callable[..., None]:
        # SQLAlchemy 2.x signatures; `reset` must name its third argument.
        if name == "reset":

            def reset(dbapi_connection: Any, connection_record: Any, reset_state: Any) -> None:
                self._pool_event(name, dbapi_connection, connection_record)

            return reset

        def listener(dbapi_connection: Any, connection_record: Any, *rest: Any) -> None:
            self._pool_event(name, dbapi_connection, connection_record)

        return listener

    def for_pid(self, pid: int) -> list[Statement]:
        with self._lock:
            return [s for s in self.statements if s.pid == pid]

    def sent(self, pid: int) -> list[str]:
        """The statements this backend was sent (client side), in order."""
        return [s.text for s in self.for_pid(pid) if s.source in ("sqlalchemy", "asyncpg")]

    def pool_events(self, pid: int) -> list[str]:
        return [s.text for s in self.for_pid(pid) if s.source == "pool"]


@dataclass
class Sample:
    at: float  # time.monotonic() in this process
    now: datetime.datetime  # the server's clock_timestamp()
    present: bool
    state: str | None = None
    query: str | None = None
    wait_event_type: str | None = None
    query_start: datetime.datetime | None = None
    state_change: datetime.datetime | None = None
    xact_start: datetime.datetime | None = None
    application_name: str | None = None


_SAMPLE = text(
    "SELECT clock_timestamp() AS now, a.pid, a.state, a.query, a.wait_event_type, "
    "a.query_start, a.state_change, a.xact_start, a.application_name "
    "FROM (SELECT 1) AS one LEFT JOIN pg_stat_activity AS a ON a.pid = :pid"
)


class BackendObserver:
    """Samples pg_stat_activity for one backend through an administrator connection.

    Read only. AUTOCOMMIT, so every sample sees fresh statistics (pg_stat_activity is
    otherwise snapshotted once per transaction).
    """

    def __init__(self, admin: AsyncEngine) -> None:
        self._admin = admin

    async def sample(self, pid: int) -> Sample:
        async with self._admin.connect() as conn:
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            return await self._sample(conn, pid)

    @staticmethod
    async def _sample(conn: AsyncConnection, pid: int) -> Sample:
        row = (await conn.execute(_SAMPLE, {"pid": pid})).one()
        at = time.monotonic()
        if row.pid is None:
            return Sample(at, row.now, present=False)
        return Sample(
            at,
            row.now,
            present=True,
            state=row.state,
            query=row.query,
            wait_event_type=row.wait_event_type,
            query_start=row.query_start,
            state_change=row.state_change,
            xact_start=row.xact_start,
            application_name=row.application_name,
        )

    async def until(
        self,
        pid: int,
        done: Callable[[Sample], bool],
        within: float,
        interval: float = 0.01,
    ) -> list[Sample]:
        """Sample until ``done(sample)`` or for ``within`` seconds; returns every sample."""
        samples: list[Sample] = []
        deadline = time.monotonic() + within
        async with self._admin.connect() as conn:  # one connection for all samples
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            while True:
                sample = await self._sample(conn, pid)
                samples.append(sample)
                if done(sample) or time.monotonic() >= deadline:
                    return samples
                await asyncio.sleep(interval)


def stopped_after_running(fragment: str) -> Callable[[Sample], bool]:
    """A ``done`` condition: the backend was seen running ``fragment`` and now is not."""
    is_running = running_query(fragment)
    seen = False

    def done(sample: Sample) -> bool:
        nonlocal seen
        if is_running(sample):
            seen = True
            return False
        return seen

    return done


def running_query(fragment: str) -> Callable[[Sample], bool]:
    """True while the backend is actively running a statement containing ``fragment``."""
    return lambda s: s.present and s.state == "active" and fragment in (s.query or "")


@dataclass
class ServerStop:
    """When the server stopped running a statement, measured on the server's clock."""

    query_start: datetime.datetime
    last_running: Sample
    first_stopped: Sample
    # state_change - query_start, when the first stopped sample still shows that query.
    exact_seconds: float | None

    @property
    def upper_bound_seconds(self) -> float:
        return (self.first_stopped.now - self.query_start).total_seconds()

    @property
    def lower_bound_seconds(self) -> float:
        return (self.last_running.now - self.query_start).total_seconds()

    @property
    def best_seconds(self) -> float:
        """The exact value when known, otherwise the (conservative) upper bound."""
        return self.exact_seconds if self.exact_seconds is not None else self.upper_bound_seconds

    def summary(self) -> dict[str, Any]:
        return {
            "server_stop_exact_s": self.exact_seconds,
            "server_stop_lower_bound_s": round(self.lower_bound_seconds, 3),
            "server_stop_upper_bound_s": round(self.upper_bound_seconds, 3),
            "after_stop": {
                "present": self.first_stopped.present,
                "state": self.first_stopped.state,
                "query": self.first_stopped.query,
            },
        }


def server_stop(samples: list[Sample], fragment: str) -> ServerStop:
    """Locate the moment the server stopped running ``fragment`` within ``samples``."""
    is_running = running_query(fragment)
    running = [i for i, s in enumerate(samples) if is_running(s)]
    assert running, f"the backend was never seen running {fragment!r}"
    last = running[-1]
    assert last + 1 < len(samples), f"the backend never stopped running {fragment!r}"
    stopped = samples[last + 1]
    started = samples[last].query_start
    assert started is not None
    exact = None
    if stopped.present and fragment in (stopped.query or "") and stopped.state_change:
        exact = round((stopped.state_change - started).total_seconds(), 3)
    return ServerStop(started, samples[last], stopped, exact)


@dataclass
class Processed:
    actor: str
    started: float
    finished: float
    exception: str | None
    message: str | None
    thread: str


class ProcessRecorder(Middleware):
    """Records each message's outcome on its worker thread (the "worker thread" layer)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started: dict[str, float] = {}
        self.processed: list[Processed] = []

    def before_process_message(self, broker: Broker, message: Any) -> None:
        with self._lock:
            self._started[message.message_id] = time.monotonic()

    def after_process_message(
        self, broker: Broker, message: Any, *, result: Any = None, exception: Any = None
    ) -> None:
        finished = time.monotonic()
        with self._lock:
            started = self._started.pop(message.message_id, finished)
            self.processed.append(
                Processed(
                    message.actor_name,
                    started,
                    finished,
                    type(exception).__name__ if exception is not None else None,
                    str(exception) if exception is not None else None,
                    threading.current_thread().name,
                )
            )

    def outcome(self, actor: str) -> Processed | None:
        with self._lock:
            return next((p for p in self.processed if p.actor == actor), None)
