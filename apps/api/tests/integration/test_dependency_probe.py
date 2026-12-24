"""Stage 1e.1 gate G: dependency probe (ADR-008 Amendment 1, item 2; Stage 1e plan rev. 15 final).

This module establishes, by experiment, what the installed libraries actually do before the
worker runtime is built on assumptions about them. It changes nothing: it connects as
``larkova_app`` to ``<POSTGRES_DB>_test`` and runs only ``SELECT 1``/``SELECT 2`` and
``pg_sleep``.

Every task created on the probed loops is recorded by a recording task factory that applies
the frozen creator rule: the creator is the first frame above ``create_task`` whose file is
outside the standard-library ``asyncio`` package. Each record (coroutine and creator code
object, qualified name, file, line and the complete non-``asyncio`` stack) is printed as one
``PROBE {json}`` line, so the evidence is visible with ``pytest -s``.

Gate checks (owner decisions, 2026-11-20):

- **G1** (allowlist entry 1): the coroutine is ``AsyncConnection.close`` and, to be consistent
  with the frozen description, the creator is exactly the code object of
  ``sqlalchemy.ext.asyncio.engine.AsyncConnection.__aexit__``. Anything else, such as
  ``sqlalchemy.ext.asyncio.base._run_to_completion``, is a contradiction: the test fails and
  reports the observed creator. Nothing is substituted.
- **G2** (entry 2): ``asyncpg.connection.Connection._cancel`` created by
  ``Connection._cancel_current_command``.
- **G3** (entry 3): ``AsyncAdapt_asyncpg_connection._terminate_graceful_close`` created by
  ``sqlalchemy.connectors.asyncio.AsyncAdapt_terminate.terminate``.
- **G4**: those paths create no other tasks.
- **G5**: a handler's own ``asyncio.create_task(conn.close())`` has the handler as creator.
- **G6**: the other dependency facts the frozen design relies on (G6a-G6j below).

Status: Stage 1e.1 checkpoint CP-G. Test-only; no production code depends on it.
"""

import asyncio
import contextlib
import contextvars
import importlib.metadata
import inspect
import ipaddress
import json
import logging
import os
import platform
import sys
import sysconfig
import threading
import time
import warnings
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from types import CodeType, FrameType
from typing import Any

import asyncpg.connection
import dramatiq
import pytest
from dramatiq.asyncio import EventLoopThread
from dramatiq.brokers.stub import StubBroker
from sqlalchemy import event, text
from sqlalchemy.connectors.asyncio import AsyncAdapt_terminate
from sqlalchemy.dialects.postgresql.asyncpg import AsyncAdapt_asyncpg_connection
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.ext.asyncio import base as sqlalchemy_async_base

from app.core.config import Settings
from app.workers.database import WORKER_APPLICATION_NAME, create_worker_engine

# --- Expected identities (frozen rev. 15 allowlist; owner's G1 criterion) ----------------

ENTRY1_COROUTINE = AsyncConnection.close.__code__
ENTRY1_FROZEN_CREATOR = AsyncConnection.__aexit__.__code__
RUN_TO_COMPLETION = sqlalchemy_async_base._run_to_completion.__code__  # recorded, not adopted
ENTRY2_COROUTINE = asyncpg.connection.Connection._cancel.__code__
ENTRY2_CREATOR = asyncpg.connection.Connection._cancel_current_command.__code__
ENTRY3_COROUTINE = AsyncAdapt_asyncpg_connection._terminate_graceful_close.__code__
ENTRY3_CREATOR = AsyncAdapt_terminate.terminate.__code__
ALLOWLISTED_COROUTINES = {ENTRY1_COROUTINE, ENTRY2_COROUTINE, ENTRY3_COROUTINE}

SLEEP_SQL = "SELECT pg_sleep(30)"
SLEEP_FRAGMENT = "pg_sleep(30)"
RUNNING_WAIT_SECONDS = 10.0
LIBRARY_TASKS_WAIT_SECONDS = 10.0
MAX_STACK_FRAMES = 30

_ASYNCIO_DIR = os.path.normcase(os.path.realpath(os.path.dirname(asyncio.__file__)))
_THIS_FILE = os.path.normcase(os.path.realpath(__file__))

MARKER: contextvars.ContextVar[str] = contextvars.ContextVar("probe_marker")


# --- Evidence ---------------------------------------------------------------------------------


def emit(check: str, **values: Any) -> None:
    """Print one evidence line (visible with ``pytest -s``)."""
    print("PROBE " + json.dumps({"check": check, **values}, default=str, sort_keys=True))


def _short_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    for anchor in ("site-packages/", "/apps/api/", "/src/", "/app/"):
        if anchor in normalized:
            return normalized.split(anchor, 1)[1]
    return normalized


def describe(code: CodeType | None) -> dict[str, Any] | None:
    if code is None:
        return None
    return {
        "qualname": code.co_qualname,
        "file": _short_path(code.co_filename),
        "firstlineno": code.co_firstlineno,
        "id": hex(id(code)),
    }


def _in_asyncio(filename: str) -> bool:
    directory = os.path.normcase(os.path.realpath(os.path.dirname(filename)))
    return directory == _ASYNCIO_DIR


@dataclass
class Created:
    task: "asyncio.Task[Any]"
    coroutine: CodeType | None
    creator: CodeType | None
    creator_line: int | None
    stack: list[tuple[CodeType, int]]
    kwargs: list[str]
    has_parent: bool
    marker: str | None

    @property
    def by_test(self) -> bool:
        return self.creator is not None and (
            os.path.normcase(os.path.realpath(self.creator.co_filename)) == _THIS_FILE
        )

    def evidence(self) -> dict[str, Any]:
        return {
            "coroutine": describe(self.coroutine),
            "creator": describe(self.creator),
            "creator_line": self.creator_line,
            "stack": [{**(describe(code) or {}), "line": line} for code, line in self.stack],
            "factory_kwargs": self.kwargs,
            "has_parent_task": self.has_parent,
            "creating_context_marker": self.marker,
            "creator_is_frozen_entry1": self.creator is ENTRY1_FROZEN_CREATOR,
            "creator_is_run_to_completion": self.creator is RUN_TO_COMPLETION,
        }


class Recorder:
    """A recording task factory applying the frozen creator rule. Forwards kwargs unchanged."""

    def __init__(self) -> None:
        self.created: list[Created] = []

    def __call__(
        self, loop: asyncio.AbstractEventLoop, coro: Any, **kwargs: Any
    ) -> "asyncio.Task[Any]":
        stack: list[tuple[CodeType, int]] = []
        frame: FrameType | None = sys._getframe(1)
        while frame is not None and len(stack) < MAX_STACK_FRAMES:
            if not _in_asyncio(frame.f_code.co_filename):
                stack.append((frame.f_code, frame.f_lineno))
            frame = frame.f_back
        context = kwargs.get("context")
        marker = context.get(MARKER, None) if context is not None else MARKER.get(None)
        parent = asyncio.current_task(loop)
        task = asyncio.Task(coro, loop=loop, **kwargs)
        self.created.append(
            Created(
                task=task,
                coroutine=getattr(coro, "cr_code", None),
                creator=stack[0][0] if stack else None,
                creator_line=stack[0][1] if stack else None,
                stack=stack,
                kwargs=sorted(kwargs),
                has_parent=parent is not None,
                marker=marker,
            )
        )
        return task

    def library(self) -> list[Created]:
        """Tasks not created by this probe module's own code."""
        return [created for created in self.created if not created.by_test]

    @contextlib.contextmanager
    def installed(self) -> Iterator["Recorder"]:
        loop = asyncio.get_running_loop()
        assert loop.get_task_factory() is None, "probe needs a loop without a task factory"
        loop.set_task_factory(self)
        try:
            yield self
        finally:
            loop.set_task_factory(None)

    async def settle(self) -> None:
        """Wait until every recorded library task has finished (bounded)."""
        pending = [created.task for created in self.library() if not created.task.done()]
        if pending:
            await asyncio.wait(pending, timeout=LIBRARY_TASKS_WAIT_SECONDS)


# --- Fixtures ---------------------------------------------------------------------------------


@pytest.fixture
async def worker_engine(live_settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = create_worker_engine(live_settings)
    yield engine
    await engine.dispose()


async def _wait_until_running(admin_db: AsyncEngine) -> bool:
    query = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE application_name = :app AND state = 'active' AND query LIKE :fragment"
    )
    deadline = time.monotonic() + RUNNING_WAIT_SECONDS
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


def _emit_library_tasks(check: str, recorder: Recorder) -> None:
    for index, created in enumerate(recorder.library()):
        emit(check, task_index=index, **created.evidence())


def _assert_only_allowlisted_coroutines(check: str, recorder: Recorder) -> None:
    """G4: the probed paths create no library task outside the three allowlisted coroutines."""
    others = [
        created.evidence()
        for created in recorder.library()
        if created.coroutine not in ALLOWLISTED_COROUTINES
    ]
    emit(f"{check}/G4", unexpected_tasks=others)
    assert not others, f"G4: unexpected library tasks: {others}"


def _assert_markers(check: str, recorder: Recorder, expected: str) -> None:
    """G6c: library tasks are created in the handler's context (the ContextVar is visible)."""
    markers = [created.marker for created in recorder.library()]
    emit(f"{check}/G6c", expected=expected, markers=markers)
    assert markers and all(marker == expected for marker in markers), markers


# --- G0: runtime -----------------------------------------------------------------------------


def test_g0_runtime_and_dependency_versions() -> None:
    versions = {
        name: importlib.metadata.version(name)
        for name in ("sqlalchemy", "asyncpg", "dramatiq", "greenlet", "redis")
    }
    is_gil_enabled = getattr(sys, "_is_gil_enabled", None)
    emit(
        "G0",
        implementation=platform.python_implementation(),
        version=sys.version,
        executable=sys.executable,
        py_gil_disabled=sysconfig.get_config_var("Py_GIL_DISABLED"),
        gil_enabled=is_gil_enabled() if is_gil_enabled else "n/a (<3.13)",
        versions=versions,
        asyncio_dir=_short_path(_ASYNCIO_DIR),
        expected_codes={
            "entry1_coroutine": describe(ENTRY1_COROUTINE),
            "entry1_frozen_creator": describe(ENTRY1_FROZEN_CREATOR),
            "run_to_completion": describe(RUN_TO_COMPLETION),
            "entry2_coroutine": describe(ENTRY2_COROUTINE),
            "entry2_creator": describe(ENTRY2_CREATOR),
            "entry3_coroutine": describe(ENTRY3_COROUTINE),
            "entry3_creator": describe(ENTRY3_CREATOR),
        },
    )
    assert platform.python_implementation() == "CPython"
    assert sys.version_info[:2] in {(3, 12), (3, 13)}
    assert versions["sqlalchemy"] == "2.1.8"
    assert versions["asyncpg"] == "0.32.0"
    assert versions["dramatiq"] == "2.2.1"


# --- G1, G4, G6c: allowlist entry 1 (connection context-manager exit) ---------------------------


async def test_g1_entry1_creator_identity(worker_engine: AsyncEngine) -> None:
    MARKER.set("g1-handler")
    recorder = Recorder()
    with recorder.installed():
        async with worker_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        async with worker_engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
        await recorder.settle()
    _emit_library_tasks("G1", recorder)

    closes = [c for c in recorder.library() if c.coroutine is ENTRY1_COROUTINE]
    creators = sorted({(c.creator.co_qualname if c.creator else None) for c in closes}, key=str)
    emit(
        "G1/result",
        close_tasks=len(closes),
        observed_creators=creators,
        frozen_creator=describe(ENTRY1_FROZEN_CREATOR),
        consistent=bool(closes) and all(c.creator is ENTRY1_FROZEN_CREATOR for c in closes),
    )
    assert len(closes) == 2, f"expected one close task per context-manager exit, got {len(closes)}"
    _assert_only_allowlisted_coroutines("G1", recorder)
    _assert_markers("G1", recorder, "g1-handler")
    # The gate itself (owner criterion): the creator must be AsyncConnection.__aexit__.
    assert all(c.creator is ENTRY1_FROZEN_CREATOR for c in closes), (
        "G1 CONTRADICTION with the frozen rev. 15 description: observed creator(s) "
        f"{creators}, expected {ENTRY1_FROZEN_CREATOR.co_qualname}"
    )


# --- G2, G3, G4, G6c: cancellation and invalidation paths ------------------------------------


async def test_g2_g3_cancellation_and_terminate_creators(
    worker_engine: AsyncEngine, admin_db: AsyncEngine
) -> None:
    MARKER.set("g23-handler")
    recorder = Recorder()

    async def run_query() -> None:
        async with worker_engine.connect() as conn:
            await conn.execute(text(SLEEP_SQL))

    with recorder.installed():
        query_task = asyncio.create_task(run_query())
        assert await _wait_until_running(admin_db), "the probe query never started"
        query_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await query_task
        await recorder.settle()
    _emit_library_tasks("G2G3", recorder)

    cancels = [c for c in recorder.library() if c.coroutine is ENTRY2_COROUTINE]
    terminates = [c for c in recorder.library() if c.coroutine is ENTRY3_COROUTINE]
    emit(
        "G2/result",
        tasks=len(cancels),
        observed_creators=[c.creator.co_qualname if c.creator else None for c in cancels],
        consistent=bool(cancels) and all(c.creator is ENTRY2_CREATOR for c in cancels),
    )
    emit(
        "G3/result",
        tasks=len(terminates),
        observed_creators=[c.creator.co_qualname if c.creator else None for c in terminates],
        consistent=bool(terminates) and all(c.creator is ENTRY3_CREATOR for c in terminates),
    )
    _assert_only_allowlisted_coroutines("G2G3", recorder)
    _assert_markers("G2G3", recorder, "g23-handler")
    assert cancels, "G2: no asyncpg _cancel task was created"
    assert all(c.creator is ENTRY2_CREATOR for c in cancels), "G2 creator mismatch"
    assert terminates, "G3: no _terminate_graceful_close task was created"
    assert all(c.creator is ENTRY3_CREATOR for c in terminates), "G3 creator mismatch"


# --- G5: a handler-made close task is distinguishable ----------------------------------------


async def test_g5_handler_made_close_task_is_distinguishable(worker_engine: AsyncEngine) -> None:
    recorder = Recorder()
    with recorder.installed():
        async with worker_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            handler_task = asyncio.create_task(conn.close())
            await handler_task
        await recorder.settle()
    own = [c for c in recorder.created if c.task is handler_task]
    assert len(own) == 1
    emit("G5", **own[0].evidence())
    assert own[0].coroutine is ENTRY1_COROUTINE
    assert own[0].by_test, "the handler-made task's creator must be the handler's own frame"
    assert own[0].creator not in {ENTRY1_FROZEN_CREATOR, RUN_TO_COMPLETION}


# --- G6: other dependency facts the frozen design relies on ----------------------------------


def test_g6a_task_factory_call_signature() -> None:
    """One ``(loop, coro, **kwargs)`` factory preserves name and context on 3.12 and 3.13."""
    calls: list[list[str]] = []

    def factory(loop: asyncio.AbstractEventLoop, coro: Any, **kwargs: Any) -> "asyncio.Task[Any]":
        calls.append(sorted(kwargs))
        return asyncio.Task(coro, loop=loop, **kwargs)

    explicit = contextvars.copy_context()
    explicit.run(MARKER.set, "explicit")

    async def body() -> str | None:
        return MARKER.get(None)

    async def main() -> list[tuple[str, str | None]]:
        MARKER.set("creating")
        named = asyncio.get_running_loop().create_task(body(), name="named")
        with_context = asyncio.get_running_loop().create_task(
            body(), name="with-context", context=explicit
        )
        plain = asyncio.get_running_loop().create_task(body())
        return [(task.get_name(), await task) for task in (named, with_context, plain)]

    loop = asyncio.new_event_loop()
    try:
        loop.set_task_factory(factory)
        results = loop.run_until_complete(main())
    finally:
        loop.close()
    emit("G6a", factory_kwargs_per_call=calls, results=results)
    assert results[0] == ("named", "creating")
    assert results[1] == ("with-context", "explicit")
    assert results[2][1] == "creating"


async def test_g6b_current_task_through_greenlet_bridge(worker_engine: AsyncEngine) -> None:
    """``current_task()`` in ``before_cursor_execute`` is the task executing the statement."""
    seen: list[tuple[str, asyncio.Task[Any] | None]] = []

    def listener(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, executemany: bool
    ) -> None:
        seen.append((statement, asyncio.current_task()))

    event.listen(worker_engine.sync_engine, "before_cursor_execute", listener)
    try:
        async with worker_engine.connect() as conn:
            parent = asyncio.current_task()
            await conn.execute(text("SELECT 1 AS parent_statement"))

            async def child() -> asyncio.Task[Any] | None:
                await conn.execute(text("SELECT 2 AS child_statement"))
                return asyncio.current_task()

            child_task = await asyncio.create_task(child())
    finally:
        event.remove(worker_engine.sync_engine, "before_cursor_execute", listener)
    by_statement = {statement: task for statement, task in seen}
    parent_seen = by_statement.get("SELECT 1 AS parent_statement")
    child_seen = by_statement.get("SELECT 2 AS child_statement")
    emit(
        "G6b",
        parent_is_executing_task=parent_seen is parent,
        child_is_executing_task=child_seen is child_task,
        child_differs_from_parent=child_task is not parent,
    )
    assert parent_seen is parent
    assert child_seen is child_task and child_task is not parent


async def test_g6d_invalidate_swallows_terminate_failure(
    worker_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pool accounting is not proof of cleanup; only the driver's own state is."""

    def failing_terminate(self: Any) -> None:
        raise OSError("probe: dialect terminate fails")

    async with worker_engine.connect() as conn:
        raw = await conn.get_raw_connection()
        driver = raw.driver_connection
        with monkeypatch.context() as patch:
            patch.setattr(AsyncAdapt_asyncpg_connection, "terminate", failing_terminate)
            await conn.invalidate()  # must not raise: SQLAlchemy logs and swallows the failure
        checked_out = worker_engine.sync_engine.pool.checkedout()
        closed_after_invalidate = driver.is_closed()
    driver.terminate()
    closed_after_driver_terminate = driver.is_closed()
    emit(
        "G6d",
        invalidate_raised=False,
        checked_out_after_invalidate=checked_out,
        driver_closed_after_invalidate=closed_after_invalidate,
        driver_closed_after_driver_terminate=closed_after_driver_terminate,
    )
    assert checked_out == 0
    assert closed_after_invalidate is False
    assert closed_after_driver_terminate is True


async def test_g6e_wait_for_and_timeout_create_no_task() -> None:
    recorder = Recorder()
    with recorder.installed():
        await asyncio.wait_for(asyncio.sleep(0), timeout=1)
        async with asyncio.timeout(1):
            await asyncio.sleep(0)
    emit("G6e", tasks_created=[c.evidence() for c in recorder.created])
    assert recorder.created == []


def test_g6f_dramatiq_dispatch_root_code_object() -> None:
    """Dramatiq 2.2.1 creates each message's root task from its nested ``wrapped_coro``."""
    wrapped = [
        const
        for const in EventLoopThread.run_coroutine.__code__.co_consts
        if isinstance(const, CodeType) and const.co_name == "wrapped_coro"
    ]
    assert len(wrapped) == 1
    recorder = Recorder()
    loop_thread = EventLoopThread(logging.getLogger("dependency-probe"))
    loop_thread.start(timeout=1.0)
    try:
        installed = threading.Event()

        def install() -> None:
            loop_thread.loop.set_task_factory(recorder)
            installed.set()

        loop_thread.loop.call_soon_threadsafe(install)
        assert installed.wait(5)

        async def payload() -> int:
            return 42

        assert loop_thread.run_coroutine(payload()) == 42
        loop_thread.loop.call_soon_threadsafe(loop_thread.loop.set_task_factory, None)
    finally:
        loop_thread.stop()
        loop_thread.join(5)
    roots = [c for c in recorder.created if c.coroutine is wrapped[0]]
    emit(
        "G6f",
        wrapped_coro=describe(wrapped[0]),
        tasks=[c.evidence() for c in recorder.created],
        loop_closed=loop_thread.loop.is_closed(),
    )
    assert len(roots) == 1
    assert roots[0].has_parent is False


def test_g6g_dramatiq_accepts_marked_sync_wrapper() -> None:
    """A sync wrapper marked with ``markcoroutinefunction`` is run by Dramatiq as async."""

    async def body() -> str:
        return "ok"

    def wrapper() -> Any:
        return body()

    inspect.markcoroutinefunction(wrapper)
    broker = StubBroker(middleware=[])
    actor = dramatiq.actor(broker=broker, actor_name="probe-marked", queue_name="probe")(wrapper)
    emit(
        "G6g",
        iscoroutinefunction=inspect.iscoroutinefunction(wrapper),
        wrapped_by_async_to_sync=actor.fn is not wrapper
        and getattr(actor.fn, "__wrapped__", None) is wrapper,
    )
    assert inspect.iscoroutinefunction(wrapper)
    assert actor.fn is not wrapper and getattr(actor.fn, "__wrapped__", None) is wrapper


def test_g6h_shutdown_default_executor_timeout() -> None:
    signature = inspect.signature(asyncio.BaseEventLoop.shutdown_default_executor)
    assert "timeout" in signature.parameters
    before = set(threading.enumerate())
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(loop.run_in_executor(None, threading.get_ident))
        started = [t for t in threading.enumerate() if t not in before]
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            loop.run_until_complete(loop.shutdown_default_executor(timeout=2.0))
        alive_after = [t.name for t in started if t.is_alive()]
    finally:
        loop.close()
    emit(
        "G6h",
        executor_threads=[(t.name, t.daemon) for t in started],
        alive_after_shutdown=alive_after,
        warnings=[str(w.message) for w in caught],
    )
    assert started and alive_after == [] and not caught


def test_g6i_hostname_resolution_executor_thread(live_settings: Settings) -> None:
    """A hostname (not an IP literal) makes asyncpg resolve it in the loop's default executor."""
    host = live_settings.postgres_host
    try:
        ipaddress.ip_address(host)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False
    before = set(threading.enumerate())

    async def connect_once() -> None:
        engine = create_worker_engine(live_settings)
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        finally:
            await engine.dispose()

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(connect_once())
        new_non_daemon = [
            t for t in threading.enumerate() if t not in before and not t.daemon and t.is_alive()
        ]
    finally:
        loop.close()
    alive_right_after_close = [t.name for t in new_non_daemon if t.is_alive()]
    for thread in new_non_daemon:
        thread.join(2)
    emit(
        "G6i",
        host_is_ip_literal=is_ip_literal,
        new_non_daemon_threads=[t.name for t in new_non_daemon],
        alive_right_after_loop_close=alive_right_after_close,
        alive_after_2s_join=[t.name for t in new_non_daemon if t.is_alive()],
    )
    if is_ip_literal:
        assert new_non_daemon == []
    else:
        assert new_non_daemon and all(t.name.startswith("asyncio_") for t in new_non_daemon)


def test_g6j_closed_loop_refuses_create_task() -> None:
    calls: list[str] = []

    def factory(loop: asyncio.AbstractEventLoop, coro: Any, **kwargs: Any) -> "asyncio.Task[Any]":
        calls.append("called")
        return asyncio.Task(coro, loop=loop, **kwargs)

    async def noop() -> None:
        return None

    loop = asyncio.new_event_loop()
    loop.set_task_factory(factory)
    loop.close()
    coro = noop()
    tasks: list[asyncio.Task[None]] = []  # stays empty: create_task must raise first
    try:
        with pytest.raises(RuntimeError):
            tasks.append(loop.create_task(coro))
    finally:
        coro.close()
    emit("G6j", raised=True, factory_called=bool(calls))
    assert calls == [] and tasks == []
