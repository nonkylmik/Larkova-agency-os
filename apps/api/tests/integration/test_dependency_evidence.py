"""Stage 1e.1 evidence phase A1-A4, A8, A9 (owner authorization 2026-12-07; ADR-008 Amendment 1).

Test-only evidence. No production code depends on it, and it changes no production behaviour:
every engine is a fresh, disposable ``create_worker_engine`` engine connected as ``larkova_app``
to ``<POSTGRES_DB>_test``; statements are ``SELECT``s and ``pg_sleep`` only. Every listener,
task factory, monkeypatch and context-variable value is removed or reset in ``finally``.

Asserted (design preconditions; a failure is a stop condition, never repaired here):

- **A1**: raising inside each of the seven connection events keeps the refused operation off
  the server, the raised exception reaches the caller, and the connection is still cleanable.
  Whether a statement reached the driver is judged by a driver-level spy and asyncpg's query
  logger, never by the SQLAlchemy listener's observations (run2 correction). For the
  ``commit`` event the final assertion is **expected to fail**: run1 showed the connection is
  returned to the pool with an open transaction. That is an adverse finding requiring design
  resolution (owner decision 2026-12-07); it is recorded, not accepted.
- **A2**: a reconnect after invalidation, and every new checkout, gets a new pool proxy.
- **A3a/b**: the pool ``invalidate`` event fires once, for the checkout's DBAPI connection,
  before the entry-3 and entry-1 tasks are created.
- **A4**: ``rollback`` and ``rollback_savepoint`` are inert after invalidation; ``commit`` is not.

Record-only (no assertion, no classification, no authorization):

- **A1 remedy probe**: explicit rollback and invalidation after a refused commit, observed as
  candidate remedies only; neither is implemented or adopted.
- **A3c/d**: the check-in terminate path; a raising ``invalidate`` listener (with its pool
  lifecycle recorded before any cleanup).
- **A8**: trusted boot, disposal and cleanup paths. ``EP_RUNTIME_MARKER`` and
  ``EP_HANDLER_CONTEXT`` are **test-local stand-ins** for the frozen design's internal
  runtime context variable (revision 5 §A3) and handler-attribution context (revision 5 §A2-A,
  revision 7 signal C). They are separate variables with distinct values. The
  ``runtime_shutdown`` scenario sets **no** marker: placing one inside production disposal code
  would require modifying or instrumenting it. A8 therefore does not validate the production
  shutdown-marker lifecycle.
- **A9**: which task emits close-time events of a handler-owned connection. The flag
  ``a3_owner_rule_holds`` evaluates the frozen §A3 rule literally (``current_task() is owner``)
  for the record only; it authorizes nothing. C2 is recorded per task, not re-tested.
"""

import asyncio
import contextlib
import contextvars
import itertools
import logging
import os
import sys
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from types import CodeType, FrameType
from typing import Any

import asyncpg.connection
import greenlet
import pytest
from dramatiq.asyncio import get_event_loop_thread
from dramatiq.broker import Broker
from dramatiq.brokers.stub import StubBroker
from dramatiq.middleware import AsyncIO, Middleware
from dramatiq.worker import Worker
from sqlalchemy import event, text
from sqlalchemy.connectors.asyncio import AsyncAdapt_terminate
from sqlalchemy.dialects.postgresql.asyncpg import AsyncAdapt_asyncpg_connection
from sqlalchemy.engine import Connection, Transaction
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncTransaction
from sqlalchemy.ext.asyncio import base as sqlalchemy_async_base
from sqlalchemy.pool import AsyncAdaptedQueuePool
from sqlalchemy.util import concurrency as sqlalchemy_concurrency

from app.core.config import Settings
from app.workers.broker import task_broker_middleware
from app.workers.database import (
    WORKER_APPLICATION_NAME,
    create_worker_engine,
    verify_worker_database,
)
from app.workers.runtime import WorkerDatabase, install_worker_database
from tests.worker_support import (
    BackendObserver,
    StatementRecorder,
    record_evidence,
    running_worker,
)

# --- Identities (as in CP-P) -------------------------------------------------------------------

ENTRY1_COROUTINE = AsyncConnection.close.__code__
RUN_TO_COMPLETION = sqlalchemy_async_base._run_to_completion.__code__
ENTRY1_CALLER = AsyncConnection.__aexit__.__code__
ENTRY2_COROUTINE = asyncpg.connection.Connection._cancel.__code__
ENTRY2_CREATOR = asyncpg.connection.Connection._cancel_current_command.__code__
ENTRY3_COROUTINE = AsyncAdapt_asyncpg_connection._terminate_graceful_close.__code__
ENTRY3_CREATOR = AsyncAdapt_terminate.terminate.__code__
GREENLET_SPAWN = sqlalchemy_concurrency.greenlet_spawn.__code__

# The 11 (wrapper, root) pairs, by name only, for labelling recorded events (S5; not judged).
PAIRS: dict[str, tuple[CodeType, CodeType]] = {
    "execute": (AsyncConnection.execute.__code__, Connection.execute.__code__),
    "exec_driver_sql": (
        AsyncConnection.exec_driver_sql.__code__,
        Connection.exec_driver_sql.__code__,
    ),
    "commit": (AsyncConnection.commit.__code__, Connection.commit.__code__),
    "rollback": (AsyncConnection.rollback.__code__, Connection.rollback.__code__),
    "close": (AsyncConnection.close.__code__, Connection.close.__code__),
    "begin": (AsyncTransaction.start.__code__, Connection.begin.__code__),
    "begin_nested": (AsyncTransaction.start.__code__, Connection.begin_nested.__code__),
    "tx_commit": (AsyncTransaction.commit.__code__, Transaction.commit.__code__),
    "tx_rollback": (AsyncTransaction.rollback.__code__, Transaction.rollback.__code__),
    "tx_close": (AsyncTransaction.close.__code__, Transaction.close.__code__),
    "tx_exit": (AsyncTransaction.__aexit__.__code__, Transaction.__exit__.__code__),
}

CONNECTION_EVENTS = (
    "before_cursor_execute",
    "begin",
    "commit",
    "rollback",
    "savepoint",
    "rollback_savepoint",
    "release_savepoint",
)
SLEEP_SQL = "SELECT pg_sleep(30)"
SLEEP_FRAGMENT = "pg_sleep(30)"
WAIT_SECONDS = 10.0
_ASYNCIO_DIR = os.path.normcase(os.path.realpath(os.path.dirname(asyncio.__file__)))
_THIS_FILE = os.path.normcase(os.path.realpath(__file__))

# Test-local stand-ins (see the module docstring). Distinct variables, distinct values.
EP_HANDLER_CONTEXT: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "ep_handler_context", default=None
)
EP_RUNTIME_MARKER: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "ep_runtime_marker", default=None
)
MARKER_VALUE = "ep-runtime-marker"

# One ordering counter shared by every recorder in this module (atomic under the GIL).
SEQ = itertools.count(1)


def describe(code: CodeType | None) -> dict[str, Any] | None:
    if code is None:
        return None
    return {"qualname": code.co_qualname, "firstlineno": code.co_firstlineno}


def _pair_name(pair: tuple[CodeType | None, CodeType | None]) -> str | None:
    return next((name for name, known in PAIRS.items() if known == pair), None)


def _in_asyncio(filename: str) -> bool:
    return os.path.normcase(os.path.realpath(os.path.dirname(filename))) == _ASYNCIO_DIR


def _chain_contains(exc: BaseException | None, kind: type[BaseException]) -> bool:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, kind):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


def _unique(label: str) -> str:
    return f"ep-{label}-{uuid.uuid4().hex[:10]}"


# --- Task recording (creator rule, as in CP-P, plus order and context values) -----------------


@dataclass
class Created:
    seq: int
    task: "asyncio.Task[Any]"
    coroutine: CodeType | None
    stack: list[CodeType]
    handler_context: str | None
    runtime_marker: str | None

    @property
    def creator(self) -> CodeType | None:
        return self.stack[0] if self.stack else None

    @property
    def creator_caller(self) -> CodeType | None:
        return self.stack[1] if len(self.stack) > 1 else None

    @property
    def by_test(self) -> bool:
        creator = self.creator
        return creator is not None and (
            os.path.normcase(os.path.realpath(creator.co_filename)) == _THIS_FILE
        )

    def c2_holds(self) -> bool:
        return (
            self.coroutine is ENTRY1_COROUTINE
            and self.creator is RUN_TO_COMPLETION
            and self.creator_caller is ENTRY1_CALLER
        )

    def evidence(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "coroutine": describe(self.coroutine),
            "creator": describe(self.creator),
            "creator_caller": describe(self.creator_caller),
            "c2_holds": self.c2_holds(),
            "by_test": self.by_test,
            "handler_context": self.handler_context,
            "runtime_marker": self.runtime_marker,
            "done": self.task.done(),
        }


class TaskRecorder:
    """A recording ``(loop, coro, **kwargs)`` task factory; forwards kwargs unchanged."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.created: list[Created] = []

    def __call__(
        self, loop: asyncio.AbstractEventLoop, coro: Any, **kwargs: Any
    ) -> "asyncio.Task[Any]":
        stack: list[CodeType] = []
        frame: FrameType | None = sys._getframe(1)
        while frame is not None and len(stack) < 8:
            if not _in_asyncio(frame.f_code.co_filename):
                stack.append(frame.f_code)
            frame = frame.f_back
        context = kwargs.get("context")
        if context is not None:
            handler = context.get(EP_HANDLER_CONTEXT, None)
            marker = context.get(EP_RUNTIME_MARKER, None)
        else:
            handler = EP_HANDLER_CONTEXT.get()
            marker = EP_RUNTIME_MARKER.get()
        seq = next(SEQ)
        task = asyncio.Task(coro, loop=loop, **kwargs)
        with self._lock:
            self.created.append(
                Created(seq, task, getattr(coro, "cr_code", None), stack, handler, marker)
            )
        return task

    def snapshot(self) -> list[Created]:
        with self._lock:
            return list(self.created)

    def library(self) -> list[Created]:
        return [c for c in self.snapshot() if not c.by_test]

    def find(self, task: "asyncio.Task[Any] | None") -> Created | None:
        return next((c for c in self.snapshot() if c.task is task), None)

    @contextlib.contextmanager
    def installed(self) -> Iterator["TaskRecorder"]:
        loop = asyncio.get_running_loop()
        assert loop.get_task_factory() is None
        loop.set_task_factory(self)
        try:
            yield self
        finally:
            loop.set_task_factory(None)

    async def settle(self) -> None:
        pending = [c.task for c in self.library() if not c.task.done()]
        if pending:
            await asyncio.wait(pending, timeout=WAIT_SECONDS)


def describe_task(task: "asyncio.Task[Any] | None", recorder: TaskRecorder) -> dict[str, Any]:
    if task is None:
        return {"task": None}
    created = recorder.find(task)
    coro = task.get_coro()
    out: dict[str, Any] = {
        "task_coroutine": describe(getattr(coro, "cr_code", None)),
        "recorded_by_factory": created is not None,
    }
    if created is not None:
        out.update(created.evidence())
    return out


# --- Event recording (wrapper/root as in CP-P, plus task and context values) ------------------


@dataclass
class Observed:
    seq: int
    event: str
    conn: Any
    statement: str | None
    invalidated: bool | None
    bottom: CodeType | None
    wrapper: CodeType | None
    task: "asyncio.Task[Any] | None"
    handler_context_in_listener: str | None
    runtime_marker_in_listener: str | None
    handler_context_in_task: str | None
    runtime_marker_in_task: str | None

    @property
    def pair(self) -> str | None:
        return _pair_name((self.wrapper, self.bottom))

    def evidence(self, recorder: TaskRecorder) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "event": self.event,
            "statement": self.statement,
            "invalidated": self.invalidated,
            "pair": self.pair,
            "bottom": describe(self.bottom),
            "wrapper": describe(self.wrapper),
            "handler_context_in_listener": self.handler_context_in_listener,
            "runtime_marker_in_listener": self.runtime_marker_in_listener,
            "handler_context_in_task": self.handler_context_in_task,
            "runtime_marker_in_task": self.runtime_marker_in_task,
            "emitting_task": describe_task(self.task, recorder),
        }


def _observe(event_name: str, kw: dict[str, Any]) -> Observed:
    chain: list[CodeType] = []
    frame: FrameType | None = sys._getframe(2)
    while frame is not None:
        chain.append(frame.f_code)
        frame = frame.f_back
    parent = greenlet.getcurrent().parent
    parent_frame = parent.gr_frame if parent is not None else None
    parent_top = parent_frame.f_code if parent_frame is not None else None
    awaiting = parent_frame.f_back if parent_frame is not None else None
    wrapper = awaiting.f_code if (parent_top is GREENLET_SPAWN and awaiting is not None) else None
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    task_context = task.get_context() if task is not None else None
    conn = kw.get("conn")
    return Observed(
        seq=next(SEQ),
        event=event_name,
        conn=conn,
        statement=kw.get("statement"),
        invalidated=getattr(conn, "invalidated", None),
        bottom=chain[-1] if chain else None,
        wrapper=wrapper,
        task=task,
        handler_context_in_listener=EP_HANDLER_CONTEXT.get(),
        runtime_marker_in_listener=EP_RUNTIME_MARKER.get(),
        handler_context_in_task=(
            task_context.get(EP_HANDLER_CONTEXT, None) if task_context is not None else None
        ),
        runtime_marker_in_task=(
            task_context.get(EP_RUNTIME_MARKER, None) if task_context is not None else None
        ),
    )


class EventRecorder:
    """Listens to every connection event of one sync engine; removed by ``detach``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.observed: list[Observed] = []
        self._listeners: list[tuple[Any, str, Callable[..., None]]] = []

    def attach(self, sync_engine: Any) -> None:
        for name in CONNECTION_EVENTS:

            def listener(_name: str = name, **kw: Any) -> None:
                observed = _observe(_name, kw)
                with self._lock:
                    self.observed.append(observed)

            event.listen(sync_engine, name, listener, named=True)
            self._listeners.append((sync_engine, name, listener))

    def detach(self) -> None:
        for target, name, listener in self._listeners:
            with contextlib.suppress(Exception):
                event.remove(target, name, listener)
        self._listeners.clear()

    def snapshot(self) -> list[Observed]:
        with self._lock:
            return list(self.observed)


# --- Fixtures and helpers ---------------------------------------------------------------------


@pytest.fixture
async def engine(live_settings: Settings) -> AsyncIterator[AsyncEngine]:
    """A disposable worker engine, already booted (first connect done) like the runtime."""
    disposable = create_worker_engine(live_settings)
    await verify_worker_database(disposable, live_settings)
    yield disposable
    await disposable.dispose()


@contextlib.asynccontextmanager
async def recorded_engine(live_settings: Settings) -> AsyncIterator[tuple[AsyncEngine, Any]]:
    """A disposable worker engine with a ``StatementRecorder`` attached (client side)."""
    recorder = StatementRecorder()
    disposable = recorder(live_settings)
    try:
        await verify_worker_database(disposable, live_settings)
        yield disposable, recorder
    finally:
        await disposable.dispose()


async def _wait_until_running(admin_db: AsyncEngine) -> bool:
    query = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE application_name = :app AND state = 'active' AND query LIKE :fragment"
    )
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        async with admin_db.connect() as conn:
            count = (
                await conn.execute(
                    query, {"app": WORKER_APPLICATION_NAME, "fragment": f"%{SLEEP_FRAGMENT}%"}
                )
            ).scalar_one()
        if count:
            return True
        await asyncio.sleep(0.05)
    return False


async def _worker_backend_pids(admin_db: AsyncEngine) -> set[int]:
    async with admin_db.connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        rows = await conn.execute(
            text("SELECT pid FROM pg_stat_activity WHERE application_name = :app"),
            {"app": WORKER_APPLICATION_NAME},
        )
        return {row.pid for row in rows}


def _sample_evidence(sample: Any) -> dict[str, Any]:
    return {
        "present": sample.present,
        "state": sample.state,
        "query": sample.query,
        "query_start": sample.query_start,
        "xact_start": sample.xact_start,
    }


class EpRefusal(RuntimeError):
    """Raised by the test-local refusing listener (A1)."""


class EpInvalidateListenerError(RuntimeError):
    """Raised by the test-local raising ``invalidate`` listener (A3d)."""


class EpHandlerConnection(AsyncConnection):
    """Test-local stand-in for a handler connection (A9). Overrides nothing."""


# --- A1: refusal by raising inside each connection event --------------------------------------


def _signature(name: str, target: str) -> Callable[[str], bool]:
    def upper(statement: str) -> str:
        return statement.lstrip().upper()

    signatures: dict[str, Callable[[str], bool]] = {
        "before_cursor_execute": lambda s: target in s,
        "begin": lambda s: upper(s).startswith("BEGIN"),
        "commit": lambda s: upper(s).startswith("COMMIT"),
        "rollback": lambda s: upper(s).startswith("ROLLBACK") and "SAVEPOINT" not in upper(s),
        "savepoint": lambda s: upper(s).startswith("SAVEPOINT"),
        "rollback_savepoint": lambda s: upper(s).startswith("ROLLBACK TO SAVEPOINT"),
        "release_savepoint": lambda s: upper(s).startswith("RELEASE SAVEPOINT"),
    }
    return signatures[name]


@dataclass(eq=False)
class DriverSend:
    seq: int
    pid: int | None
    via: str
    query: str


class DriverSpy:
    """Test-local: records SQL text actually handed to asyncpg, per backend pid.

    Two entry points cover every statement the asyncpg dialect sends: the adapter's
    ``_prepare`` (every cursor statement, including SAVEPOINT clauses) and asyncpg's
    ``Connection.execute`` (transaction commands issued by asyncpg's ``Transaction``). Both
    wrappers delegate unchanged; ``monkeypatch`` restores the originals at teardown.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.sends: list[DriverSend] = []

    def _add(self, pid: int | None, via: str, query: Any) -> None:
        with self._lock:
            self.sends.append(DriverSend(next(SEQ), pid, via, str(query)))

    def install(self, monkeypatch: pytest.MonkeyPatch) -> "DriverSpy":
        spy = self
        original_prepare = AsyncAdapt_asyncpg_connection._prepare
        original_execute = asyncpg.connection.Connection.execute

        async def prepare(adapter: Any, operation: Any, *args: Any, **kwargs: Any) -> Any:
            spy._add(adapter._connection.get_server_pid(), "adapter._prepare", operation)
            return await original_prepare(adapter, operation, *args, **kwargs)

        async def execute(connection: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
            spy._add(connection.get_server_pid(), "asyncpg.Connection.execute", query)
            return await original_execute(connection, query, *args, **kwargs)

        monkeypatch.setattr(AsyncAdapt_asyncpg_connection, "_prepare", prepare)
        monkeypatch.setattr(asyncpg.connection.Connection, "execute", execute)
        return self

    def between(self, pid: int, start: int, end: int | None = None) -> list[DriverSend]:
        with self._lock:
            return [
                s
                for s in self.sends
                if s.pid == pid and s.seq > start and (end is None or s.seq < end)
            ]


def _sends_evidence(sends: list[DriverSend]) -> list[dict[str, Any]]:
    return [{"seq": s.seq, "via": s.via, "query": s.query} for s in sends]


def _by_source(entries: list[Any], source: str) -> list[str]:
    return [e.text for e in entries if e.source == source]


ADVERSE_A1_COMMIT = (
    "ADVERSE FINDING (owner decision 2026-12-07): the refused commit reaches the caller and "
    "does not reach the server, but the connection is returned to the pool with an open "
    "transaction. Not acceptable; requires design resolution. Not a pass."
)


def _a1_refused_operation(event_name: str, conn: AsyncConnection, nested: Any, target: str) -> Any:
    if event_name == "before_cursor_execute":
        return conn.execute(text(f"SELECT 2 /* {target} */"))
    if event_name == "begin":
        return conn.begin()
    if event_name == "commit":
        return conn.commit()
    if event_name == "rollback":
        return conn.rollback()
    if event_name == "savepoint":
        return conn.begin_nested()
    assert nested is not None
    if event_name == "rollback_savepoint":
        return nested.rollback()
    return nested.commit()


def _transaction_state(conn: AsyncConnection, fairy: Any, driver: Any) -> dict[str, Any]:
    sync = conn.sync_connection
    root = sync._transaction if sync is not None else None
    return {
        "sqlalchemy_in_transaction": conn.in_transaction(),
        "sqlalchemy_root_transaction_attached": root is not None,
        "sqlalchemy_root_transaction_active": root.is_active if root is not None else None,
        "adapter_transaction_present": (
            fairy.dbapi_connection._transaction is not None
            if fairy.dbapi_connection is not None
            else None
        ),
        "driver_closed": driver.is_closed(),
        "driver_in_transaction": None if driver.is_closed() else driver.is_in_transaction(),
    }


@pytest.mark.parametrize("event_name", CONNECTION_EVENTS)
async def test_a1_refusal_by_raising(
    event_name: str,
    live_settings: Settings,
    admin_db: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _unique("a1-target")
    pre = _unique("a1-pre")
    observer = BackendObserver(admin_db)
    spy = DriverSpy().install(monkeypatch)
    armed: dict[str, Any] = {"on": False, "fired": 0, "recorder_entries_at_refusal": None}
    holder: dict[str, Any] = {}

    async with recorded_engine(live_settings) as (disposable, statements):

        def refuse(**kw: Any) -> None:
            if armed["on"]:
                armed["on"] = False
                armed["fired"] += 1
                # Listener order: what StatementRecorder had already logged when we refused.
                armed["recorder_entries_at_refusal"] = [
                    {"source": s.source, "text": s.text}
                    for s in statements.for_pid(holder["pid"])[holder["entries_before"] :]
                ]
                raise EpRefusal(f"ep refusal: {event_name}")

        sync_engine = disposable.sync_engine
        event.listen(sync_engine, event_name, refuse, named=True, insert=True)
        listener_order = [
            getattr(fn, "__name__", repr(fn)) for fn in sync_engine.dispatch.before_cursor_execute
        ]
        outcome: dict[str, Any] = {}
        try:
            async with disposable.connect() as conn:
                await conn.execute(text(f"SELECT 1 /* {pre} */"))
                fairy = await conn.get_raw_connection()
                driver = fairy.driver_connection
                pid = driver.get_server_pid()
                holder["pid"] = pid
                nested = None
                if event_name == "begin":
                    await conn.commit()
                elif event_name in ("rollback_savepoint", "release_savepoint"):
                    nested = await conn.begin_nested()
                    await conn.execute(text(f"SELECT 2 /* {pre} */"))
                before = await observer.sample(pid)
                holder["entries_before"] = len(statements.for_pid(pid))
                pool_events_before = len(statements.pool_events(pid))
                armed_seq = next(SEQ)
                armed["on"] = True
                caught: BaseException | None = None
                try:
                    await _a1_refused_operation(event_name, conn, nested, target)
                except BaseException as exc:  # recorded and asserted below
                    caught = exc
                armed["on"] = False
                operation_end_seq = next(SEQ)
                after = await observer.sample(pid)
                entries_after = statements.for_pid(pid)[holder["entries_before"] :]
                state_before_close = _transaction_state(conn, fairy, driver)
                outcome.update(
                    exception_type=type(caught).__name__ if caught is not None else None,
                    exception_chain_has_refusal=_chain_contains(caught, EpRefusal),
                    invalidated_after=conn.invalidated,
                    server_before=_sample_evidence(before),
                    server_after=_sample_evidence(after),
                    client_sqlalchemy_listener_observed=_by_source(entries_after, "sqlalchemy"),
                    client_asyncpg_query_logger=_by_source(entries_after, "asyncpg"),
                    client_handle_error=_by_source(entries_after, "error"),
                    driver_sends_during_operation=_sends_evidence(
                        spy.between(pid, armed_seq, operation_end_seq)
                    ),
                    transaction_state_before_close=state_before_close,
                )
                close_seq = next(SEQ)
            checked_out = sync_engine.pool.checkedout()
            driver_closed = driver.is_closed()
            driver_in_transaction = None if driver_closed else driver.is_in_transaction()
            after_checkin = await observer.sample(pid)
            outcome.update(
                driver_sends_during_close=_sends_evidence(spy.between(pid, close_seq)),
                pool_events_after_arming=statements.pool_events(pid)[pool_events_before:],
                server_after_checkin=_sample_evidence(after_checkin),
            )
        finally:
            event.remove(sync_engine, event_name, refuse)
    signature = _signature(event_name, target)
    combined = (
        outcome["client_sqlalchemy_listener_observed"] + outcome["client_asyncpg_query_logger"]
    )
    reached_client_combined = [s for s in combined if signature(s)]
    reached_query_logger = [s for s in outcome["client_asyncpg_query_logger"] if signature(s)]
    reached_driver = [s for s in outcome["driver_sends_during_operation"] if signature(s["query"])]
    server_query = outcome["server_after"]["query"] or ""
    open_after_checkin = bool(driver_in_transaction) or (
        outcome["server_after_checkin"]["state"] == "idle in transaction"
    )
    record_evidence(
        f"EP-A1/{event_name}",
        listener_fired=armed["fired"],
        before_cursor_execute_listener_order=listener_order,
        recorder_entries_at_refusal=armed["recorder_entries_at_refusal"],
        checked_out_after_close=checked_out,
        driver_closed_after_close=driver_closed,
        driver_in_transaction_after_close=driver_in_transaction,
        refused_operation_in_sqlalchemy_listener_observations=[
            s for s in outcome["client_sqlalchemy_listener_observed"] if signature(s)
        ],
        refused_operation_in_asyncpg_query_logger=reached_query_logger,
        refused_operation_handed_to_driver=reached_driver,
        refused_operation_last_on_server=signature(server_query),
        open_transaction_after_checkin=open_after_checkin,
        adverse_finding=ADVERSE_A1_COMMIT if open_after_checkin else None,
        **outcome,
    )
    assert armed["fired"] == 1
    assert outcome["exception_chain_has_refusal"], outcome["exception_type"]
    # Did the refused operation reach the driver? Judged at the driver (spy) and by asyncpg's
    # own query logger, never from the SQLAlchemy listener's observations.
    assert reached_driver == []
    assert reached_query_logger == []
    if event_name != "before_cursor_execute":
        # Unchanged from run1 for the six events whose statements the listener never sees.
        assert reached_client_combined == []
    assert not signature(server_query)
    assert checked_out == 0
    # Unchanged from run1. For the commit event this fails: see ADVERSE_A1_COMMIT.
    assert driver_closed or driver_in_transaction is False, ADVERSE_A1_COMMIT


@pytest.mark.parametrize("remedy", ["explicit_rollback", "invalidate"])
async def test_a1_commit_refusal_remedy_probe(
    remedy: str,
    live_settings: Settings,
    admin_db: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Record only: candidate remedies after a refused commit. Implements neither."""
    observer = BackendObserver(admin_db)
    spy = DriverSpy().install(monkeypatch)
    armed = {"on": False}

    def refuse(**kw: Any) -> None:
        if armed["on"]:
            armed["on"] = False
            raise EpRefusal("ep refusal: commit")

    outcome: dict[str, Any] = {}
    async with recorded_engine(live_settings) as (disposable, statements):
        sync_engine = disposable.sync_engine
        event.listen(sync_engine, "commit", refuse, named=True, insert=True)
        try:
            pids_before = await _worker_backend_pids(admin_db)
            async with disposable.connect() as conn:
                await conn.execute(text(f"SELECT 1 /* {_unique('a1-remedy')} */"))
                fairy = await conn.get_raw_connection()
                driver = fairy.driver_connection
                pid = driver.get_server_pid()
                pool_events_before = len(statements.pool_events(pid))
                armed["on"] = True
                try:
                    await conn.commit()
                    outcome["commit_outcome"] = "returned"
                except BaseException as exc:  # record only
                    outcome["commit_outcome"] = type(exc).__name__
                armed["on"] = False
                outcome["state_after_refusal"] = _transaction_state(conn, fairy, driver)
                remedy_seq = next(SEQ)
                try:
                    if remedy == "explicit_rollback":
                        await conn.rollback()
                    else:
                        await conn.invalidate()
                    outcome["remedy_outcome"] = "returned"
                except BaseException as exc:  # record only
                    outcome["remedy_outcome"] = type(exc).__name__
                outcome["state_after_remedy"] = _transaction_state(conn, fairy, driver)
                outcome["server_after_remedy"] = _sample_evidence(await observer.sample(pid))
            outcome["driver_sends_after_remedy"] = _sends_evidence(spy.between(pid, remedy_seq))
            outcome["checked_out_after_close"] = sync_engine.pool.checkedout()
            outcome["driver_closed_after_close"] = driver.is_closed()
            outcome["driver_in_transaction_after_close"] = (
                None if driver.is_closed() else driver.is_in_transaction()
            )
            outcome["server_after_checkin"] = _sample_evidence(await observer.sample(pid))
            outcome["pool_events_after_arming"] = statements.pool_events(pid)[pool_events_before:]
            outcome["new_worker_backends"] = sorted(
                (await _worker_backend_pids(admin_db)) - pids_before
            )
        finally:
            event.remove(sync_engine, "commit", refuse)
    record_evidence(
        f"EP-A1/commit_remedy_probe/{remedy}",
        record_only_note=(
            "candidate remedy observed only; neither remedy is implemented, adopted or "
            "authorized by this record"
        ),
        **outcome,
    )


# --- A2: pool proxy identity ------------------------------------------------------------------


async def test_a2_new_proxy_after_reconnect(engine: AsyncEngine) -> None:
    pool = engine.sync_engine.pool
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
        sync_before = conn.sync_connection
        fairy_before = await conn.get_raw_connection()
        driver_before = fairy_before.driver_connection
        pid_before = driver_before.get_server_pid()
        await conn.commit()
        await conn.invalidate()
        invalidated = conn.invalidated
        await conn.execute(text("SELECT 1"))  # reconnects on the same Connection object
        fairy_after = await conn.get_raw_connection()
        driver_after = fairy_after.driver_connection
        same_connection_object = conn.sync_connection is sync_before
        pid_after = driver_after.get_server_pid()
    # The in-transaction variant: reconnect is refused until the invalid transaction ends.
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
        fairy_tx_before = await conn.get_raw_connection()
        await conn.invalidate()
        try:
            await conn.execute(text("SELECT 1"))
            in_tx_reconnect = "none"
        except Exception as exc:
            in_tx_reconnect = type(exc).__name__
        await conn.rollback()
        await conn.execute(text("SELECT 1"))
        fairy_tx_after = await conn.get_raw_connection()
    record_evidence(
        "EP-A2/reconnect",
        pool_class=type(pool).__name__,
        invalidated_before_reconnect=invalidated,
        same_connection_object=same_connection_object,
        new_proxy_after_reconnect=fairy_after is not fairy_before,
        new_driver_after_reconnect=driver_after is not driver_before,
        pid_before=pid_before,
        pid_after=pid_after,
        in_transaction_reconnect_outcome=in_tx_reconnect,
        in_transaction_new_proxy_after_rollback=fairy_tx_after is not fairy_tx_before,
    )
    assert type(pool) is AsyncAdaptedQueuePool
    assert fairy_after is not fairy_before
    assert same_connection_object


async def test_a2_new_proxy_per_checkout_driver_reuse(engine: AsyncEngine) -> None:
    async with engine.connect() as first:
        await first.execute(text("SELECT 1"))
        fairy_first = await first.get_raw_connection()
        driver_first = fairy_first.driver_connection
        sync_first = first.sync_connection
        first.info["ep_a2b"] = "first-checkout"
    async with engine.connect() as second:
        await second.execute(text("SELECT 1"))
        fairy_second = await second.get_raw_connection()
        driver_second = fairy_second.driver_connection
        sync_second = second.sync_connection
        persisted = second.info.get("ep_a2b")
    record_evidence(
        "EP-A2/driver_reuse",
        same_driver=driver_second is driver_first,
        new_proxy=fairy_second is not fairy_first,
        new_connection_object=sync_second is not sync_first,
        info_persisted=persisted,
    )
    assert driver_second is driver_first
    assert fairy_second is not fairy_first
    assert persisted == "first-checkout"


# --- A3: the pool invalidate event ------------------------------------------------------------


@dataclass
class Invalidation:
    seq: int
    dbapi: Any
    exception: str | None
    task: "asyncio.Task[Any] | None"


@dataclass(eq=False)  # identity hash: SQLAlchemy's event registry requires hashable listeners
class InvalidationRecorder:
    seen: list[Invalidation] = field(default_factory=list)

    def __call__(self, dbapi_connection: Any, connection_record: Any, exception: Any) -> None:
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
        self.seen.append(
            Invalidation(
                next(SEQ),
                dbapi_connection,
                type(exception).__name__ if exception is not None else None,
                task,
            )
        )

    def for_dbapi(self, dbapi: Any) -> list[Invalidation]:
        return [i for i in self.seen if i.dbapi is dbapi]


def _a3_ordering(
    mine: list[Invalidation], recorder: TaskRecorder, since: int
) -> tuple[list[Created], list[Created]]:
    after = [c for c in recorder.library() if c.seq > since]
    entry3 = [c for c in after if c.coroutine is ENTRY3_COROUTINE]
    entry1 = [c for c in after if c.coroutine is ENTRY1_COROUTINE]
    return entry3, entry1


async def test_a3_invalidate_event_on_cancellation(
    engine: AsyncEngine, admin_db: AsyncEngine
) -> None:
    invalidations = InvalidationRecorder()
    event.listen(engine.sync_engine, "invalidate", invalidations)
    holder: dict[str, Any] = {}

    async def run_query() -> None:
        async with engine.connect() as conn:
            holder["dbapi"] = (await conn.get_raw_connection()).dbapi_connection
            await conn.execute(text(SLEEP_SQL))

    recorder = TaskRecorder()
    try:
        with recorder.installed():
            query = asyncio.create_task(run_query())
            assert await _wait_until_running(admin_db), "the query never started"
            cancel_seq = next(SEQ)
            query.cancel()
            with pytest.raises(asyncio.CancelledError):
                await query
            await recorder.settle()
    finally:
        event.remove(engine.sync_engine, "invalidate", invalidations)
    mine = invalidations.for_dbapi(holder["dbapi"])
    entry3, entry1 = _a3_ordering(mine, recorder, cancel_seq)
    entry2 = [
        c for c in recorder.library() if c.seq > cancel_seq and c.coroutine is ENTRY2_COROUTINE
    ]
    record_evidence(
        "EP-A3/cancellation",
        cancel_seq=cancel_seq,
        invalidations=[
            {"seq": i.seq, "exception": i.exception, "task": describe_task(i.task, recorder)}
            for i in mine
        ],
        entry2=[c.evidence() for c in entry2],
        entry3=[c.evidence() for c in entry3],
        entry1=[c.evidence() for c in entry1],
    )
    assert len(mine) == 1
    assert entry1, "no entry-1 close task after the cancellation"
    assert all(mine[0].seq < c.seq for c in entry3 + entry1)


async def test_a3_invalidate_event_on_explicit_invalidate(engine: AsyncEngine) -> None:
    invalidations = InvalidationRecorder()
    event.listen(engine.sync_engine, "invalidate", invalidations)
    recorder = TaskRecorder()
    try:
        with recorder.installed():
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
                dbapi = (await conn.get_raw_connection()).dbapi_connection
                start = next(SEQ)
                await conn.invalidate()
            await recorder.settle()
    finally:
        event.remove(engine.sync_engine, "invalidate", invalidations)
    mine = invalidations.for_dbapi(dbapi)
    entry3, entry1 = _a3_ordering(mine, recorder, start)
    record_evidence(
        "EP-A3/explicit",
        start_seq=start,
        invalidations=[
            {"seq": i.seq, "exception": i.exception, "task": describe_task(i.task, recorder)}
            for i in mine
        ],
        entry3=[c.evidence() for c in entry3],
        entry1=[c.evidence() for c in entry1],
    )
    assert len(mine) == 1
    assert entry1, "no entry-1 close task after the invalidation"
    assert all(mine[0].seq < c.seq for c in entry3 + entry1)


async def test_a3_checkin_terminate_path(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Record only: cancel the close task while the pool's reset-on-return rollback waits."""
    invalidations = InvalidationRecorder()
    event.listen(engine.sync_engine, "invalidate", invalidations)
    original = AsyncAdapt_asyncpg_connection.rollback
    gate = {"armed": False}
    entered = asyncio.Event()

    def slow_rollback(self: Any) -> None:
        if gate["armed"]:
            gate["armed"] = False
            entered.set()
            sqlalchemy_concurrency.await_(asyncio.sleep(5))
        original(self)

    monkeypatch.setattr(AsyncAdapt_asyncpg_connection, "rollback", slow_rollback)
    holder: dict[str, Any] = {}

    async def body() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            fairy = await conn.get_raw_connection()
            holder["dbapi"] = fairy.dbapi_connection
            holder["driver"] = fairy.driver_connection
            await conn.commit()  # no SQLAlchemy transaction left: close resets at the pool
            gate["armed"] = True

    recorder = TaskRecorder()
    outcome: dict[str, Any] = {}
    try:
        with recorder.installed():
            runner = asyncio.create_task(body())
            try:
                await asyncio.wait_for(entered.wait(), WAIT_SECONDS)
                outcome["reset_rollback_entered"] = True
            except TimeoutError:
                outcome["reset_rollback_entered"] = False
            cancel_seq = next(SEQ)
            pending_closes = [
                c
                for c in recorder.library()
                if c.coroutine is ENTRY1_COROUTINE and not c.task.done()
            ]
            for created in pending_closes:
                created.task.cancel()
            try:
                await asyncio.wait_for(runner, 15)
                outcome["runner_outcome"] = "returned"
            except BaseException as exc:  # record only
                outcome["runner_outcome"] = type(exc).__name__
            await recorder.settle()
    finally:
        gate["armed"] = False
        event.remove(engine.sync_engine, "invalidate", invalidations)
        monkeypatch.setattr(AsyncAdapt_asyncpg_connection, "rollback", original)
    driver = holder.get("driver")
    driver_closed = driver.is_closed() if driver is not None else None
    record_evidence(
        "EP-A3/checkin_terminate",
        cancelled_close_tasks=[c.evidence() for c in pending_closes],
        invalidate_events_for_connection=len(invalidations.for_dbapi(holder.get("dbapi"))),
        tasks_after_cancel=[c.evidence() for c in recorder.library() if c.seq > cancel_seq],
        checked_out_after=engine.sync_engine.pool.checkedout(),
        driver_closed=driver_closed,
        **outcome,
    )
    if driver is not None and not driver.is_closed():
        driver.terminate()


def _record_in_pool(pool: Any, record: Any) -> bool | None:
    """Whether ``record`` is idle in the async queue pool (``None`` if not inspectable)."""
    try:
        idle = list(pool._pool._queue._queue)
    except AttributeError:
        return None
    return any(entry is record for entry in idle)


class PoolLifecycle:
    """Test-local: pool events for one DBAPI connection, in order (A3d)."""

    NAMES = ("checkin", "reset", "close", "invalidate", "soft_invalidate", "detach")

    def __init__(self) -> None:
        self.target: Any = None
        self.seen: list[dict[str, Any]] = []
        self._listeners: list[tuple[Any, str, Callable[..., None]]] = []

    def _add(self, name: str, dbapi: Any) -> None:
        if self.target is not None and dbapi is self.target:
            self.seen.append({"seq": next(SEQ), "event": name})

    def attach(self, sync_engine: Any) -> None:
        def checkin(dbapi: Any, record: Any) -> None:
            self._add("checkin", dbapi)

        def reset(dbapi: Any, record: Any, reset_state: Any) -> None:
            self._add("reset", dbapi)

        def close(dbapi: Any, record: Any) -> None:
            self._add("close", dbapi)

        def invalidate(dbapi: Any, record: Any, exception: Any) -> None:
            self._add("invalidate", dbapi)

        def soft_invalidate(dbapi: Any, record: Any, exception: Any) -> None:
            self._add("soft_invalidate", dbapi)

        def detach(dbapi: Any, record: Any) -> None:
            self._add("detach", dbapi)

        for name, fn in zip(
            self.NAMES, (checkin, reset, close, invalidate, soft_invalidate, detach), strict=True
        ):
            event.listen(sync_engine, name, fn)
            self._listeners.append((sync_engine, name, fn))

    def detach_all(self) -> None:
        for target, name, fn in self._listeners:
            with contextlib.suppress(Exception):
                event.remove(target, name, fn)
        self._listeners.clear()


def _record_state(pool: Any, record: Any, dbapi: Any, driver: Any) -> dict[str, Any]:
    return {
        "record_holds_this_dbapi": record.dbapi_connection is dbapi,
        "record_soft_invalidated": bool(getattr(record, "_soft_invalidate_time", 0)),
        "record_idle_in_pool": _record_in_pool(pool, record),
        "checked_out": pool.checkedout(),
        "driver_closed": driver.is_closed(),
        "driver_in_transaction": None if driver.is_closed() else driver.is_in_transaction(),
    }


async def test_a3_raising_invalidate_listener(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    """Record only: does a raising ``invalidate`` listener skip the terminate?

    Cleanup never terminates a connection that is idle in the pool: the lifecycle is recorded
    first, and a pooled connection is left to the engine's own ``dispose``, whose pool log
    output is captured. Only a connection outside the pool with an open driver is terminated.
    """
    gate = {"armed": True, "fired": 0}

    def raising(dbapi_connection: Any, connection_record: Any, exception: Any) -> None:
        if gate["armed"]:
            gate["armed"] = False
            gate["fired"] += 1
            raise EpInvalidateListenerError("ep raising invalidate listener")

    pool = engine.sync_engine.pool
    lifecycle = PoolLifecycle()
    lifecycle.attach(engine.sync_engine)
    event.listen(engine.sync_engine, "invalidate", raising)
    driver: Any = None
    dbapi: Any = None
    record: Any = None
    outcome: dict[str, Any] = {}
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            fairy = await conn.get_raw_connection()
            driver = fairy.driver_connection
            dbapi = fairy.dbapi_connection
            record = fairy._connection_record
            lifecycle.target = dbapi
            try:
                await conn.invalidate()
                outcome["invalidate_outcome"] = "returned"
            except Exception as exc:
                outcome["invalidate_outcome"] = type(exc).__name__
            outcome["connection_invalidated"] = conn.invalidated
            outcome["state_after_invalidate"] = _record_state(pool, record, dbapi, driver)
        outcome["state_after_close"] = _record_state(pool, record, dbapi, driver)
    finally:
        event.remove(engine.sync_engine, "invalidate", raising)
    after_close = outcome.get("state_after_close")
    if after_close is not None and after_close["record_idle_in_pool"]:
        cleanup = "pooled: left to engine.dispose()"
    elif driver is not None and not driver.is_closed():
        cleanup = "outside pool with open driver: terminated"
        driver.terminate()
    else:
        cleanup = "nothing to clean"
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="sqlalchemy.pool"):
        await engine.dispose()
    lifecycle.detach_all()
    pool_log = [
        {
            "level": r.levelname,
            "message": r.getMessage(),
            "exception": type(r.exc_info[1]).__name__ if r.exc_info and r.exc_info[1] else None,
        }
        for r in caplog.records
        if r.name.startswith("sqlalchemy.pool") and r.levelno >= logging.WARNING
    ]
    record_evidence(
        "EP-A3/raising_listener",
        listener_fired=gate["fired"],
        cleanup=cleanup,
        pool_events_for_connection=lifecycle.seen,
        driver_closed_after_dispose=driver.is_closed() if driver is not None else None,
        pool_warnings_and_errors_during_dispose=pool_log,
        **outcome,
    )


# --- A4: events after invalidation ------------------------------------------------------------


async def test_a4_inert_rollbacks_after_invalidation(
    live_settings: Settings, admin_db: AsyncEngine
) -> None:
    events = EventRecorder()
    recorder = TaskRecorder()
    async with recorded_engine(live_settings) as (disposable, statements):
        events.attach(disposable.sync_engine)
        try:
            async with disposable.connect() as conn:
                transaction = await conn.begin()
                await conn.execute(text("SELECT 1"))
                nested = await conn.begin_nested()
                await conn.execute(text("SELECT 2"))
                pid = (await conn.get_raw_connection()).driver_connection.get_server_pid()
                pids_before = await _worker_backend_pids(admin_db)
                sent_before = len(statements.sent(pid))
                invalidated_at = next(SEQ)
                await conn.invalidate()
                await nested.rollback()
                await transaction.rollback()
            checked_out = disposable.sync_engine.pool.checkedout()
            pids_after = await _worker_backend_pids(admin_db)
            sent_after = statements.sent(pid)[sent_before:]
        finally:
            events.detach()
    after = [o for o in events.snapshot() if o.seq > invalidated_at]
    rollbacks = [o for o in after if o.event in ("rollback_savepoint", "rollback")]
    new_backends = sorted(pids_after - pids_before)
    record_evidence(
        "EP-A4/inert_rollbacks",
        events_after_invalidation=[o.evidence(recorder) for o in after],
        sent_after_invalidation=sent_after,
        new_worker_backends=new_backends,
        checked_out_after_close=checked_out,
    )
    names = [o.event for o in rollbacks]
    assert "rollback_savepoint" in names and "rollback" in names, names
    assert all(o.invalidated for o in rollbacks)
    assert sent_after == []
    assert new_backends == []
    assert checked_out == 0


async def test_a4_commit_after_invalidation(live_settings: Settings, admin_db: AsyncEngine) -> None:
    events = EventRecorder()
    recorder = TaskRecorder()
    async with recorded_engine(live_settings) as (disposable, statements):
        events.attach(disposable.sync_engine)
        try:
            async with disposable.connect() as conn:
                transaction = await conn.begin()
                await conn.execute(text("SELECT 1"))
                pid = (await conn.get_raw_connection()).driver_connection.get_server_pid()
                pids_before = await _worker_backend_pids(admin_db)
                sent_before = len(statements.sent(pid))
                invalidated_at = next(SEQ)
                await conn.invalidate()
                try:
                    await transaction.commit()
                    commit_outcome = "returned"
                except Exception as exc:
                    commit_outcome = type(exc).__name__
                try:
                    await transaction.rollback()
                    rollback_outcome = "returned"
                except Exception as exc:
                    rollback_outcome = type(exc).__name__
            pids_after = await _worker_backend_pids(admin_db)
            sent_after = statements.sent(pid)[sent_before:]
        finally:
            events.detach()
    after = [o for o in events.snapshot() if o.seq > invalidated_at]
    commits = [o for o in after if o.event == "commit"]
    new_backends = sorted(pids_after - pids_before)
    record_evidence(
        "EP-A4/commit",
        events_after_invalidation=[o.evidence(recorder) for o in after],
        commit_outcome=commit_outcome,
        rollback_outcome=rollback_outcome,
        sent_after_invalidation=sent_after,
        new_worker_backends=new_backends,
    )
    assert commits and commits[0].invalidated
    assert commit_outcome != "returned"
    assert sent_after == []
    assert new_backends == []


# --- A8: trusted paths (record only) ----------------------------------------------------------


@dataclass
class MarkerScope:
    start: int = 0
    end: int = 0
    alive_at_reset: list[Created] = field(default_factory=list)


@contextlib.asynccontextmanager
async def runtime_marker(recorder: TaskRecorder, scope: MarkerScope) -> AsyncIterator[None]:
    """Sets the test-local stand-in marker for the duration of the block."""
    token = EP_RUNTIME_MARKER.set(MARKER_VALUE)
    scope.start = next(SEQ)
    try:
        yield
    finally:
        scope.end = next(SEQ)
        scope.alive_at_reset = [
            c
            for c in recorder.snapshot()
            if scope.start < c.seq < scope.end
            and c.runtime_marker == MARKER_VALUE
            and not c.task.done()
        ]
        EP_RUNTIME_MARKER.reset(token)


def _a8_record(
    scenario: str,
    recorder: TaskRecorder,
    events: EventRecorder,
    scope: MarkerScope | None,
    **extra: Any,
) -> None:
    created = recorder.snapshot()
    observed = events.snapshot()
    if scope is not None and scope.end:
        later_marked = [
            c for c in created if c.seq > scope.end and c.runtime_marker == MARKER_VALUE
        ]
        marker = {
            "marker_set": True,
            "scope": [scope.start, scope.end],
            "marker_propagation_beyond_scope": bool(scope.alive_at_reset),
            "marked_tasks_alive_at_reset": [c.evidence() for c in scope.alive_at_reset],
            "marked_tasks_created_after_reset": [c.evidence() for c in later_marked],
            "events_after_reset_with_marker": [
                o.evidence(recorder)
                for o in observed
                if o.seq > scope.end
                and MARKER_VALUE in (o.runtime_marker_in_listener, o.runtime_marker_in_task)
            ],
        }
    else:
        marker = {"marker_set": False}
    record_evidence(
        f"EP-A8/{scenario}",
        stand_in_note=(
            "EP_RUNTIME_MARKER and EP_HANDLER_CONTEXT are test-local stand-ins; "
            "A8 does not validate the production shutdown-marker lifecycle"
        ),
        tasks=[c.evidence() for c in created],
        events=[o.evidence(recorder) for o in observed],
        **marker,
        **extra,
    )


@pytest.mark.parametrize("scenario", ["verify_direct", "invalidate_cleanup", "dispose_direct"])
async def test_a8_trusted_path_tasks(scenario: str, live_settings: Settings) -> None:
    fresh = create_worker_engine(live_settings)
    events = EventRecorder()
    events.attach(fresh.sync_engine)
    recorder = TaskRecorder()
    scope = MarkerScope()
    try:
        with recorder.installed():
            if scenario == "verify_direct":
                async with runtime_marker(recorder, scope):
                    await verify_worker_database(fresh, live_settings)
            elif scenario == "invalidate_cleanup":
                await verify_worker_database(fresh, live_settings)
                async with runtime_marker(recorder, scope), fresh.connect() as conn:
                    await conn.execute(text("SELECT 1"))
                    await conn.invalidate()
            else:
                await verify_worker_database(fresh, live_settings)
                async with runtime_marker(recorder, scope):
                    await fresh.dispose()
            await recorder.settle()
    finally:
        events.detach()
        await fresh.dispose()
    _a8_record(scenario, recorder, events, scope)


class FactoryInstaller(Middleware):
    """Test-local: installs the recording task factory on Dramatiq's loop before boot."""

    def __init__(self, recorder: TaskRecorder) -> None:
        self.recorder = recorder
        self.installed = False

    def before_worker_boot(self, broker: Broker, worker: Worker) -> None:
        thread = get_event_loop_thread()
        assert thread is not None
        loop = thread.loop
        done = threading.Event()

        def install() -> None:
            assert loop.get_task_factory() is None
            loop.set_task_factory(self.recorder)
            done.set()

        loop.call_soon_threadsafe(install)
        self.installed = done.wait(WAIT_SECONDS)


@pytest.mark.parametrize("scenario", ["runtime_boot", "runtime_shutdown"])
def test_a8_trusted_path_tasks_runtime(scenario: str, live_settings: Settings) -> None:
    recorder = TaskRecorder()
    events = EventRecorder()
    scope = MarkerScope()
    created_engines: list[AsyncEngine] = []

    def factory(settings: Settings) -> AsyncEngine:
        created = create_worker_engine(settings)
        events.attach(created.sync_engine)
        created_engines.append(created)
        return created

    async def verify(created: AsyncEngine, settings: Settings) -> None:
        if scenario == "runtime_boot":
            async with runtime_marker(recorder, scope):
                await verify_worker_database(created, settings)
        else:
            await verify_worker_database(created, settings)

    broker = StubBroker(middleware=task_broker_middleware())
    database = install_worker_database(
        broker, WorkerDatabase(live_settings, engine_factory=factory, verify=verify)
    )
    installer = FactoryInstaller(recorder)
    broker.add_middleware(installer, after=AsyncIO)
    order = [type(m).__name__ for m in broker.middleware]
    boot_end = 0
    try:
        with running_worker(broker):
            boot_end = next(SEQ)
        time.sleep(0.1)
    finally:
        events.detach()
        broker.close()
    created = recorder.snapshot()
    observed = events.snapshot()
    if scenario == "runtime_boot":
        phase_tasks = [c for c in created if c.seq < boot_end]
        phase_events = [o for o in observed if o.seq < boot_end]
    else:
        phase_tasks = [c for c in created if c.seq > boot_end]
        phase_events = [o for o in observed if o.seq > boot_end]
    phase_recorder = TaskRecorder()
    phase_recorder.created = phase_tasks
    phase_events_recorder = EventRecorder()
    phase_events_recorder.observed = phase_events
    _a8_record(
        scenario,
        phase_recorder,
        phase_events_recorder,
        scope if scenario == "runtime_boot" else None,
        middleware_order=order,
        factory_installed=installer.installed,
        database_state=database.state.value,
        engines_created=len(created_engines),
        runtime_shutdown_limitation=(
            "no marker is set during shutdown: setting one would require modifying or "
            "instrumenting production disposal code"
            if scenario == "runtime_shutdown"
            else None
        ),
    )


# --- A9: close-time events of a handler-owned connection (record only) ------------------------


@pytest.mark.parametrize("scenario", ["normal_close", "close_after_cancellation", "close_in_begin"])
async def test_a9_close_time_tasks(
    scenario: str, engine: AsyncEngine, admin_db: AsyncEngine
) -> None:
    events = EventRecorder()
    events.attach(engine.sync_engine)
    recorder = TaskRecorder()
    state: dict[str, Any] = {"owner": None, "sync": None, "closing_seq": None}
    handler_value = f"ep-handler-{scenario}"

    async def handler() -> None:
        EP_HANDLER_CONTEXT.set(handler_value)
        async with EpHandlerConnection(engine) as conn:
            state["owner"] = asyncio.current_task()
            state["sync"] = conn.sync_connection
            if scenario == "close_in_begin":
                async with conn.begin():
                    await conn.execute(text("SELECT 1 AS ep_a9"))
                    state["closing_seq"] = next(SEQ)
            else:
                statement = SLEEP_SQL if scenario == "close_after_cancellation" else "SELECT 1"
                try:
                    await conn.execute(text(statement))
                finally:
                    state["closing_seq"] = next(SEQ)

    outcome = "returned"
    try:
        with recorder.installed():
            task = asyncio.create_task(handler())
            if scenario == "close_after_cancellation":
                assert await _wait_until_running(admin_db), "the query never started"
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                outcome = "CancelledError"
            await recorder.settle()
    finally:
        events.detach()
    owner = state["owner"]
    close_events = [
        o
        for o in events.snapshot()
        if o.conn is state["sync"]
        and state["closing_seq"] is not None
        and o.seq > state["closing_seq"]
    ]
    rows = []
    for observed in close_events:
        row = observed.evidence(recorder)
        row["emitted_by_owner_task"] = observed.task is owner
        row["a3_owner_rule_holds"] = observed.task is owner
        rows.append(row)
    record_evidence(
        f"EP-A9/{scenario}",
        record_only_note=(
            "a3_owner_rule_holds evaluates the frozen §A3 rule literally for the record; "
            "it authorizes nothing and changes no allowlist"
        ),
        handler_outcome=outcome,
        owner_task=describe_task(owner, recorder),
        closing_seq=state["closing_seq"],
        close_time_events=rows,
        any_a3_owner_rule_violation=any(not r["a3_owner_rule_holds"] for r in rows),
        tasks_after_closing=[
            c.evidence()
            for c in recorder.library()
            if state["closing_seq"] is not None and c.seq > state["closing_seq"]
        ],
        handler_inherited_aexit=EpHandlerConnection.__aexit__ is AsyncConnection.__aexit__,
        handler_inherited_close=EpHandlerConnection.close is AsyncConnection.close,
    )
