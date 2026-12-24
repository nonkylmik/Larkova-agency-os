"""Stage 1e.1 permanent dependency facts that need no database (CP-P; ADR-008 Amendment 1).

These tests pin the library and interpreter behaviour the worker runtime relies on. Each one
asserts a design guarantee; incidental observations are recorded through ``record_evidence``
(a no-op unless ``LARKOVA_C1_EVIDENCE_FILE`` names a file) and are not asserted.

- **V1**: CPython 3.12 or 3.13 and the locked SQLAlchemy, asyncpg and Dramatiq versions.
  greenlet's version is recorded only; adding it to the guard is a separate owner decision.
- **G6a** (S1e-D15): a ``(loop, coro, **kwargs)`` task factory preserves explicit names and
  contexts exactly as the default; the name of an unnamed task is recorded, never asserted.
- **G6e-G6j**: asyncio and Dramatiq facts (no tasks from ``wait_for``; the dispatch root code
  object; marked sync wrappers; default-executor shutdown; closed loops).
- **GU4-u / GU6-u**: inside a ``greenlet_spawn`` greenlet the frame chain ends at the spawn
  target, and the suspended parent greenlet's frame is ``greenlet_spawn`` awaited by the caller.

Status: Stage 1e.1 checkpoint CP-P. Test-only; no production code depends on it.
"""

import asyncio
import contextvars
import importlib.metadata
import inspect
import logging
import os
import platform
import sys
import sysconfig
import threading
import warnings
from types import CodeType, FrameType
from typing import Any

import dramatiq
import greenlet
import pytest
from dramatiq.asyncio import EventLoopThread
from dramatiq.brokers.stub import StubBroker
from sqlalchemy.util import concurrency as sqlalchemy_concurrency

from tests.worker_support import record_evidence

GREENLET_SPAWN = sqlalchemy_concurrency.greenlet_spawn.__code__
_ASYNCIO_DIR = os.path.normcase(os.path.realpath(os.path.dirname(asyncio.__file__)))
MARKER: contextvars.ContextVar[str] = contextvars.ContextVar("dependency_facts_marker")


def describe(code: CodeType | None) -> dict[str, Any] | None:
    if code is None:
        return None
    return {"qualname": code.co_qualname, "firstlineno": code.co_firstlineno}


def forwarding_factory(
    calls: list[list[str]],
) -> Any:
    """The production factory's forwarding shape: kwargs passed to ``asyncio.Task`` unchanged."""

    def factory(loop: asyncio.AbstractEventLoop, coro: Any, **kwargs: Any) -> "asyncio.Task[Any]":
        calls.append(sorted(kwargs))
        return asyncio.Task(coro, loop=loop, **kwargs)

    return factory


# --- V1 ---------------------------------------------------------------------------------------


def test_v1_runtime_and_locked_versions() -> None:
    versions = {
        name: importlib.metadata.version(name)
        for name in ("sqlalchemy", "asyncpg", "dramatiq", "greenlet", "redis")
    }
    is_gil_enabled = getattr(sys, "_is_gil_enabled", None)
    record_evidence(
        "V1",
        implementation=platform.python_implementation(),
        version=sys.version,
        py_gil_disabled=sysconfig.get_config_var("Py_GIL_DISABLED"),
        gil_enabled=is_gil_enabled() if is_gil_enabled else "n/a (<3.13)",
        versions=versions,
    )
    assert platform.python_implementation() == "CPython"
    assert sys.version_info[:2] in {(3, 12), (3, 13)}
    assert versions["sqlalchemy"] == "2.1.8"
    assert versions["asyncpg"] == "0.32.0"
    assert versions["dramatiq"] == "2.2.1"
    # greenlet is recorded above, deliberately not asserted (owner decision pending).


def test_asyncio_package_is_a_single_directory() -> None:
    """The creator rule skips frames by the asyncio directory; that needs one directory."""
    directories = {
        os.path.normcase(os.path.realpath(os.path.dirname(module.__file__)))
        for name, module in list(sys.modules.items())
        if (name == "asyncio" or name.startswith("asyncio.")) and getattr(module, "__file__", None)
    }
    assert directories == {_ASYNCIO_DIR}


# --- G6a (S1e-D15) ----------------------------------------------------------------------------


def _naming_scenario(with_factory: bool) -> tuple[list[tuple[str, str | None]], list[list[str]]]:
    calls: list[list[str]] = []
    explicit = contextvars.copy_context()
    explicit.run(MARKER.set, "explicit")

    async def body() -> str | None:
        return MARKER.get(None)

    async def main() -> list[tuple[str, str | None]]:
        MARKER.set("creating")
        loop = asyncio.get_running_loop()
        tasks = [
            loop.create_task(body(), name="named"),
            loop.create_task(body(), name="named-with-context", context=explicit),
            loop.create_task(body()),
            loop.create_task(body(), context=explicit),
        ]
        return [(task.get_name(), await task) for task in tasks]

    loop = asyncio.new_event_loop()
    try:
        if with_factory:
            loop.set_task_factory(forwarding_factory(calls))
        results = loop.run_until_complete(main())
    finally:
        loop.close()
    return results, calls


def test_g6a_factory_preserves_explicit_names_and_contexts() -> None:
    with_factory, calls = _naming_scenario(with_factory=True)
    without_factory, _ = _naming_scenario(with_factory=False)
    record_evidence(
        "G6a",
        factory_kwargs_per_call=calls,
        unnamed_task_name_with_factory=with_factory[2][0],
        unnamed_task_name_without_factory=without_factory[2][0],
        unnamed_context_task_name_with_factory=with_factory[3][0],
    )
    # Explicit names and explicit contexts: identical with and without the factory.
    assert with_factory[0] == without_factory[0] == ("named", "creating")
    assert with_factory[1] == without_factory[1] == ("named-with-context", "explicit")
    # Contexts of unnamed tasks: identical; their names are recorded only (S1e-D15).
    assert with_factory[2][1] == without_factory[2][1] == "creating"
    assert with_factory[3][1] == without_factory[3][1] == "explicit"
    # The factory receives ``context`` exactly when one is given, and never ``name``.
    assert calls == [[], [], ["context"], [], ["context"]]


# --- G6e-G6j ------------------------------------------------------------------------------------


def test_g6e_wait_for_and_timeout_create_no_task() -> None:
    calls: list[list[str]] = []

    async def main() -> None:
        await asyncio.wait_for(asyncio.sleep(0), timeout=1)
        async with asyncio.timeout(1):
            await asyncio.sleep(0)

    loop = asyncio.new_event_loop()
    try:
        loop.set_task_factory(forwarding_factory(calls))
        loop.run_until_complete(main())
    finally:
        loop.close()
    assert calls == [[]]  # only the main task created by run_until_complete


def test_g6f_dramatiq_dispatch_root_code_object() -> None:
    wrapped = [
        const
        for const in EventLoopThread.run_coroutine.__code__.co_consts
        if isinstance(const, CodeType) and const.co_name == "wrapped_coro"
    ]
    assert len(wrapped) == 1
    created: list[tuple[CodeType | None, bool]] = []

    def factory(loop: asyncio.AbstractEventLoop, coro: Any, **kwargs: Any) -> "asyncio.Task[Any]":
        created.append((getattr(coro, "cr_code", None), asyncio.current_task(loop) is not None))
        return asyncio.Task(coro, loop=loop, **kwargs)

    loop_thread = EventLoopThread(logging.getLogger("dependency-facts"))
    loop_thread.start(timeout=1.0)
    try:
        installed = threading.Event()

        def install() -> None:
            loop_thread.loop.set_task_factory(factory)
            installed.set()

        loop_thread.loop.call_soon_threadsafe(install)
        assert installed.wait(5)

        async def payload() -> int:
            return 42

        assert loop_thread.run_coroutine(payload()) == 42
    finally:
        loop_thread.stop()
        loop_thread.join(5)
    roots = [has_parent for code, has_parent in created if code is wrapped[0]]
    assert roots == [False]
    assert loop_thread.loop.is_closed()


def test_g6g_dramatiq_accepts_marked_sync_wrapper() -> None:
    async def body() -> str:
        return "ok"

    def wrapper() -> Any:
        return body()

    inspect.markcoroutinefunction(wrapper)
    broker = StubBroker(middleware=[])
    actor = dramatiq.actor(broker=broker, actor_name="facts-marked", queue_name="facts")(wrapper)
    assert inspect.iscoroutinefunction(wrapper)
    assert actor.fn is not wrapper and getattr(actor.fn, "__wrapped__", None) is wrapper


def test_g6h_shutdown_default_executor_joins_its_threads() -> None:
    assert (
        "timeout" in inspect.signature(asyncio.BaseEventLoop.shutdown_default_executor).parameters
    )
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
    assert started and all(not t.daemon for t in started)
    assert alive_after == [] and not caught


def test_g6j_closed_loop_refuses_create_task_before_the_factory() -> None:
    calls: list[list[str]] = []

    async def noop() -> None:
        return None

    loop = asyncio.new_event_loop()
    loop.set_task_factory(forwarding_factory(calls))
    loop.close()
    coro = noop()
    tasks: list[asyncio.Task[None]] = []
    try:
        with pytest.raises(RuntimeError):
            tasks.append(loop.create_task(coro))
    finally:
        coro.close()
    assert calls == [] and tasks == []


# --- GU4-u / GU6-u: greenlet frame chains -------------------------------------------------------


def greenlet_view() -> dict[str, Any]:
    """The current greenlet's own frame chain and its suspended parent's frame chain."""
    child: list[CodeType] = []
    frame: FrameType | None = sys._getframe(1)
    while frame is not None:
        child.append(frame.f_code)
        frame = frame.f_back
    parent = greenlet.getcurrent().parent
    parent_chain: list[CodeType] = []
    parent_frame = parent.gr_frame if parent is not None else None
    while parent_frame is not None and len(parent_chain) < 6:
        parent_chain.append(parent_frame.f_code)
        parent_frame = parent_frame.f_back
    return {"child": child, "parent": parent_chain, "has_parent": parent is not None}


def test_gu4_gu6_greenlet_frame_chains_without_a_database() -> None:
    views: dict[str, dict[str, Any]] = {}

    def helper(tag: str) -> None:
        views[tag] = greenlet_view()

    def target(tag: str) -> None:
        views[tag] = greenlet_view()
        helper(f"{tag}-via-helper")

    def inner() -> None:
        views["nested-inner"] = greenlet_view()

    def nested_target() -> None:
        sqlalchemy_concurrency.await_(sqlalchemy_concurrency.greenlet_spawn(inner))

    async def awaiting_wrapper() -> None:
        await sqlalchemy_concurrency.greenlet_spawn(target, "direct")

    async def nested_wrapper() -> None:
        await sqlalchemy_concurrency.greenlet_spawn(nested_target)

    async def main() -> None:
        await awaiting_wrapper()
        await nested_wrapper()

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(main())
    finally:
        loop.close()

    record_evidence(
        "GU4-u/GU6-u",
        greenlet_version=importlib.metadata.version("greenlet"),
        **{
            tag: {
                "child": [describe(code) for code in view["child"]],
                "parent": [describe(code) for code in view["parent"]],
            }
            for tag, view in views.items()
        },
    )
    direct, via_helper = views["direct"], views["direct-via-helper"]
    # GU4: the child chain ends at the spawn target; no frame of the awaiting side leaks in.
    for view in (direct, via_helper):
        assert view["has_parent"]
        assert view["child"][-1] is target.__code__
        assert GREENLET_SPAWN not in view["child"]
        assert awaiting_wrapper.__code__ not in view["child"]
    assert via_helper["child"][:2] == [helper.__code__, target.__code__]
    # GU6: the suspended parent is inside greenlet_spawn, awaited by the calling coroutine.
    for view in (direct, via_helper):
        assert view["parent"][0] is GREENLET_SPAWN
        assert view["parent"][1] is awaiting_wrapper.__code__
    # Nested spawning is recorded above (not a supported path); its inner chain still ends at
    # its own target.
    assert views["nested-inner"]["child"][-1] is inner.__code__
