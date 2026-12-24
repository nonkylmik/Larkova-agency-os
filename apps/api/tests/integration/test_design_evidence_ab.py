"""Stage 1e.1 design-evidence phase AE1-AE6 and BE1-BE5 (owner authorization 2026-12-07).

Record-only evidence for two design proposals that are **not approved**:

- Proposal A (refused-commit cleanup): AE1-AE6.
- Proposal B (close-time ownership): BE1-BE5.

Nothing here is a design change and no result approves one. Production code is used unchanged:
engines come from ``create_worker_engine`` and connect as ``larkova_app`` to
``<POSTGRES_DB>_test``. Written test data goes only to the session-scoped ``test_harness``
schema (``harness_schema`` fixture), with unique labels.

Test-local stand-ins (never production behaviour):

- ``Refuser``: a raising listener on one connection event, standing in for a refusal.
- ``OwnershipGuard``: a literal test-local reading of the frozen ownership rule
  (``current_task() is owner`` on the seven events), standing in for the frozen listener.
- ``InlineHandlerConnection``: closes inline in the calling task on ``__aexit__``, standing in
  for proposal P-B1.
- Patched adapter ``rollback`` and asyncpg ``Connection.close``: delays that create the
  cancellation windows. Every patch, listener and task factory is removed in ``finally`` or by
  ``monkeypatch``.
- ``HANDLER_CONTEXT`` (run2, BE2 only): a record-only context variable standing in for a
  handler's execution context, used to observe which tasks inherit it. Its attribution reading
  (``_be2_attribution``) is a literal test-local reading of ADR-008 §2 and is not evidence that
  production attribution is correct.

Assertions are limited to scenario preconditions (a cancellation window was actually reached).
Everything else is recorded, not judged.
"""

import asyncio
import contextlib
import contextvars
import itertools
import logging
import os
import sys
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from types import CodeType, FrameType
from typing import Any

import asyncpg.connection
import greenlet
import pytest
from sqlalchemy import bindparam, event, text
from sqlalchemy.connectors.asyncio import AsyncAdapt_terminate
from sqlalchemy.dialects.postgresql.asyncpg import AsyncAdapt_asyncpg_connection
from sqlalchemy.engine import Connection, Transaction
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncTransaction
from sqlalchemy.ext.asyncio import base as sqlalchemy_async_base
from sqlalchemy.util import concurrency as sqlalchemy_concurrency

from app.core.config import Settings
from app.workers.database import (
    WORKER_APPLICATION_NAME,
    create_worker_engine,
    verify_worker_database,
)
from tests.worker_support import BackendObserver, record_evidence

# --- Identities -------------------------------------------------------------------------------

ENTRY1_COROUTINE = AsyncConnection.close.__code__
RUN_TO_COMPLETION = sqlalchemy_async_base._run_to_completion.__code__
ENTRY1_CALLER = AsyncConnection.__aexit__.__code__
ENTRY3_COROUTINE = AsyncAdapt_asyncpg_connection._terminate_graceful_close.__code__
ENTRY3_CREATOR = AsyncAdapt_terminate.terminate.__code__
GREENLET_SPAWN = sqlalchemy_concurrency.greenlet_spawn.__code__
ENTRY2_COROUTINE = asyncpg.connection.Connection._cancel.__code__
ENTRY2_CREATOR = asyncpg.connection.Connection._cancel_current_command.__code__

# Record-only stand-in for a handler's execution context (BE2). Never production behaviour.
HANDLER_CONTEXT: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "ep_handler_context", default=None
)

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
POOL_EVENTS = (
    "connect",
    "checkout",
    "checkin",
    "reset",
    "invalidate",
    "soft_invalidate",
    "close",
    "detach",
    "close_detached",
)
SLEEP_SQL = "SELECT pg_sleep(30)"
WAIT = 10.0
_ASYNCIO_DIR = os.path.normcase(os.path.realpath(os.path.dirname(asyncio.__file__)))
SEQ = itertools.count(1)


def _in_asyncio(filename: str) -> bool:
    return os.path.normcase(os.path.realpath(os.path.dirname(filename))) == _ASYNCIO_DIR


def _qualname(code: CodeType | None) -> str | None:
    return code.co_qualname if code is not None else None


def _unique(label: str) -> str:
    return f"ep-{label}-{uuid.uuid4().hex[:10]}"


class EpRefusal(RuntimeError):
    """Raised by the test-local ``Refuser``."""


class EpOwnershipRefusal(RuntimeError):
    """Raised by the test-local ``OwnershipGuard``."""


class EpListenerError(RuntimeError):
    """Raised by test-local raising pool listeners (AE3, AE6)."""


class InlineHandlerConnection(AsyncConnection):
    """Test-local stand-in for proposal P-B1: close inline in the calling task, no close task."""

    async def __aexit__(self, type_: Any, value: Any, traceback: Any) -> None:
        await self.close()


# --- Naming of objects in the evidence --------------------------------------------------------


class Roles:
    """Stable labels for tasks, connections and DBAPI connections, resolved at dump time."""

    def __init__(self) -> None:
        self._names: dict[int, tuple[Any, str]] = {}
        self._counter = itertools.count(1)

    def set(self, obj: Any, name: str) -> None:
        self._names[id(obj)] = (obj, name)

    def name(self, obj: Any, kind: str = "object") -> str | None:
        if obj is None:
            return None
        hit = self._names.get(id(obj))
        if hit is not None and hit[0] is obj:
            return hit[1]
        label = f"{kind}-{next(self._counter)}"
        self._names[id(obj)] = (obj, label)
        return label


def _current_task() -> "asyncio.Task[Any] | None":
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


# --- Task creation ----------------------------------------------------------------------------


@dataclass(eq=False)
class Created:
    seq: int
    task: "asyncio.Task[Any]"
    coroutine: CodeType | None
    creator: CodeType | None
    caller: CodeType | None
    parent: "asyncio.Task[Any] | None"
    bound_self: Any
    bound_self_error: str | None
    # Record-only context observation (only when ``TaskLog.context_var`` is set).
    creator_context_marker: str | None = None
    task_context_marker_at_creation: str | None = None
    explicit_context_given: bool = False
    completed_seq: int | None = None
    task_context_marker_at_completion: str | None = None

    def c2(self) -> bool:
        return (
            self.coroutine is ENTRY1_COROUTINE
            and self.creator is RUN_TO_COMPLETION
            and self.caller is ENTRY1_CALLER
        )


class TaskLog:
    """Recording task factory; forwards keyword arguments unchanged."""

    def __init__(self) -> None:
        self.created: list[Created] = []
        self.context_var: contextvars.ContextVar[str | None] | None = None

    def _on_done(self, created: Created) -> Callable[["asyncio.Task[Any]"], None]:
        def done(task: "asyncio.Task[Any]") -> None:
            assert self.context_var is not None
            created.completed_seq = next(SEQ)
            created.task_context_marker_at_completion = task.get_context().get(self.context_var)

        return done

    def __call__(
        self, loop: asyncio.AbstractEventLoop, coro: Any, **kwargs: Any
    ) -> "asyncio.Task[Any]":
        codes: list[CodeType] = []
        frame: FrameType | None = sys._getframe(1)
        while frame is not None and len(codes) < 2:
            if not _in_asyncio(frame.f_code.co_filename):
                codes.append(frame.f_code)
            frame = frame.f_back
        parent = asyncio.current_task(loop)
        code = getattr(coro, "cr_code", None)
        bound: Any = None
        bound_error: str | None = None
        if code is ENTRY1_COROUTINE:
            # BE5: can the close coroutine's ``self`` be read before the task starts?
            try:
                bound = coro.cr_frame.f_locals.get("self")
            except Exception as exc:  # recorded, never raised inside the factory
                bound_error = f"{type(exc).__name__}: {exc}"
        seq = next(SEQ)
        task = asyncio.Task(coro, loop=loop, **kwargs)
        created = Created(
            seq,
            task,
            code,
            codes[0] if codes else None,
            codes[1] if len(codes) > 1 else None,
            parent,
            bound,
            bound_error,
        )
        if self.context_var is not None:
            # Record only: the creating code's context and the context the task will run in.
            created.creator_context_marker = self.context_var.get()
            created.task_context_marker_at_creation = task.get_context().get(self.context_var)
            created.explicit_context_given = kwargs.get("context") is not None
            task.add_done_callback(self._on_done(created))
        self.created.append(created)
        return task

    @contextlib.contextmanager
    def installed(self) -> Iterator["TaskLog"]:
        loop = asyncio.get_running_loop()
        assert loop.get_task_factory() is None
        loop.set_task_factory(self)
        try:
            yield self
        finally:
            loop.set_task_factory(None)

    async def settle(self) -> int:
        pending = [c.task for c in self.created if not c.task.done()]
        if pending:
            await asyncio.wait(pending, timeout=WAIT)
        return sum(1 for c in self.created if not c.task.done())


# --- Connection events, pool events, driver sends ---------------------------------------------


def _pair_name() -> str | None:
    chain: list[CodeType] = []
    frame: FrameType | None = sys._getframe(2)
    while frame is not None:
        chain.append(frame.f_code)
        frame = frame.f_back
    parent = greenlet.getcurrent().parent
    parent_frame = parent.gr_frame if parent is not None else None
    top = parent_frame.f_code if parent_frame is not None else None
    awaiting = parent_frame.f_back if parent_frame is not None else None
    wrapper = awaiting.f_code if (top is GREENLET_SPAWN and awaiting is not None) else None
    bottom = chain[-1] if chain else None
    return next((n for n, p in PAIRS.items() if p == (wrapper, bottom)), None)


class Rig:
    """Records connection events, pool events, driver sends, tasks and marks for one engine."""

    def __init__(
        self, engine: AsyncEngine, admin: AsyncEngine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.engine = engine
        self.roles = Roles()
        self.tasks = TaskLog()
        self.observer = BackendObserver(admin)
        self.log: list[dict[str, Any]] = []
        self.pids: set[int] = set()
        self.hooks: dict[str, Callable[..., None]] = {}
        self._listeners: list[tuple[Any, str, Callable[..., None]]] = []
        sync_engine = engine.sync_engine
        for name in CONNECTION_EVENTS:
            self._listen(sync_engine, name, self._connection_listener(name), named=True)
        for name in POOL_EVENTS:
            self._listen(sync_engine, name, self._pool_listener(name))
        self._install_spy(monkeypatch)

    def _listen(self, target: Any, name: str, fn: Callable[..., None], **kw: Any) -> None:
        event.listen(target, name, fn, **kw)
        self._listeners.append((target, name, fn))

    def detach(self) -> None:
        for target, name, fn in self._listeners:
            with contextlib.suppress(Exception):
                event.remove(target, name, fn)
        self._listeners.clear()

    def _add(self, kind: str, **values: Any) -> None:
        self.log.append({"seq": next(SEQ), "kind": kind, "task": _current_task(), **values})

    def mark(self, name: str) -> int:
        self._add("mark", name=name)
        return self.log[-1]["seq"]

    def _connection_listener(self, name: str) -> Callable[..., None]:
        def listener(**kw: Any) -> None:
            conn = kw.get("conn")
            self._add(
                "connection_event",
                name=name,
                conn=conn,
                invalidated=getattr(conn, "invalidated", None),
                pair=_pair_name(),
            )

        return listener

    def _pool_listener(self, name: str) -> Callable[..., None]:
        if name == "reset":

            def reset(dbapi: Any, record: Any, reset_state: Any) -> None:
                self._add(
                    "pool_event",
                    name=name,
                    dbapi=dbapi,
                    transaction_was_reset=reset_state.transaction_was_reset,
                    terminate_only=reset_state.terminate_only,
                )
                hook = self.hooks.get(name)
                if hook is not None:
                    hook(dbapi)

            return reset
        if name == "close_detached":

            def close_detached(dbapi: Any) -> None:
                self._add("pool_event", name=name, dbapi=dbapi)

            return close_detached

        def listener(dbapi: Any, record: Any, *rest: Any) -> None:
            extra: dict[str, Any] = {}
            if name in ("invalidate", "soft_invalidate") and rest:
                extra["exception"] = type(rest[0]).__name__ if rest[0] is not None else None
            self._add("pool_event", name=name, dbapi=dbapi, **extra)
            hook = self.hooks.get(name)
            if hook is not None:
                hook(dbapi)

        return listener

    def _install_spy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rig = self
        original_prepare = AsyncAdapt_asyncpg_connection._prepare
        original_execute = asyncpg.connection.Connection.execute

        async def prepare(adapter: Any, operation: Any, *args: Any, **kwargs: Any) -> Any:
            pid = adapter._connection.get_server_pid()
            if pid in rig.pids:
                rig._add("driver_send", via="adapter._prepare", pid=pid, query=str(operation))
            return await original_prepare(adapter, operation, *args, **kwargs)

        async def execute(connection: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
            pid = connection.get_server_pid()
            if pid in rig.pids:
                rig._add("driver_send", via="Connection.execute", pid=pid, query=str(query))
            return await original_execute(connection, query, *args, **kwargs)

        monkeypatch.setattr(AsyncAdapt_asyncpg_connection, "_prepare", prepare)
        monkeypatch.setattr(asyncpg.connection.Connection, "execute", execute)

    def track(self, fairy: Any, name: str) -> dict[str, Any]:
        """Name a checkout's objects and start recording its driver sends."""
        driver = fairy.driver_connection
        held = {
            "adapter": fairy.dbapi_connection,
            "driver": driver,
            "record": fairy._connection_record,
            "pid": driver.get_server_pid(),
        }
        existing = self.roles._names.get(id(held["adapter"]))
        if existing is None or existing[0] is not held["adapter"]:
            self.roles.set(held["adapter"], name)
        self.pids.add(held["pid"])
        return held

    async def server(self, pid: int) -> dict[str, Any]:
        sample = await self.observer.sample(pid)
        return {
            "present": sample.present,
            "state": sample.state,
            "transaction_open": sample.xact_start is not None,
            "query": sample.query,
        }

    def task_name(self, task: Any) -> str | None:
        if task is None:
            return None
        created = next((c for c in self.tasks.created if c.task is task), None)
        role = self.roles._names.get(id(task))
        if role is not None and role[0] is task:
            return role[1]
        if created is not None:
            return f"task:{_qualname(created.coroutine)}"
        return f"task:{_qualname(getattr(task.get_coro(), 'cr_code', None))}"

    def dump(self, owner: Any = None) -> dict[str, Any]:
        entries = []
        for item in self.log:
            row: dict[str, Any] = {"seq": item["seq"], "kind": item["kind"]}
            row["task"] = self.task_name(item["task"])
            if owner is not None:
                row["emitted_by_owner"] = item["task"] is owner
            for key, value in item.items():
                if key in ("seq", "kind", "task"):
                    continue
                if key == "conn":
                    row["conn"] = self.roles.name(value, "conn")
                elif key == "dbapi":
                    row["dbapi"] = self.roles.name(value, "dbapi")
                else:
                    row[key] = value
            entries.append(row)
        tasks = []
        for c in self.tasks.created:
            context_fields: dict[str, Any] = {}
            if self.tasks.context_var is not None:
                context_fields = {
                    "creator_context_marker": c.creator_context_marker,
                    "task_context_marker_at_creation": c.task_context_marker_at_creation,
                    "explicit_context_given": c.explicit_context_given,
                    "completed_seq": c.completed_seq,
                    "task_context_marker_at_completion": c.task_context_marker_at_completion,
                }
            tasks.append(
                {
                    **context_fields,
                    "seq": c.seq,
                    "task": self.task_name(c.task),
                    "coroutine": _qualname(c.coroutine),
                    "creator": _qualname(c.creator),
                    "creator_caller": _qualname(c.caller),
                    "c2_holds": c.c2(),
                    "parent": self.task_name(c.parent),
                    "parent_is_owner": (c.parent is owner) if owner is not None else None,
                    "bound_self": (
                        self.roles.name(c.bound_self, "conn") if c.bound_self is not None else None
                    ),
                    "bound_self_type": (
                        type(c.bound_self).__name__ if c.bound_self is not None else None
                    ),
                    "bound_self_error": c.bound_self_error,
                    "done": c.task.done(),
                    "cancelled": c.task.cancelled(),
                }
            )
        return {"sequence": entries, "tasks": tasks}


def _tx_state(conn: AsyncConnection, held: dict[str, Any]) -> dict[str, Any]:
    sync = conn.sync_connection
    root = getattr(sync, "_transaction", None) if sync is not None else None
    driver = held["driver"]
    return {
        "connection_closed": conn.closed,
        "connection_invalidated": conn.invalidated,
        "sqlalchemy_in_transaction": sync.in_transaction() if sync is not None else None,
        "root_transaction_attached": root is not None,
        "root_transaction_active": root.is_active if root is not None else None,
        "adapter_transaction_present": held["adapter"]._transaction is not None,
        "driver_closed": driver.is_closed(),
        "driver_in_transaction": None if driver.is_closed() else driver.is_in_transaction(),
    }


def _record_state(engine: AsyncEngine, held: dict[str, Any]) -> dict[str, Any]:
    pool = engine.sync_engine.pool
    record = held["record"]
    try:
        idle = list(pool._pool._queue._queue)  # type: ignore[attr-defined]
        in_pool: bool | None = any(entry is record for entry in idle)
    except AttributeError:
        in_pool = None
    driver = held["driver"]
    return {
        "record_holds_this_dbapi": record.dbapi_connection is held["adapter"],
        "record_soft_invalidated": bool(getattr(record, "_soft_invalidate_time", 0)),
        "record_idle_in_pool": in_pool,
        "checked_out": pool.checkedout(),
        "adapter_transaction_present": held["adapter"]._transaction is not None,
        "driver_closed": driver.is_closed(),
        "driver_in_transaction": None if driver.is_closed() else driver.is_in_transaction(),
    }


def _invalidation_class(state: dict[str, Any]) -> str:
    """AE3 reporting: classify the observed post-remedy state (record only, never asserted).

    ``invalidated_driver_closed``: the pool record no longer holds the driver connection, the
    driver is closed and its backend is gone. ``soft_invalidated_in_pool_open_server_transaction``:
    the record is soft-invalidated but still idle in the pool holding the same driver connection,
    whose backend still has an open transaction.
    """
    server = state["server"]
    if state["driver_closed"] and not state["record_holds_this_dbapi"] and not server["present"]:
        return "invalidated_driver_closed"
    if (
        state["record_holds_this_dbapi"]
        and state["record_idle_in_pool"]
        and server["transaction_open"]
    ):
        if state["record_soft_invalidated"]:
            return "soft_invalidated_in_pool_open_server_transaction"
        return "not_invalidated_in_pool_open_server_transaction"
    return "other"


async def _outcome(awaitable: Awaitable[Any], out: dict[str, Any], key: str) -> Any:
    """Record how an awaitable ended; re-raise cancellation and other non-``Exception``s."""
    started = time.monotonic()
    try:
        result = await awaitable
    except Exception as exc:
        out[key] = type(exc).__name__
        out[f"{key}_seconds"] = round(time.monotonic() - started, 2)
        return None
    except BaseException as exc:
        out[key] = type(exc).__name__
        out[f"{key}_seconds"] = round(time.monotonic() - started, 2)
        raise
    out[key] = "returned"
    out[f"{key}_seconds"] = round(time.monotonic() - started, 2)
    return result


async def _task_outcome(task: "asyncio.Task[Any]") -> str:
    try:
        await task
    except BaseException as exc:  # recorded only
        return type(exc).__name__
    return "returned"


class Refuser:
    """Test-local refusal: raises inside one connection event when armed (and predicate holds)."""

    def __init__(
        self, sync_engine: Any, name: str, predicate: Callable[[], bool] | None = None
    ) -> None:
        self.sync_engine = sync_engine
        self.name = name
        self.predicate = predicate
        self.armed = False
        self.fired: list[int] = []
        event.listen(sync_engine, name, self, named=True, insert=True)

    def __call__(self, **kw: Any) -> None:
        if self.armed and (self.predicate is None or self.predicate()):
            self.armed = False
            self.fired.append(next(SEQ))
            raise EpRefusal(f"ep refusal: {self.name}")

    def arm(self) -> None:
        self.armed = True

    def remove(self) -> None:
        with contextlib.suppress(Exception):
            event.remove(self.sync_engine, self.name, self)


class OwnershipGuard:
    """Test-local literal reading of the frozen rule: owned connections, owner task only."""

    def __init__(self, sync_engine: Any, rig: Rig) -> None:
        self.sync_engine = sync_engine
        self.rig = rig
        self.owners: dict[int, tuple[Any, Any]] = {}
        self.refusals: list[dict[str, Any]] = []
        self._fns: list[tuple[str, Callable[..., None]]] = []
        for name in CONNECTION_EVENTS:
            fn = self._listener(name)
            event.listen(sync_engine, name, fn, named=True, insert=True)
            self._fns.append((name, fn))

    def own(self, conn: AsyncConnection) -> None:
        sync = conn.sync_connection
        self.owners[id(sync)] = (sync, asyncio.current_task())

    def _listener(self, name: str) -> Callable[..., None]:
        def listener(**kw: Any) -> None:
            conn = kw.get("conn")
            hit = self.owners.get(id(conn))
            if hit is None or hit[0] is not conn:
                return
            task = _current_task()
            if task is not hit[1]:
                self.refusals.append(
                    {
                        "seq": next(SEQ),
                        "event": name,
                        "task": self.rig.task_name(task),
                        "pair": _pair_name(),
                        "invalidated": getattr(conn, "invalidated", None),
                    }
                )
                raise EpOwnershipRefusal(f"ep ownership refusal: {name}")

        return listener

    def remove(self) -> None:
        for name, fn in self._fns:
            with contextlib.suppress(Exception):
                event.remove(self.sync_engine, name, fn)


@contextlib.asynccontextmanager
async def worker_engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = create_worker_engine(settings)
    try:
        await verify_worker_database(engine, settings)
        yield engine
    finally:
        await engine.dispose()


async def _insert(conn: AsyncConnection, table: str, label: str) -> None:
    await conn.execute(
        text(f"INSERT INTO {table} (label) VALUES (:label)"),  # noqa: S608
        {"label": label},
    )


def _labels_query(table: str) -> Any:
    return text(f"SELECT label FROM {table} WHERE label IN :labels").bindparams(  # noqa: S608
        bindparam("labels", expanding=True)
    )


async def _visible(admin: AsyncEngine, table: str, labels: list[str]) -> list[str]:
    """Committed rows, as seen by an unrelated session."""
    async with admin.connect() as conn:
        rows = await conn.execute(_labels_query(table), {"labels": labels})
        return sorted(row.label for row in rows)


async def _wait_until_running(admin: AsyncEngine) -> bool:
    query = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE application_name = :app AND state = 'active' AND query LIKE '%pg_sleep(30)%'"
    )
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline:
        async with admin.connect() as conn:
            if (await conn.execute(query, {"app": WORKER_APPLICATION_NAME})).scalar_one():
                return True
        await asyncio.sleep(0.05)
    return False


def _pool_log(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [
        {
            "level": r.levelname,
            "message": r.getMessage()[:120],
            "exception": type(r.exc_info[1]).__name__ if r.exc_info and r.exc_info[1] else None,
        }
        for r in caplog.records
        if r.name.startswith("sqlalchemy.pool") and r.levelno >= logging.WARNING
    ]


class Gate:
    """A one-shot delay for one adapter, with ``entered`` and ``completed`` signals."""

    def __init__(self) -> None:
        self.target: Any = None
        self.armed = False
        self.entered = asyncio.Event()
        self.entered_seq: int | None = None
        # ``after_complete`` mode only: set once the original rollback has returned.
        self.completed = asyncio.Event()
        self.completed_seq: int | None = None
        self.completion: dict[str, Any] = {}

    def take(self, obj: Any) -> bool:
        if self.armed and obj is self.target:
            self.armed = False
            self.entered_seq = next(SEQ)
            self.entered.set()
            return True
        return False

    def complete(self, adapter: Any) -> None:
        driver = adapter._connection
        self.completion = {
            "adapter_transaction_present": adapter._transaction is not None,
            "driver_closed": driver.is_closed(),
            "driver_in_transaction": None if driver.is_closed() else driver.is_in_transaction(),
        }
        self.completed_seq = next(SEQ)
        self.completed.set()


def _patch_slow_rollback(
    monkeypatch: pytest.MonkeyPatch, gate: Gate, seconds: float, mode: str = "before_send"
) -> None:
    """Delay one adapter rollback.

    ``before_send``: delay, then the original rollback. ``in_flight``: the gate fires before the
    original rollback starts, the delay follows it (a cancellation requested on ``entered``
    lands while the ROLLBACK is in flight). ``after_complete``: the original rollback runs to
    completion first; only then does ``completed`` fire, and the delay follows.
    """
    assert mode in ("before_send", "in_flight", "after_complete")
    original = AsyncAdapt_asyncpg_connection.rollback

    def rollback(self: Any) -> None:
        if gate.take(self):
            if mode == "in_flight":
                original(self)
                sqlalchemy_concurrency.await_(asyncio.sleep(seconds))
                return
            if mode == "after_complete":
                try:
                    original(self)
                except BaseException as exc:
                    gate.completion = {"original_rollback_raised": type(exc).__name__}
                    raise
                gate.complete(self)
                sqlalchemy_concurrency.await_(asyncio.sleep(seconds))
                return
            sqlalchemy_concurrency.await_(asyncio.sleep(seconds))
        original(self)

    monkeypatch.setattr(AsyncAdapt_asyncpg_connection, "rollback", rollback)


async def _next_checkout(engine: AsyncEngine, rig: Rig, held: dict[str, Any]) -> dict[str, Any]:
    """AE4 probe: what the next, unrelated checkout gets."""
    out: dict[str, Any] = {"start_seq": rig.mark("next_checkout_start")}
    async with engine.connect() as conn:
        fairy = await conn.get_raw_connection()
        out["same_driver_as_first"] = fairy.driver_connection is held["driver"]
        out["adapter_transaction_present_at_checkout"] = (
            fairy.dbapi_connection._transaction is not None
        )
        out["driver_in_transaction_at_checkout"] = fairy.driver_connection.is_in_transaction()
        nxt = rig.track(fairy, "D-next")
        out["new_pid_differs"] = nxt["pid"] != held["pid"]
        await conn.execute(text("SELECT 1"))
    out["first_driver_closed_after"] = held["driver"].is_closed()
    out["first_pid_on_server_after"] = (await rig.server(held["pid"]))["present"]
    return out


# === Proposal A ===============================================================================


async def _refused_commit_owner(
    engine: AsyncEngine,
    rig: Rig,
    refuse: Refuser,
    table: str,
    label: str,
    out: dict[str, Any],
    held: dict[str, Any],
) -> None:
    """Handler 1: write, refused commit, ``async with`` exit (entry-1 close)."""
    async with engine.connect() as conn:
        rig.roles.set(conn.sync_connection, "C-first")
        await _insert(conn, table, label)
        held.update(rig.track(await conn.get_raw_connection(), "D-first"))
        refuse.arm()
        await _outcome(conn.commit(), out, "first_commit_outcome")
        out["first_state_before_close"] = _tx_state(conn, held)
        rig.mark("first_closing")
    rig.mark("first_resumed")


@pytest.mark.parametrize("second", ["commits", "reads_only"])
async def test_ae1_refused_commit_and_unrelated_next_handler(
    second: str,
    live_settings: Settings,
    admin_db: AsyncEngine,
    harness_schema: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_label, second_label = _unique("ae1-first"), _unique("ae1-second")
    out: dict[str, Any] = {"second_handler": second}
    held: dict[str, Any] = {}
    async with worker_engine(live_settings) as engine:
        rig = Rig(engine, admin_db, monkeypatch)
        refuse = Refuser(engine.sync_engine, "commit")
        try:
            with rig.tasks.installed():
                first = asyncio.create_task(
                    _refused_commit_owner(
                        engine, rig, refuse, harness_schema, first_label, out, held
                    )
                )
                rig.roles.set(first, "handler-1")
                out["first_outcome"] = await _task_outcome(first)
                await rig.tasks.settle()
                out["between_handlers"] = {
                    **_record_state(engine, held),
                    "server": await rig.server(held["pid"]),
                    "first_row_committed": await _visible(admin_db, harness_schema, [first_label]),
                }

                async def second_handler() -> None:
                    async with engine.connect() as conn:
                        rig.roles.set(conn.sync_connection, "C-second")
                        fairy = await conn.get_raw_connection()
                        out["second_same_driver"] = fairy.driver_connection is held["driver"]
                        out["second_adapter_transaction_present_at_checkout"] = (
                            fairy.dbapi_connection._transaction is not None
                        )
                        out["second_driver_in_transaction_at_checkout"] = (
                            fairy.driver_connection.is_in_transaction()
                        )
                        rows = await conn.execute(
                            _labels_query(harness_schema), {"labels": [first_label]}
                        )
                        out["second_sees_first_row"] = sorted(r.label for r in rows)
                        if second == "commits":
                            await _insert(conn, harness_schema, second_label)
                            await _outcome(conn.commit(), out, "second_commit_outcome")
                        rig.mark("second_closing")

                handler_two = asyncio.create_task(second_handler())
                rig.roles.set(handler_two, "handler-2")
                out["second_outcome"] = await _task_outcome(handler_two)
                await rig.tasks.settle()
                out["after_second"] = {
                    **_record_state(engine, held),
                    "server": await rig.server(held["pid"]),
                    "committed_rows": await _visible(
                        admin_db, harness_schema, [first_label, second_label]
                    ),
                }
        finally:
            refuse.remove()
            rig.detach()
    out["first_row_committed_by_second_handler"] = (
        first_label in out["after_second"]["committed_rows"]
    )
    record_evidence(f"EP-AE1/{second}", **out, **rig.dump())


@pytest.mark.parametrize(
    "origin",
    ["non_owner_task", "owner_unapproved_path", "async_transaction_commit", "begin_context_exit"],
)
async def test_ae2_refused_commit_origins(
    origin: str,
    live_settings: Settings,
    admin_db: AsyncEngine,
    harness_schema: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    label = _unique(f"ae2-{origin}")
    out: dict[str, Any] = {"origin": origin}
    held: dict[str, Any] = {}
    owner_box: dict[str, Any] = {}
    async with worker_engine(live_settings) as engine:
        rig = Rig(engine, admin_db, monkeypatch)
        predicate = (
            (lambda: _current_task() is not owner_box.get("task"))
            if origin == "non_owner_task"
            else None
        )
        refuse = Refuser(engine.sync_engine, "commit", predicate)

        async def owner() -> None:
            owner_box["task"] = asyncio.current_task()
            async with engine.connect() as conn:
                rig.roles.set(conn.sync_connection, "C-owner")
                held.update(rig.track(await conn.get_raw_connection(), "D-owner"))
                if origin == "begin_context_exit":

                    async def begin_block() -> None:
                        async with conn.begin():
                            await _insert(conn, harness_schema, label)
                            refuse.arm()

                    await _outcome(begin_block(), out, "refusal_outcome")
                else:
                    transaction = (
                        await conn.begin() if origin == "async_transaction_commit" else None
                    )
                    await _insert(conn, harness_schema, label)
                    refuse.arm()
                    if origin == "non_owner_task":
                        child = asyncio.create_task(conn.commit())
                        rig.roles.set(child, "child")
                        out["refusal_outcome"] = await _task_outcome(child)
                    elif origin == "owner_unapproved_path":
                        await _outcome(
                            conn.run_sync(lambda sync_conn: sync_conn.commit()),
                            out,
                            "refusal_outcome",
                        )
                    else:
                        assert transaction is not None
                        await _outcome(transaction.commit(), out, "refusal_outcome")
                out["refuser_fired"] = len(refuse.fired)
                out["state_before_close"] = _tx_state(conn, held)
                rig.mark("owner_closing")
            rig.mark("owner_resumed")

        try:
            with rig.tasks.installed():
                task = asyncio.create_task(owner())
                rig.roles.set(task, "owner")
                out["owner_outcome"] = await _task_outcome(task)
                await rig.tasks.settle()
                out["after_checkin"] = {
                    **_record_state(engine, held),
                    "server": await rig.server(held["pid"]),
                }

                # Leak precondition: does an idle next checkout inherit the transaction, and
                # does its own check-in reset it?
                async def idle_checkout() -> None:
                    async with engine.connect() as conn:
                        fairy = await conn.get_raw_connection()
                        out["next_same_driver"] = fairy.driver_connection is held["driver"]
                        out["next_adapter_transaction_present_at_checkout"] = (
                            fairy.dbapi_connection._transaction is not None
                        )

                idle = asyncio.create_task(idle_checkout())
                rig.roles.set(idle, "idle-next-checkout")
                out["idle_next_outcome"] = await _task_outcome(idle)
                await rig.tasks.settle()
                out["after_idle_next_checkin"] = {
                    **_record_state(engine, held),
                    "server": await rig.server(held["pid"]),
                }
            out["row_committed"] = await _visible(admin_db, harness_schema, [label])
        finally:
            refuse.remove()
            rig.detach()
    record_evidence(f"EP-AE2/{origin}", **out, **rig.dump(owner_box.get("task")))


@pytest.mark.parametrize(
    "fault", ["none", "cancel_during_terminate", "raising_invalidate_listener"]
)
async def test_ae3_invalidate_before_close(
    fault: str,
    live_settings: Settings,
    admin_db: AsyncEngine,
    harness_schema: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="sqlalchemy.pool")
    label = _unique(f"ae3-{fault}")
    out: dict[str, Any] = {"fault": fault}
    held: dict[str, Any] = {}
    owner_box: dict[str, Any] = {}
    gate = Gate()
    async with worker_engine(live_settings) as engine:
        rig = Rig(engine, admin_db, monkeypatch)
        refuse = Refuser(engine.sync_engine, "commit")
        listener_fired: list[int] = []

        def raising_invalidate(dbapi: Any, record: Any, exc: Any) -> None:
            if (
                fault == "raising_invalidate_listener"
                and dbapi is held.get("adapter")
                and not listener_fired
            ):
                listener_fired.append(next(SEQ))
                raise EpListenerError("ep raising invalidate listener")

        event.listen(engine.sync_engine, "invalidate", raising_invalidate)
        if fault == "cancel_during_terminate":
            original_close = asyncpg.connection.Connection.close

            async def slow_close(connection: Any, **kwargs: Any) -> None:
                if gate.take(connection):
                    await asyncio.sleep(5)
                await original_close(connection, **kwargs)

            monkeypatch.setattr(asyncpg.connection.Connection, "close", slow_close)

        async def owner() -> None:
            owner_box["task"] = asyncio.current_task()
            async with engine.connect() as conn:
                rig.roles.set(conn.sync_connection, "C-owner")
                await _insert(conn, harness_schema, label)
                held.update(rig.track(await conn.get_raw_connection(), "D-owner"))
                gate.target = held["driver"]
                refuse.arm()
                await _outcome(conn.commit(), out, "commit_outcome")
                out["state_after_refusal"] = _tx_state(conn, held)
                rig.mark("remedy_start")
                gate.armed = fault == "cancel_during_terminate"
                await _outcome(conn.invalidate(), out, "remedy_outcome")
                out["state_after_remedy"] = {
                    **_tx_state(conn, held),
                    **_record_state(engine, held),
                }
                rig.mark("owner_closing")
            rig.mark("owner_resumed")

        try:
            with rig.tasks.installed():
                task = asyncio.create_task(owner())
                rig.roles.set(task, "owner")
                if fault == "cancel_during_terminate":
                    try:
                        await asyncio.wait_for(gate.entered.wait(), WAIT)
                    except TimeoutError:
                        pytest.fail("precondition: graceful close never entered")
                    out["cancel_seq"] = next(SEQ)
                    task.cancel()
                out["owner_outcome"] = await _task_outcome(task)
                out["pending_tasks_after_settle"] = await rig.tasks.settle()
                out["after_owner"] = {
                    **_record_state(engine, held),
                    "server": await rig.server(held["pid"]),
                }
                out["listener_fired"] = len(listener_fired)
                out["next_checkout"] = await _next_checkout(engine, rig, held)
                await rig.tasks.settle()
            out["row_committed"] = await _visible(admin_db, harness_schema, [label])
        finally:
            event.remove(engine.sync_engine, "invalidate", raising_invalidate)
            refuse.remove()
            rig.detach()
    out["pool_log"] = _pool_log(caplog)
    # Reporting only: ``conn.invalidated`` alone does not distinguish a completed invalidation
    # from a soft invalidation that leaves the connection pooled with an open server transaction.
    out["remedy_classification"] = _invalidation_class(out["after_owner"])
    out["connection_invalidated_flag_after_remedy"] = out.get("state_after_remedy", {}).get(
        "connection_invalidated"
    )
    record_evidence(f"EP-AE3/{fault}", **out, **rig.dump(owner_box.get("task")))


@pytest.mark.parametrize("close_path", ["entry1_async_with", "inline_close"])
async def test_ae5_checkout_before_owner_resumes(
    close_path: str,
    live_settings: Settings,
    admin_db: AsyncEngine,
    harness_schema: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    label = _unique(f"ae5-{close_path}")
    out: dict[str, Any] = {"close_path": close_path}
    held: dict[str, Any] = {}
    owner_box: dict[str, Any] = {}
    async with worker_engine(live_settings) as engine:
        rig = Rig(engine, admin_db, monkeypatch)
        refuse = Refuser(engine.sync_engine, "commit")
        checked_in = asyncio.Event()

        def on_checkin(dbapi: Any) -> None:
            if dbapi is held.get("adapter") and not checked_in.is_set():
                rig.mark("owner_connection_checked_in")
                checked_in.set()

        rig.hooks["checkin"] = on_checkin

        async def contender() -> None:
            await checked_in.wait()
            rig.mark("contender_woke")
            async with engine.connect() as conn:
                fairy = await conn.get_raw_connection()
                rig.mark("contender_checked_out")
                out["contender_same_driver"] = fairy.driver_connection is held["driver"]
                out["contender_adapter_transaction_present"] = (
                    fairy.dbapi_connection._transaction is not None
                )
                out["contender_driver_in_transaction_at_checkout"] = (
                    fairy.driver_connection.is_in_transaction()
                )
                rows = await conn.execute(_labels_query(harness_schema), {"labels": [label]})
                out["contender_sees_owner_row"] = sorted(r.label for r in rows)
                rig.mark("contender_statement_done")

        async def owner() -> None:
            owner_box["task"] = asyncio.current_task()
            if close_path == "entry1_async_with":
                async with engine.connect() as conn:
                    rig.roles.set(conn.sync_connection, "C-owner")
                    await _insert(conn, harness_schema, label)
                    held.update(rig.track(await conn.get_raw_connection(), "D-owner"))
                    refuse.arm()
                    await _outcome(conn.commit(), out, "commit_outcome")
                    rig.mark("owner_closing")
            else:
                conn = await engine.connect()
                rig.roles.set(conn.sync_connection, "C-owner")
                await _insert(conn, harness_schema, label)
                held.update(rig.track(await conn.get_raw_connection(), "D-owner"))
                refuse.arm()
                await _outcome(conn.commit(), out, "commit_outcome")
                rig.mark("owner_closing")
                await conn.close()
            rig.mark("owner_resumed")

        try:
            with rig.tasks.installed():
                waiting = asyncio.create_task(contender())
                rig.roles.set(waiting, "contender")
                task = asyncio.create_task(owner())
                rig.roles.set(task, "owner")
                out["owner_outcome"] = await _task_outcome(task)
                out["contender_outcome"] = await _task_outcome(waiting)
                await rig.tasks.settle()
            marks = {m["name"]: m["seq"] for m in rig.log if m["kind"] == "mark"}
            out["marks"] = marks
            resumed = marks.get("owner_resumed")
            checked = marks.get("contender_checked_out")
            out["contender_checked_out_before_owner_resumed"] = (
                checked is not None and resumed is not None and checked < resumed
            )
        finally:
            refuse.remove()
            rig.detach()
    record_evidence(f"EP-AE5/{close_path}", **out, **rig.dump(owner_box.get("task")))


async def test_ae6_raising_reset_listener(
    live_settings: Settings,
    admin_db: AsyncEngine,
    harness_schema: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Record only: does raising in the pool ``reset`` event invalidate instead of pooling?"""
    caplog.set_level(logging.WARNING, logger="sqlalchemy.pool")
    label = _unique("ae6")
    out: dict[str, Any] = {}
    held: dict[str, Any] = {}
    owner_box: dict[str, Any] = {}
    async with worker_engine(live_settings) as engine:
        rig = Rig(engine, admin_db, monkeypatch)
        refuse = Refuser(engine.sync_engine, "commit")
        guard = {"armed": False, "fired": []}

        def raising_reset(dbapi: Any, record: Any, reset_state: Any) -> None:
            if guard["armed"] and dbapi is held.get("adapter"):
                guard["armed"] = False
                guard["fired"].append(
                    {
                        "seq": next(SEQ),
                        "transaction_was_reset": reset_state.transaction_was_reset,
                        "driver_in_transaction": held["driver"].is_in_transaction(),
                    }
                )
                raise EpListenerError("ep raising reset listener")

        event.listen(engine.sync_engine, "reset", raising_reset)

        async def owner() -> None:
            owner_box["task"] = asyncio.current_task()

            async def body() -> None:
                async with engine.connect() as conn:
                    rig.roles.set(conn.sync_connection, "C-owner")
                    await _insert(conn, harness_schema, label)
                    held.update(rig.track(await conn.get_raw_connection(), "D-owner"))
                    refuse.arm()
                    await _outcome(conn.commit(), out, "commit_outcome")
                    out["state_before_close"] = _tx_state(conn, held)
                    guard["armed"] = True
                    rig.mark("owner_closing")

            await _outcome(body(), out, "close_outcome")
            rig.mark("owner_resumed")

        try:
            with rig.tasks.installed():
                task = asyncio.create_task(owner())
                rig.roles.set(task, "owner")
                out["owner_outcome"] = await _task_outcome(task)
                await rig.tasks.settle()
                out["reset_listener_fired"] = guard["fired"]
                out["after_close"] = {
                    **_record_state(engine, held),
                    "server": await rig.server(held["pid"]),
                }
                out["next_checkout"] = await _next_checkout(engine, rig, held)
            out["row_committed"] = await _visible(admin_db, harness_schema, [label])
        finally:
            event.remove(engine.sync_engine, "reset", raising_reset)
            refuse.remove()
            rig.detach()
    out["pool_log"] = _pool_log(caplog)
    record_evidence("EP-AE6/raising_reset_listener", **out, **rig.dump(owner_box.get("task")))


# === Proposal B ===============================================================================

CLASSES: dict[str, type[AsyncConnection]] = {
    "inline": InlineHandlerConnection,
    "plain": AsyncConnection,
}


@pytest.mark.parametrize("cls_name", ["inline", "plain"])
@pytest.mark.parametrize(
    "scenario", ["normal_close", "close_after_cancellation", "close_in_begin", "active_savepoint"]
)
async def test_be1_close_time_attribution(
    scenario: str,
    cls_name: str,
    live_settings: Settings,
    admin_db: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ``close_scenario``, not ``scenario``: ``record_evidence`` takes ``scenario`` positionally.
    out: dict[str, Any] = {"close_scenario": scenario, "connection_class": cls_name}
    held: dict[str, Any] = {}
    owner_box: dict[str, Any] = {}
    cls = CLASSES[cls_name]
    async with worker_engine(live_settings) as engine:
        rig = Rig(engine, admin_db, monkeypatch)

        async def handler() -> None:
            owner_box["task"] = asyncio.current_task()
            async with cls(engine) as conn:
                rig.roles.set(conn.sync_connection, "C-handler")
                if scenario == "close_in_begin":
                    async with conn.begin():
                        await conn.execute(text("SELECT 1"))
                        held.update(rig.track(await conn.get_raw_connection(), "D-handler"))
                        out["closing_seq"] = rig.mark("closing")
                elif scenario == "active_savepoint":
                    await conn.begin()
                    await conn.execute(text("SELECT 1"))
                    await conn.begin_nested()
                    await conn.execute(text("SELECT 2"))
                    held.update(rig.track(await conn.get_raw_connection(), "D-handler"))
                    out["in_nested_transaction_at_close"] = conn.in_nested_transaction()
                    out["closing_seq"] = rig.mark("closing")
                else:
                    held.update(rig.track(await conn.get_raw_connection(), "D-handler"))
                    sql = SLEEP_SQL if scenario == "close_after_cancellation" else "SELECT 1"
                    try:
                        await conn.execute(text(sql))
                    finally:
                        out["closing_seq"] = rig.mark("closing")
            rig.mark("handler_resumed")

        try:
            with rig.tasks.installed():
                task = asyncio.create_task(handler())
                rig.roles.set(task, "owner")
                if scenario == "close_after_cancellation":
                    assert await _wait_until_running(admin_db), "precondition: query never ran"
                    task.cancel()
                out["handler_outcome"] = await _task_outcome(task)
                await rig.tasks.settle()
                out["after"] = {
                    **_record_state(engine, held),
                    "server": await rig.server(held["pid"]),
                }
        finally:
            rig.detach()
    dumped = rig.dump(owner_box.get("task"))
    closing = out.get("closing_seq") or 0
    close_events = [
        e for e in dumped["sequence"] if e["kind"] == "connection_event" and e["seq"] > closing
    ]
    out["close_time_connection_events"] = close_events
    out["close_time_events_all_by_owner"] = all(e["emitted_by_owner"] for e in close_events)
    out["close_time_tasks"] = [t for t in dumped["tasks"] if t["seq"] > closing]
    record_evidence(f"EP-BE1/{scenario}/{cls_name}", **out, **dumped)


def _allowlist_entry(c: Created) -> int | None:
    if c.c2():
        return 1
    if c.coroutine is ENTRY2_COROUTINE and c.creator is ENTRY2_CREATOR:
        return 2
    if c.coroutine is ENTRY3_COROUTINE and c.creator is ENTRY3_CREATOR:
        return 3
    return None


def _be2_attribution(rig: Rig, owner: Any, marker: str) -> list[dict[str, Any]]:
    """Record-only, test-local reading of ADR-008 §2 for every task created in a BE2 run.

    "A task belongs to the handler whose task or execution context created it, through any
    number of descendants"; "a task that cannot be attributed, or whose attribution conflicts,
    fails every affected handler". Parent identity and the ``HANDLER_CONTEXT`` marker are the two
    observations; neither is production attribution, and nothing here is asserted.
    """
    by_task = {id(c.task): c for c in rig.tasks.created}

    def via_parent(parent: Any, depth: int = 0) -> str | None:
        if parent is None:
            return None
        if parent is owner:
            return "handler"
        created = by_task.get(id(parent))
        if created is None or created.task is not parent or depth > 50:
            return "not_handler"
        return via_parent(created.parent, depth + 1)

    rows = []
    for c in rig.tasks.created:
        if c.task is owner:
            continue
        parent_says = via_parent(c.parent)
        ctx = c.creator_context_marker
        context_says = None if ctx is None else ("handler" if ctx == marker else "other")
        says = {parent_says, context_says} - {None}
        if not says:
            outcome = "unattributable"
        elif says == {"handler"}:
            outcome = "attributed_to_handler"
        elif "handler" in says:
            outcome = "conflict"
        else:
            outcome = "not_attributed_to_handler"
        rows.append(
            {
                "seq": c.seq,
                "task": rig.task_name(c.task),
                "allowlist_entry": _allowlist_entry(c),
                "parent": rig.task_name(c.parent),
                "parent_is_none": c.parent is None,
                "by_parent": parent_says,
                "creator_context_marker": ctx,
                "task_context_marker_at_creation": c.task_context_marker_at_creation,
                "by_context": context_says,
                "created_seq": c.seq,
                "completed_seq": c.completed_seq,
                "done": c.task.done(),
                "cancelled": c.task.cancelled(),
                "outcome": outcome,
            }
        )
    return rows


@pytest.mark.parametrize("cls_name", ["inline", "plain"])
@pytest.mark.parametrize(
    "phase", ["rollback_before_send", "rollback_in_flight", "rollback_after_send", "pool_reset"]
)
async def test_be2_cancel_during_close(
    phase: str,
    cls_name: str,
    live_settings: Settings,
    admin_db: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Cancel the owner during close.

    ``rollback_in_flight`` is the run1 case formerly mislabelled ``rollback_after_send``: the
    cancellation is requested on ``entered``, which fires before the original rollback starts.
    ``rollback_after_send`` (run2) requests it only after ``completed``, which fires after the
    original rollback has returned; it is cross-checked against the driver's transaction status,
    the recorded ROLLBACK send and a ``pg_stat_activity`` sample taken before cancelling.
    """
    caplog.set_level(logging.WARNING, logger="sqlalchemy.pool")
    out: dict[str, Any] = {"phase": phase, "connection_class": cls_name}
    held: dict[str, Any] = {}
    owner_box: dict[str, Any] = {}
    gate = Gate()
    mode = {"rollback_in_flight": "in_flight", "rollback_after_send": "after_complete"}.get(
        phase, "before_send"
    )
    out["rollback_patch_mode"] = mode
    _patch_slow_rollback(monkeypatch, gate, 5, mode=mode)
    cls = CLASSES[cls_name]
    marker = f"handler:{phase}/{cls_name}/{uuid.uuid4().hex[:8]}"
    out["handler_context_marker"] = marker
    limitation: str | None = None
    async with worker_engine(live_settings) as engine:
        rig = Rig(engine, admin_db, monkeypatch)
        rig.tasks.context_var = HANDLER_CONTEXT

        async def handler() -> None:
            owner_box["task"] = asyncio.current_task()
            HANDLER_CONTEXT.set(marker)  # record-only stand-in; this task's context only
            async with cls(engine) as conn:
                rig.roles.set(conn.sync_connection, "C-handler")
                await conn.execute(text("SELECT 1"))
                held.update(rig.track(await conn.get_raw_connection(), "D-handler"))
                gate.target = held["adapter"]
                if phase == "pool_reset":
                    await conn.commit()  # no SQLAlchemy transaction: the pool reset runs
                out["state_before_close"] = _tx_state(conn, held)
                gate.armed = True
                out["closing_seq"] = rig.mark("closing")
            rig.mark("handler_resumed")

        try:
            with rig.tasks.installed():
                task = asyncio.create_task(handler())
                rig.roles.set(task, "owner")
                try:
                    await asyncio.wait_for(gate.entered.wait(), WAIT)
                except TimeoutError:
                    pytest.fail("precondition: the delayed rollback was never entered")
                if mode == "after_complete":
                    try:
                        await asyncio.wait_for(gate.completed.wait(), WAIT)
                    except TimeoutError:
                        limitation = (
                            "rollback completion was not observed before the deadline; "
                            "rollback_after_send was NOT tested"
                        )
                    out["rollback_entered_seq"] = gate.entered_seq
                    out["rollback_completed_seq"] = gate.completed_seq
                    out["rollback_completion"] = gate.completion
                    if limitation is None:
                        out["rollback_sends_before_completion"] = [
                            e["seq"]
                            for e in rig.log
                            if e["kind"] == "driver_send"
                            and "ROLLBACK" in e["query"].upper()
                            and gate.entered_seq is not None
                            and gate.completed_seq is not None
                            and gate.entered_seq < e["seq"] < gate.completed_seq
                        ]
                        out["server_before_cancel"] = await rig.server(held["pid"])
                out["cancel_seq"] = next(SEQ)
                task.cancel()
                out["handler_outcome"] = await _task_outcome(task)
                out["pending_tasks_after_settle"] = await rig.tasks.settle()
                out["after"] = {
                    **_record_state(engine, held),
                    "server": await rig.server(held["pid"]),
                }
                out["next_checkout"] = await _next_checkout(engine, rig, held)
                await rig.tasks.settle()
        finally:
            rig.detach()
    out["pool_log"] = _pool_log(caplog)
    if mode == "after_complete":
        completion = out.get("rollback_completion") or {}
        server = out.get("server_before_cancel") or {}
        out["after_send_established"] = bool(
            limitation is None
            and out.get("rollback_sends_before_completion")
            and out["rollback_completed_seq"] < out["cancel_seq"]
            and completion.get("adapter_transaction_present") is False
            and completion.get("driver_in_transaction") is False
            and server.get("present") is True
            and server.get("transaction_open") is False
        )
        if limitation is None and not out["after_send_established"]:
            limitation = "rollback completion signal fired but a cross-check did not confirm it"
        out["limitation"] = limitation
    owner = owner_box.get("task")
    out["attribution_rule_note"] = (
        "test-local record-only reading of ADR-008 section 2 using a stand-in context variable; "
        "not evidence that production attribution is correct"
    )
    out["attribution"] = _be2_attribution(rig, owner, marker)
    record_evidence(f"EP-BE2/{phase}/{cls_name}", **out, **rig.dump(owner))
    if limitation is not None:
        pytest.fail(f"precondition (recorded as limitation): {limitation}")


@pytest.mark.parametrize("mode", ["double_cancel", "cleanup_timeout_5s"])
async def test_be3_repeated_cancellation_and_cleanup_timeout(
    mode: str,
    live_settings: Settings,
    admin_db: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="sqlalchemy.pool")
    out: dict[str, Any] = {"mode": mode}
    held: dict[str, Any] = {}
    owner_box: dict[str, Any] = {}
    gate = Gate()
    _patch_slow_rollback(monkeypatch, gate, 8 if mode == "cleanup_timeout_5s" else 5)
    body_waiting = asyncio.Event()
    async with worker_engine(live_settings) as engine:
        rig = Rig(engine, admin_db, monkeypatch)

        async def double_cancel_handler() -> None:
            owner_box["task"] = asyncio.current_task()
            async with InlineHandlerConnection(engine) as conn:
                rig.roles.set(conn.sync_connection, "C-handler")
                await conn.execute(text("SELECT 1"))
                held.update(rig.track(await conn.get_raw_connection(), "D-handler"))
                gate.target = held["adapter"]
                gate.armed = True
                out["closing_seq"] = rig.mark("body_waiting")
                body_waiting.set()
                await asyncio.sleep(30)  # first cancellation lands here, outside any I/O
            rig.mark("handler_resumed")

        async def timeout_handler() -> None:
            # Stands in for frozen cleanup step 1 (revision 5 §A2-D): close with a 5 s timeout
            # in the owning task; on failure, invalidate.
            owner_box["task"] = asyncio.current_task()
            conn = InlineHandlerConnection(engine)
            await conn.start()
            rig.roles.set(conn.sync_connection, "C-handler")
            await conn.execute(text("SELECT 1"))
            held.update(rig.track(await conn.get_raw_connection(), "D-handler"))
            gate.target = held["adapter"]
            gate.armed = True
            out["closing_seq"] = rig.mark("cleanup_close_start")

            async def bounded_close() -> None:
                async with asyncio.timeout(5):
                    await conn.close()

            await _outcome(bounded_close(), out, "bounded_close_outcome")
            out["state_after_bounded_close"] = {
                **_tx_state(conn, held),
                **_record_state(engine, held),
            }
            await _outcome(conn.invalidate(), out, "invalidate_after_failure_outcome")
            out["state_after_invalidate"] = {
                **_tx_state(conn, held),
                **_record_state(engine, held),
            }
            rig.mark("cleanup_done")

        try:
            with rig.tasks.installed():
                if mode == "double_cancel":
                    task = asyncio.create_task(double_cancel_handler())
                    rig.roles.set(task, "owner")
                    await asyncio.wait_for(body_waiting.wait(), WAIT)
                    out["first_cancel_seq"] = next(SEQ)
                    task.cancel()
                    try:
                        await asyncio.wait_for(asyncio.shield(gate.entered.wait()), WAIT)
                    except TimeoutError:
                        pytest.fail("precondition: the inline close never reached rollback")
                    out["second_cancel_seq"] = next(SEQ)
                    task.cancel()
                else:
                    task = asyncio.create_task(timeout_handler())
                    rig.roles.set(task, "owner")
                out["handler_outcome"] = await _task_outcome(task)
                out["gate_entered"] = gate.entered.is_set()
                out["pending_tasks_after_settle"] = await rig.tasks.settle()
                out["after"] = {
                    **_record_state(engine, held),
                    "server": await rig.server(held["pid"]),
                }
                out["next_checkout"] = await _next_checkout(engine, rig, held)
        finally:
            rig.detach()
    out["pool_log"] = _pool_log(caplog)
    record_evidence(f"EP-BE3/{mode}", **out, **rig.dump(owner_box.get("task")))


@pytest.mark.parametrize(
    "path", ["plain_async_with", "explicit_base_aexit", "inline_override_exit"]
)
async def test_be4_exit_paths_under_literal_ownership_rule(
    path: str,
    live_settings: Settings,
    admin_db: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="sqlalchemy.pool")
    out: dict[str, Any] = {"path": path}
    held: dict[str, Any] = {}
    owner_box: dict[str, Any] = {}
    async with worker_engine(live_settings) as engine:
        rig = Rig(engine, admin_db, monkeypatch)
        guard = OwnershipGuard(engine.sync_engine, rig)

        async def open_and_use(cls: type[AsyncConnection]) -> AsyncConnection:
            conn = cls(engine)
            await conn.start()
            guard.own(conn)
            rig.roles.set(conn.sync_connection, "C-handler")
            await conn.execute(text("SELECT 1"))
            held.update(rig.track(await conn.get_raw_connection(), "D-handler"))
            out["state_before_exit"] = _tx_state(conn, held)
            out["closing_seq"] = rig.mark("closing")
            return conn

        async def handler() -> None:
            owner_box["task"] = asyncio.current_task()
            if path == "plain_async_with":

                async def body() -> None:
                    async with AsyncConnection(engine) as conn:
                        guard.own(conn)
                        rig.roles.set(conn.sync_connection, "C-handler")
                        await conn.execute(text("SELECT 1"))
                        held.update(rig.track(await conn.get_raw_connection(), "D-handler"))
                        out["state_before_exit"] = _tx_state(conn, held)
                        out["closing_seq"] = rig.mark("closing")

                await _outcome(body(), out, "exit_outcome")
            elif path == "explicit_base_aexit":
                conn = await open_and_use(InlineHandlerConnection)
                await _outcome(
                    AsyncConnection.__aexit__(conn, None, None, None), out, "exit_outcome"
                )
            else:

                async def body() -> None:
                    async with InlineHandlerConnection(engine) as conn:
                        guard.own(conn)
                        rig.roles.set(conn.sync_connection, "C-handler")
                        await conn.execute(text("SELECT 1"))
                        held.update(rig.track(await conn.get_raw_connection(), "D-handler"))
                        out["state_before_exit"] = _tx_state(conn, held)
                        out["closing_seq"] = rig.mark("closing")

                await _outcome(body(), out, "exit_outcome")
            rig.mark("handler_resumed")

        try:
            with rig.tasks.installed():
                task = asyncio.create_task(handler())
                rig.roles.set(task, "owner")
                out["handler_outcome"] = await _task_outcome(task)
                out["pending_tasks_after_settle"] = await rig.tasks.settle()
                out["refusals"] = guard.refusals
                out["after"] = {
                    **_record_state(engine, held),
                    "server": await rig.server(held["pid"]),
                }
                out["next_checkout"] = await _next_checkout(engine, rig, held)
        finally:
            guard.remove()
            rig.detach()
    out["pool_log"] = _pool_log(caplog)
    record_evidence(f"EP-BE4/{path}", **out, **rig.dump(owner_box.get("task")))


@pytest.mark.parametrize("case", ["owner_close", "child_initiated_close", "entry1_descendant"])
async def test_be5_entry1_binding_and_descendants(
    case: str,
    live_settings: Settings,
    admin_db: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Record only (B1 fallback): parent, bound ``self`` and descendants of entry-1 tasks."""
    out: dict[str, Any] = {"case": case}
    held: dict[str, Any] = {}
    owner_box: dict[str, Any] = {}
    gate = Gate()
    if case == "entry1_descendant":
        _patch_slow_rollback(monkeypatch, gate, 5)
    async with worker_engine(live_settings) as engine:
        rig = Rig(engine, admin_db, monkeypatch)

        async def handler() -> None:
            owner_box["task"] = asyncio.current_task()
            conn = AsyncConnection(engine)
            await conn.start()
            rig.roles.set(conn, "AC-handler")
            rig.roles.set(conn.sync_connection, "C-handler")
            await conn.execute(text("SELECT 1"))
            held.update(rig.track(await conn.get_raw_connection(), "D-handler"))
            out["closing_seq"] = rig.mark("closing")
            if case == "child_initiated_close":
                child = asyncio.create_task(conn.__aexit__(None, None, None))
                rig.roles.set(child, "child")
                out["child_outcome"] = await _task_outcome(child)
            else:
                if case == "entry1_descendant":
                    await conn.commit()
                    gate.target = held["adapter"]
                    gate.armed = True
                await _outcome(conn.__aexit__(None, None, None), out, "exit_outcome")
            rig.mark("handler_resumed")

        try:
            with rig.tasks.installed():
                task = asyncio.create_task(handler())
                rig.roles.set(task, "owner")
                if case == "entry1_descendant":
                    try:
                        await asyncio.wait_for(gate.entered.wait(), WAIT)
                    except TimeoutError:
                        pytest.fail("precondition: the pool reset was never entered")
                    closes = [
                        c
                        for c in rig.tasks.created
                        if c.coroutine is ENTRY1_COROUTINE and not c.task.done()
                    ]
                    out["cancelled_entry1_tasks"] = len(closes)
                    for created in closes:
                        created.task.cancel()
                out["handler_outcome"] = await _task_outcome(task)
                out["pending_tasks_after_settle"] = await rig.tasks.settle()
                out["after"] = _record_state(engine, held)
        finally:
            rig.detach()
    record_evidence(f"EP-BE5/{case}", **out, **rig.dump(owner_box.get("task")))
