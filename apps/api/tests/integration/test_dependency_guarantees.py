"""Stage 1e.1 permanent dependency guarantees against PostgreSQL (CP-P; ADR-008 Amendment 1).

Every engine here is a fresh, disposable ``create_worker_engine`` engine connected as
``larkova_app`` to ``<POSTGRES_DB>_test``; statements are ``SELECT``s and ``pg_sleep`` only.
Assertions encode design guarantees; observations are recorded through ``record_evidence``.

- **G1** (C2, unchanged): every close task on an ``AsyncConnection`` context-manager exit has the
  coroutine ``AsyncConnection.close``, the creator ``_run_to_completion`` and, as the creator's
  immediate caller outside ``asyncio``, ``AsyncConnection.__aexit__``; all by code identity.
  G1-N1/N2: a direct call of the helper and a same-named fake helper fail the C2 rule.
- **G2/G3/G4/G4-S/G5/G6b-d**: allowlist entries 2 and 3, no other tasks (including the
  supported connection operations), handler-made tasks, greenlet task identity, contexts and
  invalidation.
- **GU1**: a ``HandlerConnection``-like ``AsyncConnection`` subclass (test-local).
- **GU2**: ``stream_results`` is visible to ``before_cursor_execute``.
- **GU3**: ``Session.after_begin`` sees worker-engine connections; lifecycle of the listener.
- **GU4-i/GU6**: frame chains inside real SQLAlchemy greenlets.
- **GU5**: wrapper/root pairs of every statement and transaction event. The 11 pairs below are
  the owner-approved *hypothesis* (2026-11-20), not a production allowlist; a test-local
  reference classifier shows what a pair check would decide.
- **GU7**: engine-level capabilities reachable from a connection's public object graph
  (disposable engines only); evidence for the T1 threat model, not a guarantee.

Status: Stage 1e.1 checkpoint CP-P. Test-only; no production code depends on it.
"""

import asyncio
import contextlib
import contextvars
import importlib.metadata
import os
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from types import CodeType, FrameType
from typing import Any

import asyncpg.connection
import greenlet
import pytest
from sqlalchemy import event, text
from sqlalchemy.connectors.asyncio import AsyncAdapt_terminate
from sqlalchemy.dialects.postgresql.asyncpg import AsyncAdapt_asyncpg_connection
from sqlalchemy.engine import Connection, Engine, Transaction
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, AsyncTransaction
from sqlalchemy.ext.asyncio import base as sqlalchemy_async_base
from sqlalchemy.orm import Session
from sqlalchemy.util import concurrency as sqlalchemy_concurrency

from app.core.config import Settings
from app.workers.database import (
    WORKER_APPLICATION_NAME,
    create_worker_engine,
    verify_worker_database,
)
from tests.worker_support import record_evidence

# --- Identities -------------------------------------------------------------------------------

ENTRY1_COROUTINE = AsyncConnection.close.__code__
RUN_TO_COMPLETION = sqlalchemy_async_base._run_to_completion.__code__
ENTRY1_CALLER = AsyncConnection.__aexit__.__code__
ENTRY2_COROUTINE = asyncpg.connection.Connection._cancel.__code__
ENTRY2_CREATOR = asyncpg.connection.Connection._cancel_current_command.__code__
ENTRY3_COROUTINE = AsyncAdapt_asyncpg_connection._terminate_graceful_close.__code__
ENTRY3_CREATOR = AsyncAdapt_terminate.terminate.__code__
ALLOWLISTED_COROUTINES = {ENTRY1_COROUTINE, ENTRY2_COROUTINE, ENTRY3_COROUTINE}
GREENLET_SPAWN = sqlalchemy_concurrency.greenlet_spawn.__code__

# The owner-approved hypothesis: 11 (wrapper, root) pairs for handler-owned connections.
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
PAIR_SET = set(PAIRS.values())
ROOT_SET = {root for _, root in PAIRS.values()}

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
HANDLER = "handler"
_ASYNCIO_DIR = os.path.normcase(os.path.realpath(os.path.dirname(asyncio.__file__)))
_THIS_FILE = os.path.normcase(os.path.realpath(__file__))
MARKER: contextvars.ContextVar[str] = contextvars.ContextVar("dependency_guarantees_marker")


def describe(code: CodeType | None) -> dict[str, Any] | None:
    if code is None:
        return None
    return {"qualname": code.co_qualname, "firstlineno": code.co_firstlineno}


def _pair_name(pair: tuple[CodeType | None, CodeType | None]) -> str | None:
    return next((name for name, known in PAIRS.items() if known == pair), None)


class ProbeUnsupported(RuntimeError):
    """Raised by the test-local handler connection for unsupported operations."""


# Handler-owned sync connections, by object identity. ``Connection.info`` is not used as the
# marker: it belongs to the pooled DBAPI connection and survives checkouts (recorded in GU1).
_HANDLER_SYNC_CONNECTIONS: list[Connection] = []


def _is_handler(conn: Any) -> bool:
    return any(known is conn for known in _HANDLER_SYNC_CONNECTIONS)


@pytest.fixture(autouse=True)
def _reset_handler_registry() -> Iterator[None]:
    _HANDLER_SYNC_CONNECTIONS.clear()
    yield
    _HANDLER_SYNC_CONNECTIONS.clear()


class ProbeHandlerConnection(AsyncConnection):
    """Test-local stand-in for the planned ``HandlerConnection`` (U-1); not production code."""

    async def run_sync(self, *args: Any, **kwargs: Any) -> Any:
        raise ProbeUnsupported("run_sync")

    def stream(self, *args: Any, **kwargs: Any) -> Any:
        raise ProbeUnsupported("stream")

    def stream_scalars(self, *args: Any, **kwargs: Any) -> Any:
        raise ProbeUnsupported("stream_scalars")


# --- Task recording (creator rule) ------------------------------------------------------------


def _in_asyncio(filename: str) -> bool:
    return os.path.normcase(os.path.realpath(os.path.dirname(filename))) == _ASYNCIO_DIR


@dataclass
class Created:
    task: "asyncio.Task[Any]"
    coroutine: CodeType | None
    stack: list[CodeType]
    marker: str | None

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
            "coroutine": describe(self.coroutine),
            "creator": describe(self.creator),
            "creator_caller": describe(self.creator_caller),
            "marker": self.marker,
        }


class TaskRecorder:
    def __init__(self) -> None:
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
        marker = context.get(MARKER, None) if context is not None else MARKER.get(None)
        task = asyncio.Task(coro, loop=loop, **kwargs)
        self.created.append(Created(task, getattr(coro, "cr_code", None), stack, marker))
        return task

    def library(self) -> list[Created]:
        return [created for created in self.created if not created.by_test]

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


def _assert_only_allowlisted(scenario: str, recorder: TaskRecorder) -> None:
    unexpected = [
        c.evidence() for c in recorder.library() if c.coroutine not in ALLOWLISTED_COROUTINES
    ]
    record_evidence(f"{scenario}/G4", unexpected_tasks=unexpected)
    assert not unexpected, f"G4: unexpected library tasks: {unexpected}"


# --- Event recording (wrapper/root) -----------------------------------------------------------


@dataclass
class Observed:
    event: str
    statement: str | None
    owner: str | None
    bottom: CodeType | None
    wrapper: CodeType | None
    parent_top: CodeType | None
    child_chain: list[CodeType]
    has_parent: bool
    stream_results: Any
    server_side: Any
    task: "asyncio.Task[Any] | None"

    @property
    def pair(self) -> tuple[CodeType | None, CodeType | None]:
        return (self.wrapper, self.bottom)

    def root_only_accepts(self) -> bool:
        return self.bottom in ROOT_SET

    def pair_accepts(self) -> bool:
        return self.pair in PAIR_SET

    def evidence(self) -> dict[str, Any]:
        return {
            "event": self.event,
            "statement": self.statement,
            "owner": self.owner,
            "bottom": describe(self.bottom),
            "wrapper": describe(self.wrapper),
            "parent_top": describe(self.parent_top),
            "has_parent_greenlet": self.has_parent,
            "pair": _pair_name(self.pair),
            "root_only_accepts": self.root_only_accepts(),
            "pair_accepts": self.pair_accepts(),
            "stream_results": self.stream_results,
            "server_side_cursor": self.server_side,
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
    conn = kw.get("conn")
    context = kw.get("context")
    options = getattr(context, "execution_options", None) if context is not None else None
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return Observed(
        event=event_name,
        statement=kw.get("statement"),
        owner=HANDLER if conn is not None and _is_handler(conn) else None,
        bottom=chain[-1] if chain else None,
        wrapper=wrapper,
        parent_top=parent_top,
        child_chain=chain,
        has_parent=parent is not None,
        stream_results=options.get("stream_results") if options is not None else None,
        # Diagnostic only (private attribute, test evidence): did SQLAlchemy open a server cursor?
        server_side=getattr(context, "_is_server_side", None) if context is not None else None,
        task=task,
    )


class EventRecorder:
    """Listens to every connection event of one engine and records wrapper/root pairs."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.observed: list[Observed] = []
        self._listeners: list[tuple[str, Callable[..., None]]] = []

    def __enter__(self) -> "EventRecorder":
        for name in CONNECTION_EVENTS:

            def listener(_name: str = name, **kw: Any) -> None:
                self.observed.append(_observe(_name, kw))

            event.listen(self.engine.sync_engine, name, listener, named=True)
            self._listeners.append((name, listener))
        return self

    def __exit__(self, *exc: object) -> None:
        for name, listener in self._listeners:
            event.remove(self.engine.sync_engine, name, listener)
        self._listeners.clear()

    def mark(self) -> int:
        return len(self.observed)

    def since(self, mark: int) -> list[Observed]:
        return self.observed[mark:]


# --- Fixtures and helpers ---------------------------------------------------------------------


@pytest.fixture
async def engine(live_settings: Settings) -> AsyncIterator[AsyncEngine]:
    """A disposable worker engine, already booted (first connect done) like the runtime."""
    disposable = create_worker_engine(live_settings)
    await verify_worker_database(disposable, live_settings)
    yield disposable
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


@contextlib.asynccontextmanager
async def handler_connection(engine: AsyncEngine) -> AsyncIterator[ProbeHandlerConnection]:
    async with ProbeHandlerConnection(engine) as conn:
        _HANDLER_SYNC_CONNECTIONS.append(conn.sync_connection)
        yield conn


@contextlib.asynccontextmanager
async def handler_begin(engine: AsyncEngine) -> AsyncIterator[ProbeHandlerConnection]:
    """Mirrors the planned ``HandlerDatabase.begin()``: a connection inside a transaction."""
    async with handler_connection(engine) as conn, conn.begin():
        yield conn


class _Boom(Exception):
    pass


async def _supported_operations(engine: AsyncEngine) -> None:
    """Every connection operation the 1e.1 handler interface supports (G4-S / GU5-H)."""
    async with handler_connection(engine) as conn:
        await conn.execute(text("SELECT 1"))
        assert (await conn.execute(text("SELECT CAST(:x AS integer)"), {"x": 1})).scalar() == 1
        assert await conn.scalar(text("SELECT 1")) == 1
        assert (await conn.scalars(text("SELECT 1"))).all() == [1]
        await conn.exec_driver_sql("SELECT 1")
        await conn.commit()
        await conn.execute(text("SELECT 1"))
        await conn.rollback()
        async with conn.begin():
            await conn.execute(text("SELECT 1"))
            async with conn.begin_nested():
                await conn.execute(text("SELECT 1"))
            nested = await conn.begin_nested()
            await conn.execute(text("SELECT 1"))
            await nested.rollback()
        transaction = await conn.begin()
        await conn.execute(text("SELECT 1"))
        await transaction.commit()
        transaction = await conn.begin()
        await conn.execute(text("SELECT 1"))
        await transaction.rollback()
        transaction = await conn.begin()
        await transaction.close()
        with contextlib.suppress(_Boom):
            async with conn.begin():
                await conn.execute(text("SELECT 1"))
                raise _Boom
        await conn.execute(text("SELECT 1"))  # left open: closing the connection rolls it back
    async with handler_begin(engine) as conn:
        await conn.execute(text("SELECT 1"))


# --- G1 (C2), G1-N1, G1-N2 ----------------------------------------------------------------------


async def _run_to_completion(coro: Any) -> Any:
    """A fake with the real helper's name: C2 must reject it by identity (G1-N2)."""
    task = asyncio.create_task(coro)
    return await task


async def test_g1_c2_close_identity_on_every_exit_path(engine: AsyncEngine) -> None:
    MARKER.set("g1")
    recorder = TaskRecorder()
    with recorder.installed():
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        async with engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
        async with handler_connection(engine) as conn:
            await conn.execute(text("SELECT 1"))
        async with handler_begin(engine) as conn:
            await conn.execute(text("SELECT 1"))
        await recorder.settle()
    closes = [c for c in recorder.library() if c.coroutine is ENTRY1_COROUTINE]
    record_evidence("G1", closes=[c.evidence() for c in closes])
    assert len(closes) == 4  # connect, begin, handler connect, handler begin
    assert all(c.c2_holds() for c in closes), [c.evidence() for c in closes]
    _assert_only_allowlisted("G1", recorder)
    assert all(c.marker == "g1" for c in recorder.library())  # G6c


async def test_g1_n1_direct_helper_call_fails_c2(engine: AsyncEngine) -> None:
    recorder = TaskRecorder()
    with recorder.installed():
        async with engine.connect() as conn:
            await sqlalchemy_async_base._run_to_completion(conn.close())
        await recorder.settle()
    closes = [c for c in recorder.created if c.coroutine is ENTRY1_COROUTINE]
    this_test = test_g1_n1_direct_helper_call_fails_c2.__code__
    from_test = [
        c for c in closes if c.creator is RUN_TO_COMPLETION and c.creator_caller is this_test
    ]
    record_evidence("G1-N1", tasks=[c.evidence() for c in closes])
    assert len(from_test) == 1 and not from_test[0].c2_holds()


async def test_g1_n2_same_named_fake_helper_fails_c2(engine: AsyncEngine) -> None:
    assert _run_to_completion.__code__.co_qualname == RUN_TO_COMPLETION.co_qualname
    assert _run_to_completion.__code__ is not RUN_TO_COMPLETION
    recorder = TaskRecorder()
    with recorder.installed():
        async with engine.connect() as conn:
            await _run_to_completion(conn.close())
        await recorder.settle()
    fake = [c for c in recorder.created if c.creator is _run_to_completion.__code__]
    record_evidence("G1-N2", tasks=[c.evidence() for c in fake])
    assert len(fake) == 1 and fake[0].coroutine is ENTRY1_COROUTINE and not fake[0].c2_holds()


# --- G2, G3, G4, G6c --------------------------------------------------------------------------


async def test_g2_g3_cancellation_and_invalidation_tasks(
    engine: AsyncEngine, admin_db: AsyncEngine
) -> None:
    MARKER.set("g23")
    recorder = TaskRecorder()

    async def run_query() -> None:
        async with handler_connection(engine) as conn:
            await conn.execute(text(SLEEP_SQL))

    with recorder.installed():
        query = asyncio.create_task(run_query())
        assert await _wait_until_running(admin_db), "the query never started"
        query.cancel()
        with pytest.raises(asyncio.CancelledError):
            await query
        await recorder.settle()
    library = recorder.library()
    record_evidence("G2G3", tasks=[c.evidence() for c in library])
    cancels = [c for c in library if c.coroutine is ENTRY2_COROUTINE]
    terminates = [c for c in library if c.coroutine is ENTRY3_COROUTINE]
    closes = [c for c in library if c.coroutine is ENTRY1_COROUTINE]
    assert cancels and all(c.creator is ENTRY2_CREATOR for c in cancels)
    assert terminates and all(c.creator is ENTRY3_CREATOR for c in terminates)
    assert all(c.c2_holds() for c in closes)
    _assert_only_allowlisted("G2G3", recorder)
    assert all(c.marker == "g23" for c in library)  # G6c


async def test_g4_s_supported_operations_create_only_allowlisted_tasks(
    engine: AsyncEngine,
) -> None:
    MARKER.set("g4s")
    recorder = TaskRecorder()
    with recorder.installed():
        await _supported_operations(engine)
        await recorder.settle()
    closes = [c for c in recorder.library() if c.coroutine is ENTRY1_COROUTINE]
    record_evidence("G4-S", tasks=[c.evidence() for c in recorder.library()])
    _assert_only_allowlisted("G4-S", recorder)
    assert closes and all(c.c2_holds() for c in closes)


# --- G5, G6b, G6d -------------------------------------------------------------------------------


async def test_g5_handler_made_close_task_is_distinguishable(engine: AsyncEngine) -> None:
    recorder = TaskRecorder()
    with recorder.installed():
        async with engine.connect() as conn:
            own = asyncio.create_task(conn.close())
            await own
        await recorder.settle()
    mine = [c for c in recorder.created if c.task is own]
    assert len(mine) == 1 and mine[0].by_test and not mine[0].c2_holds()


async def test_g6b_current_task_through_the_greenlet_bridge(engine: AsyncEngine) -> None:
    seen: list[tuple[str, asyncio.Task[Any] | None]] = []

    def listener(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        seen.append((statement, asyncio.current_task()))

    event.listen(engine.sync_engine, "before_cursor_execute", listener)
    try:
        async with engine.connect() as conn:
            parent = asyncio.current_task()
            await conn.execute(text("SELECT 1 AS parent_statement"))

            async def child() -> asyncio.Task[Any] | None:
                await conn.execute(text("SELECT 2 AS child_statement"))
                return asyncio.current_task()

            child_task = await asyncio.create_task(child())
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", listener)
    by_statement = dict(seen)
    assert by_statement["SELECT 1 AS parent_statement"] is parent
    assert by_statement["SELECT 2 AS child_statement"] is child_task is not parent


async def test_g6d_invalidate_swallows_a_terminate_failure(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_terminate(self: Any) -> None:
        raise OSError("dialect terminate fails (test)")

    async with engine.connect() as conn:
        driver = (await conn.get_raw_connection()).driver_connection
        with monkeypatch.context() as patch:
            patch.setattr(AsyncAdapt_asyncpg_connection, "terminate", failing_terminate)
            await conn.invalidate()
        checked_out = engine.sync_engine.pool.checkedout()
        closed_after_invalidate = driver.is_closed()
    driver.terminate()
    assert checked_out == 0 and closed_after_invalidate is False and driver.is_closed()


# --- GU1: HandlerConnection-like subclass ----------------------------------------------------


async def test_gu1_handler_connection_subclass(engine: AsyncEngine) -> None:
    recorder = TaskRecorder()
    with recorder.installed():
        async with handler_connection(engine) as conn:
            assert type(conn) is ProbeHandlerConnection and isinstance(conn, AsyncConnection)
            assert conn.info is conn.sync_connection.info
            assert _is_handler(conn.sync_connection)
            conn.info["gu1_persistence_check"] = True
            assert await conn.scalar(text("SELECT 1")) == 1
            driver = (await conn.get_raw_connection()).driver_connection
            for unsupported in (
                lambda: conn.stream(text("SELECT 1")),
                lambda: conn.stream_scalars(text("SELECT 1")),
            ):
                with pytest.raises(ProbeUnsupported):
                    unsupported()
            called: list[bool] = []
            with pytest.raises(ProbeUnsupported):
                await conn.run_sync(lambda c: called.append(True))
            assert called == []
        returned_clean = not driver.is_closed() and not driver.is_in_transaction()
        async with handler_begin(engine) as conn:
            assert conn.in_transaction()
            assert await conn.scalar(text("SELECT 2")) == 2
            # Observation for the production ownership design: does ``info`` outlive a checkout?
            info_persisted = conn.info.get("gu1_persistence_check", False)
            same_driver = (await conn.get_raw_connection()).driver_connection is driver
        await recorder.settle()
    closes = [c for c in recorder.library() if c.coroutine is ENTRY1_COROUTINE]
    record_evidence(
        "GU1",
        closes=[c.evidence() for c in closes],
        inherited_aexit=ProbeHandlerConnection.__aexit__ is AsyncConnection.__aexit__,
        returned_clean=returned_clean,
        checked_out_after=engine.sync_engine.pool.checkedout(),
        info_persisted_into_next_checkout=info_persisted,
        next_checkout_reused_same_driver_connection=same_driver,
    )
    assert ProbeHandlerConnection.__aexit__ is AsyncConnection.__aexit__
    assert len(closes) == 2 and all(c.c2_holds() for c in closes)
    assert returned_clean and engine.sync_engine.pool.checkedout() == 0


# --- GU2: stream_results is visible to the statement listener -----------------------------------


async def test_gu2_stream_results_visible_in_before_cursor_execute(engine: AsyncEngine) -> None:
    with EventRecorder(engine) as events:
        async with engine.connect() as conn:
            mark = events.mark()
            async with conn.stream(text("SELECT 1 AS via_stream")) as result:
                await result.all()
            async with conn.stream_scalars(text("SELECT 1 AS via_stream_scalars")) as scalars:
                await scalars.all()
            # Statement-level options (connection-level ones would persist on the connection).
            # AsyncConnection.execute refuses server-side results after executing; that
            # refusal is recorded, the statement event has already fired.
            execute_errors: dict[str, str] = {}
            for label, statement, options in (
                (
                    "via_yield_per",
                    text("SELECT 1 AS via_yield_per").execution_options(yield_per=10),
                    None,
                ),
                ("via_option", text("SELECT 1 AS via_option"), {"stream_results": True}),
            ):
                try:
                    await conn.execute(statement, execution_options=options)
                    execute_errors[label] = "none"
                except Exception as error:
                    execute_errors[label] = type(error).__name__
            await conn.execute(text("SELECT 1 AS plain"))
            observed = [o for o in events.since(mark) if o.event == "before_cursor_execute"]
    flags = {o.statement: o.stream_results for o in observed}
    server_side = {o.statement: o.server_side for o in observed}
    record_evidence(
        "GU2", stream_results=flags, server_side_cursor=server_side, execute_errors=execute_errors
    )
    assert flags["SELECT 1 AS via_stream"] is True
    assert flags["SELECT 1 AS via_stream_scalars"] is True
    assert flags["SELECT 1 AS via_yield_per"] is True
    assert flags["SELECT 1 AS via_option"] is True
    assert not flags["SELECT 1 AS plain"]


# --- GU3: Session.after_begin -------------------------------------------------------------------


class ProbeRefusal(RuntimeError):
    pass


async def test_gu3_after_begin_sees_worker_connections_and_listener_lifecycle(
    engine: AsyncEngine, live_settings: Settings
) -> None:
    other = create_worker_engine(live_settings)
    seen: list[tuple[str, bool]] = []
    statements: list[str] = []

    def after_begin(session: Any, transaction: Any, connection: Connection) -> None:
        is_worker = connection.engine is engine.sync_engine
        seen.append((type(session).__name__, is_worker))
        if is_worker:
            raise ProbeRefusal("session on a worker connection")

    def count(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", count)
    event.listen(Session, "after_begin", after_begin)
    refusals: dict[str, str] = {}
    try:
        assert event.contains(Session, "after_begin", after_begin)
        async with engine.connect() as conn:
            for label, bind in (("bound_to_connection", conn), ("bound_to_engine", conn.engine)):
                session = AsyncSession(bind=bind)
                try:
                    await session.execute(text(f"SELECT 1 AS {label}"))
                    refusals[label] = "not refused"
                except ProbeRefusal:
                    refusals[label] = "refused"
                finally:
                    await session.close()

            def sync_session(sync_conn: Connection) -> None:
                Session(bind=sync_conn).execute(text("SELECT 1 AS sync_session"))

            try:
                await conn.run_sync(sync_session)
                refusals["sync_session_in_run_sync"] = "not refused"
            except ProbeRefusal:
                refusals["sync_session_in_run_sync"] = "refused"
        async with AsyncSession(bind=other) as other_session:
            other_result = (await other_session.execute(text("SELECT 7"))).scalar_one()
        event.listen(Session, "after_begin", after_begin)  # a second installation
        contains_after_double = event.contains(Session, "after_begin", after_begin)
    finally:
        removals = 0
        while event.contains(Session, "after_begin", after_begin) and removals < 5:
            event.remove(Session, "after_begin", after_begin)
            removals += 1
        event.remove(engine.sync_engine, "before_cursor_execute", count)
        await other.dispose()
    reached = [s for s in statements if "bound_to" in s or "sync_session" in s]
    record_evidence(
        "GU3",
        refusals=refusals,
        seen=seen,
        statements_reaching_cursor=reached,
        other_engine_result=other_result,
        contains_after_double_install=contains_after_double,
        removals_needed=removals,
    )
    assert refusals == {
        "bound_to_connection": "refused",
        "bound_to_engine": "refused",
        "sync_session_in_run_sync": "refused",
    }
    assert reached == []
    assert other_result == 7
    assert any(not is_worker for _, is_worker in seen)  # the other engine's session was seen
    assert not event.contains(Session, "after_begin", after_begin)


# --- GU4-i and GU6: frame chains inside SQLAlchemy greenlets ------------------------------------


async def test_gu4_gu6_frames_inside_sqlalchemy_greenlets(engine: AsyncEngine) -> None:
    with EventRecorder(engine) as events:
        async with handler_connection(engine) as conn:
            mark = events.mark()
            await conn.execute(text("SELECT 1 AS gu6_wrapper"))
            through_wrapper = [
                o for o in events.since(mark) if o.statement == "SELECT 1 AS gu6_wrapper"
            ]
            mark = events.mark()
            await sqlalchemy_concurrency.greenlet_spawn(
                Connection.execute, conn.sync_connection, text("SELECT 1 AS gu6_direct")
            )
            direct = [o for o in events.since(mark) if o.statement == "SELECT 1 AS gu6_direct"]
    record_evidence(
        "GU4-i/GU6",
        greenlet_version=importlib.metadata.version("greenlet"),
        through_wrapper=[o.evidence() for o in through_wrapper],
        direct=[o.evidence() for o in direct],
        child_chain_through_wrapper=[describe(c) for c in through_wrapper[0].child_chain],
    )
    assert len(through_wrapper) == 1 and len(direct) == 1
    wrapped, spawned = through_wrapper[0], direct[0]
    # GU4-i: the child chain ends at the sync root; no awaiting-side frame leaks into it.
    assert wrapped.bottom is Connection.execute.__code__
    assert GREENLET_SPAWN not in wrapped.child_chain
    assert AsyncConnection.execute.__code__ not in wrapped.child_chain
    # GU6: the suspended parent is greenlet_spawn; its awaiting frame is the wrapper.
    assert wrapped.has_parent and wrapped.parent_top is GREENLET_SPAWN
    assert wrapped.wrapper is AsyncConnection.execute.__code__
    assert spawned.parent_top is GREENLET_SPAWN
    assert spawned.wrapper is test_gu4_gu6_frames_inside_sqlalchemy_greenlets.__code__


# --- GU5: wrapper/root pairs --------------------------------------------------------------------


async def test_gu5_h_supported_operations_use_only_the_hypothesised_pairs(
    engine: AsyncEngine,
) -> None:
    with EventRecorder(engine) as events:
        await _supported_operations(engine)
    handler_events = [o for o in events.observed if o.owner == HANDLER]
    other_events = [o for o in events.observed if o.owner != HANDLER]
    observed_pairs = sorted({_pair_name(o.pair) or "UNEXPECTED" for o in handler_events})
    unexpected = [o.evidence() for o in handler_events if not o.pair_accepts()]
    record_evidence(
        "GU5-H",
        observed_pairs=observed_pairs,
        unexpected=unexpected,
        events=[o.evidence() for o in handler_events],
        events_without_handler_owner=[o.evidence() for o in other_events],
    )
    assert handler_events
    assert unexpected == [], unexpected
    assert other_events == []


async def test_gu5_r_trusted_runtime_paths_are_recorded(live_settings: Settings) -> None:
    fresh = create_worker_engine(live_settings)
    with EventRecorder(fresh) as events:
        boot = events.mark()
        await verify_worker_database(fresh, live_settings)
        boot_events = events.since(boot)
        cleanup = events.mark()
        async with fresh.connect() as conn:
            await conn.execute(text("SELECT 1"))
            await conn.invalidate()
        cleanup_events = events.since(cleanup)
        disposal = events.mark()
        await fresh.dispose()
        disposal_events = events.since(disposal)
    record_evidence(
        "GU5-R",
        boot=[o.evidence() for o in boot_events],
        cleanup_invalidate=[o.evidence() for o in cleanup_events],
        disposal=[o.evidence() for o in disposal_events],
    )
    assert boot_events  # recorded, not judged against the pairs (trusted runtime path)


async def test_gu5_d_direct_invocations_and_rejected_roots(
    engine: AsyncEngine, live_settings: Settings
) -> None:
    results: dict[str, Any] = {}
    with EventRecorder(engine) as events:
        async with handler_connection(engine) as conn:
            sync_conn = conn.sync_connection
            # D1: connections outside the handler lifecycle.
            mark = events.mark()
            checked_out_before = engine.sync_engine.pool.checkedout()
            extra = await conn.engine.connect()
            checked_out_with_extra = engine.sync_engine.pool.checkedout()
            await extra.execute(text("SELECT 1 AS d1_unowned"))
            await extra.close()
            raw = await sqlalchemy_concurrency.greenlet_spawn(Engine.connect, conn.sync_engine)
            await sqlalchemy_concurrency.greenlet_spawn(raw.close)
            results["D1"] = {
                "extra_type": type(extra).__name__,
                "checked_out_delta": checked_out_with_extra - checked_out_before,
                "events": [o.evidence() for o in events.since(mark)],
            }
            # D4 and D5: allowlisted roots invoked directly.
            mark = events.mark()
            await sqlalchemy_concurrency.greenlet_spawn(Connection.begin, sync_conn)
            await sqlalchemy_concurrency.greenlet_spawn(
                Connection.execute, sync_conn, text("SELECT 1 AS d5_direct_execute")
            )
            await sqlalchemy_concurrency.greenlet_spawn(Connection.commit, sync_conn)
            d45 = [o for o in events.since(mark) if o.owner == HANDLER]
            results["D4/D5"] = [o.evidence() for o in d45]

            # Arbitrary roots: run_sync (bound on a base connection, unbound on the subclass),
            # direct greenlet_spawn of a handler function, a helper chain, a lambda, stream().
            def helper(c: Connection) -> None:
                c.execute(text("SELECT 1 AS via_helper"))

            def handler_fn(c: Connection) -> None:
                c.execute(text("SELECT 1 AS via_handler_fn"))

            def handler_calls_helper(c: Connection) -> None:
                helper(c)

            mark = events.mark()
            await AsyncConnection.run_sync(conn, handler_fn)
            await sqlalchemy_concurrency.greenlet_spawn(handler_fn, sync_conn)
            await AsyncConnection.run_sync(conn, handler_calls_helper)
            await AsyncConnection.run_sync(
                conn, lambda c: c.execute(text("SELECT 1 AS via_lambda"))
            )
            async with AsyncConnection.stream(conn, text("SELECT 1 AS via_stream")) as streamed:
                await streamed.all()
            arbitrary = [o for o in events.since(mark) if o.owner == HANDLER]
            results["arbitrary"] = [o.evidence() for o in arbitrary]
        async with engine.connect() as base:
            mark = events.mark()
            await base.run_sync(handler_fn)
            bound = events.since(mark)
            results["bound_run_sync"] = [o.evidence() for o in bound]
            # D2: invalidate invoked directly on a separate connection.
            mark = events.mark()
            await sqlalchemy_concurrency.greenlet_spawn(Connection.invalidate, base.sync_connection)
            results["D2"] = {
                "invalidated": base.invalidated,
                "events": [o.evidence() for o in events.since(mark)],
            }
    # D3: dispose invoked from a connection of a second disposable engine.
    second = create_worker_engine(live_settings)
    try:
        async with second.connect() as warm:
            await warm.execute(text("SELECT 1"))
        pool_before = second.sync_engine.pool
        checked_in_before = pool_before.checkedin()
        async with second.connect() as held:
            await held.engine.dispose()
            pool_after = second.sync_engine.pool
            still_usable = (await held.scalar(text("SELECT 1"))) == 1
        results["D3"] = {
            "checked_in_before": checked_in_before,
            "pool_replaced": pool_after is not pool_before,
            "old_pool_checked_in_after": pool_before.checkedin(),
            "held_connection_still_usable": still_usable,
        }
    finally:
        await second.dispose()
    record_evidence("GU5-D", **results)
    # D4/D5: the root check alone accepts direct invocations; the pair check rejects them.
    assert d45 and all(o.root_only_accepts() for o in d45)
    assert not any(o.pair_accepts() for o in d45)
    # Arbitrary roots and stream(): every event is rejected by the pair check.
    assert arbitrary and not any(o.pair_accepts() for o in arbitrary)
    assert bound and not any(o.pair_accepts() for o in bound)
    statements = {o.statement for o in arbitrary if o.statement}
    assert {
        "SELECT 1 AS via_handler_fn",
        "SELECT 1 AS via_helper",
        "SELECT 1 AS via_lambda",
        "SELECT 1 AS via_stream",
    } <= statements


# --- GU7: capabilities reachable from the public object graph (disposable engine) ---------------


async def test_gu7_public_object_graph_capabilities(live_settings: Settings) -> None:
    disposable = create_worker_engine(live_settings)
    found: dict[str, Any] = {}
    fired: list[str] = []

    def probe_listener(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        fired.append(statement)

    try:
        async with disposable.connect() as conn:
            result = await conn.execute(text("SELECT 1 AS gu7"))
            found["engine_reachable"] = conn.engine is disposable
            found["sync_engine_reachable"] = conn.sync_engine is disposable.sync_engine
            found["sync_connection_type"] = type(conn.sync_connection).__name__
            found["result_context_connection"] = (
                result.context.root_connection is conn.sync_connection
            )
            found["result_context_engine"] = result.context.root_connection.engine is (
                disposable.sync_engine
            )
            found["pool_reachable"] = conn.sync_engine.pool is disposable.sync_engine.pool
            before = conn.sync_engine.pool.checkedout()
            unowned = await conn.engine.connect()
            found["unowned_connect_checked_out_delta"] = conn.sync_engine.pool.checkedout() - before
            await unowned.close()
            event.listen(conn.sync_engine, "before_cursor_execute", probe_listener)
            await conn.execute(text("SELECT 1 AS listener_on"))
            event.remove(conn.sync_engine, "before_cursor_execute", probe_listener)
            await conn.execute(text("SELECT 1 AS listener_removed"))
            found["listener_manipulation"] = fired == ["SELECT 1 AS listener_on"]
            pool_before = conn.sync_engine.pool
            await conn.engine.dispose()
            found["dispose_replaced_pool"] = conn.sync_engine.pool is not pool_before
    finally:
        with contextlib.suppress(Exception):
            event.remove(disposable.sync_engine, "before_cursor_execute", probe_listener)
        await disposable.dispose()
    record_evidence("GU7", **found)
    assert found["engine_reachable"] and found["sync_engine_reachable"]
    assert found["result_context_connection"] and found["result_context_engine"]
    assert found["pool_reachable"] and found["unowned_connect_checked_out_delta"] == 1
    assert found["listener_manipulation"] and found["dispose_replaced_pool"]
