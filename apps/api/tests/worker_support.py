"""Test-only helpers for the worker runtime (S1-D4). Never imported by application code.

- ``EngineSpy``: an engine factory that wraps ``create_worker_engine`` and records where
  and when engines are created and disposed of, into a shared ``EventLog``.
- ``running_worker``: starts an in-process Dramatiq ``Worker`` and **always** calls
  ``stop()``, also when ``start()`` raised (the approved rule for a failed boot).
- ``assert_event_loop_terminated``: the AsyncIO loop thread is gone, not merely stopped.
"""

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from dramatiq import Worker
from dramatiq.asyncio import EventLoopThread, get_event_loop_thread
from dramatiq.broker import Broker
from dramatiq.middleware import Middleware
from sqlalchemy.ext.asyncio import AsyncEngine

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


def assert_event_loop_terminated() -> None:
    assert get_event_loop_thread() is None, "AsyncIO's global loop thread is still set"
    assert wait_for(lambda: not event_loop_threads(), 5.0), "an event-loop thread is alive"
