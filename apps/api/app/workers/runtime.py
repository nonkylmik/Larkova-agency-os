"""Worker runtime: the worker's database engine, bound to Dramatiq's AsyncIO event loop.

Verified against Dramatiq 2.2.1 (``broker.py``, ``worker.py``, ``middleware/asyncio.py``):

- ``before_*`` hooks run in middleware-list order; ``after_*`` hooks run in reverse.
- ``emit_before`` re-raises only a ``MiddlewareError``; any other exception is logged and
  swallowed, and the worker would start anyway. ``emit_after`` swallows everything.
- ``Worker.start()`` emits ``before_worker_boot``, then starts the worker threads, then
  emits ``after_worker_boot``. ``Worker.stop()`` joins the worker threads and consumers
  before emitting ``after_worker_shutdown``.
- ``AsyncIO`` starts its (non-daemon) loop thread in ``before_worker_boot`` and stops it,
  with an unbounded join, in ``after_worker_shutdown``. ``EventLoopThread.run_coroutine``
  waits without a deadline.

Hence ``WorkerDatabase`` sits after ``AsyncIO`` (``install_worker_database``), creates and
verifies the engine in ``before_worker_boot`` (before any worker thread exists) and disposes
of it in ``after_worker_shutdown`` (after every worker thread has been joined, before
``AsyncIO`` stops the loop). Every boot failure is a ``WorkerDatabaseError``, a
``MiddlewareError``, so ``Worker.start()`` raises instead of running without a database.
A failed ``Worker.start()`` must be followed by ``Worker.stop()``, which ends the loop thread.

Bounded boot. The synchronous hook returns within ``BOOT_DEADLINE_SECONDS`` (15 s) wall
clock, cleanup included: engine creation and verification get the first 12 s, the last 3 s
are reserved for cleanup. The work runs under ``asyncio.wait_for`` on the loop, and the hook
waits with a plain thread wait (``Future.result(timeout)``), so it returns even if the loop
stops scheduling work. A lock-guarded handoff ensures exactly one side owns an engine: the
hook once the coroutine has published it, otherwise the coroutine.

One Worker per process. AsyncIO keeps its loop thread in a process-global variable and
installs it in ``before_worker_boot``, before any later middleware runs: a second
``Worker.start()`` in the same process replaces the first worker's loop thread, and stopping
either worker then stops the wrong one. ``WorkerDatabase`` refuses a second active instance
and ``get_worker_engine`` refuses any loop but the engine's own, but neither can undo
Dramatiq's global; the worker entrypoint (Stage 1e) must run exactly one Worker per process.

Limit: if the loop thread is blocked permanently, cleanup scheduled on it cannot run. The
engine then stays unpublished and the failure is reported, but it is not claimed to be
disposed of; ending the process is the job of the Stage 1e worker entrypoint.

Status: Stage 1c. Exercised by test-only actors only; no entrypoint or production actors.
"""

import asyncio
import enum
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from dataclasses import dataclass, field

from dramatiq.asyncio import get_event_loop_thread
from dramatiq.broker import Broker
from dramatiq.middleware import AsyncIO, Middleware, MiddlewareError
from dramatiq.worker import Worker
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.workers.database import (
    WorkerDatabaseCheckFailed,
    create_worker_engine,
    verify_worker_database,
)

logger = logging.getLogger(__name__)

# Total wall-clock bound of the boot hook, cleanup included; the last part is reserved for
# cleanup (approved Stage 1c plan: 12 s work + 3 s cleanup).
BOOT_DEADLINE_SECONDS = 15.0
BOOT_CLEANUP_RESERVE_SECONDS = 3.0
# Bound of the shutdown hook's wait for disposal.
SHUTDOWN_DISPOSE_SECONDS = 5.0

EngineFactory = Callable[[Settings], AsyncEngine]
Verifier = Callable[[AsyncEngine, Settings], Awaitable[None]]


class WorkerDatabaseError(MiddlewareError):
    """The worker database could not be made ready. Raised from ``Worker.start()``."""


class WorkerEngineUnavailable(RuntimeError):
    """The worker engine is not usable here: not ready, already disposed, or wrong loop."""


class WorkerDatabaseState(enum.Enum):
    NEW = "new"
    BOOTING = "booting"
    READY = "ready"
    FAILED = "failed"
    DISPOSED = "disposed"
    DISPOSE_FAILED = "dispose_failed"
    DISPOSE_TIMED_OUT = "dispose_timed_out"


# The one active WorkerDatabase in this process (AsyncIO's loop thread is process-global).
_active_lock = threading.Lock()
_active: "WorkerDatabase | None" = None


def _claim(database: "WorkerDatabase") -> None:
    global _active
    with _active_lock:
        if _active is not None and _active is not database:
            raise WorkerDatabaseError("Another WorkerDatabase is already active in this process")
        _active = database


def _release(database: "WorkerDatabase") -> None:
    global _active
    with _active_lock:
        if _active is database:
            _active = None


def _running_asyncio_loop() -> asyncio.AbstractEventLoop:
    """The AsyncIO middleware's loop, only if its thread is alive and the loop is running.

    Dramatiq swallows a failure to start the loop, so "a loop thread is set" is not enough.
    """
    thread = get_event_loop_thread()
    if thread is None or not thread.is_alive() or not thread.loop.is_running():
        raise WorkerDatabaseError("Dramatiq's AsyncIO event loop is not running")
    return thread.loop


@dataclass
class _Handoff:
    """Shared between the boot hook (worker main thread) and the boot coroutine (loop).

    ``lock`` is held only for a few assignments, never across an ``await``.
    """

    work_deadline: float
    lock: threading.Lock = field(default_factory=threading.Lock)
    started: bool = False
    abandoned: bool = False
    published: bool = False
    engine: AsyncEngine | None = None
    cleanup_finished: threading.Event = field(default_factory=threading.Event)


class WorkerDatabase(Middleware):
    """Creates, verifies and disposes of the worker's engine on the AsyncIO event loop.

    One instance per worker; it boots once. Install it with ``install_worker_database``.
    The keyword arguments other than ``settings`` exist for tests.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        engine_factory: EngineFactory = create_worker_engine,
        verify: Verifier = verify_worker_database,
        boot_deadline_seconds: float = BOOT_DEADLINE_SECONDS,
        cleanup_reserve_seconds: float = BOOT_CLEANUP_RESERVE_SECONDS,
        shutdown_dispose_seconds: float = SHUTDOWN_DISPOSE_SECONDS,
        _test_publish_barrier: Callable[[_Handoff], Awaitable[None]] | None = None,
        _test_before_abandon: Callable[[_Handoff], None] | None = None,
    ) -> None:
        if not 0 < cleanup_reserve_seconds < boot_deadline_seconds:
            raise ValueError("cleanup reserve must be positive and shorter than the deadline")
        if shutdown_dispose_seconds <= 0:
            raise ValueError("shutdown disposal bound must be positive")
        self._settings = settings
        self._engine_factory = engine_factory
        self._verify = verify
        self._boot_deadline = boot_deadline_seconds
        self._cleanup_reserve = cleanup_reserve_seconds
        self._shutdown_dispose = shutdown_dispose_seconds
        # Test seams for the publish/abandon race (approved plan, B3/B4). Never set in code.
        self._publish_barrier = _test_publish_barrier
        self._before_abandon = _test_before_abandon
        self._lock = threading.Lock()
        self._state = WorkerDatabaseState.NEW
        self._engine: AsyncEngine | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._cleanup_tasks: set[asyncio.Task[None]] = set()
        # Evidence for tests: the loops the engine was created and disposed of on.
        self.created_on_loop: asyncio.AbstractEventLoop | None = None
        self.disposed_on_loop: asyncio.AbstractEventLoop | None = None

    @property
    def state(self) -> WorkerDatabaseState:
        with self._lock:
            return self._state

    def _set_state(self, state: WorkerDatabaseState) -> None:
        with self._lock:
            self._state = state

    # --- Boot ----------------------------------------------------------------------------

    def before_worker_boot(self, broker: Broker, worker: Worker) -> None:
        deadline = time.monotonic() + self._boot_deadline
        with self._lock:
            if self._state is not WorkerDatabaseState.NEW:
                raise WorkerDatabaseError("A WorkerDatabase boots only once")
            self._state = WorkerDatabaseState.BOOTING
        try:
            self._check_position(broker)
            loop = _running_asyncio_loop()
            _claim(self)
        except WorkerDatabaseError:
            self._set_state(WorkerDatabaseState.FAILED)
            raise
        try:
            engine = self._boot(loop, deadline)
        except BaseException:
            self._set_state(WorkerDatabaseState.FAILED)
            _release(self)
            raise
        with self._lock:
            self._engine = engine
            self._loop = loop
            self._state = WorkerDatabaseState.READY
        logger.info("Worker database ready")

    def _check_position(self, broker: Broker) -> None:
        stack = broker.middleware
        loops = [i for i, m in enumerate(stack) if isinstance(m, AsyncIO)]
        own = [i for i, m in enumerate(stack) if m is self]
        others = [m for m in stack if isinstance(m, WorkerDatabase) and m is not self]
        if len(loops) != 1 or len(own) != 1 or own[0] < loops[0] or others:
            raise WorkerDatabaseError(
                "WorkerDatabase must be installed once, after exactly one AsyncIO middleware"
            )

    def _boot(self, loop: asyncio.AbstractEventLoop, deadline: float) -> AsyncEngine:
        """Synchronous side: submit, wait until the work deadline, then give up and clean up."""
        handoff = _Handoff(work_deadline=deadline - self._cleanup_reserve)
        try:
            future = asyncio.run_coroutine_threadsafe(self._boot_on_loop(handoff), loop)
        except RuntimeError as exc:  # loop closed in the meantime
            raise WorkerDatabaseError(
                "Dramatiq's AsyncIO event loop is not accepting work"
            ) from exc
        succeeded = False
        try:
            future.result(timeout=max(0.0, handoff.work_deadline - time.monotonic()))
            succeeded = True
        except TimeoutError:
            # Either this wait expired or the work's own wait_for did; both are a timeout.
            raise WorkerDatabaseError("Worker database boot timed out") from None
        except WorkerDatabaseCheckFailed as exc:
            raise WorkerDatabaseError(str(exc)) from exc
        except WorkerDatabaseError:
            raise
        except Exception as exc:
            raise WorkerDatabaseError(
                f"Worker database boot failed ({type(exc).__name__})"
            ) from exc
        finally:
            if not succeeded:
                self._abandon(handoff, future, loop, deadline)
        with handoff.lock:
            engine = handoff.engine if handoff.published else None
        if engine is None:  # cannot happen: the coroutine returns normally only once published
            raise WorkerDatabaseError("Worker database boot did not publish an engine")
        return engine

    async def _boot_on_loop(self, handoff: _Handoff) -> None:
        """Loop side: create and verify the engine, then publish it unless abandoned."""
        with handoff.lock:
            if handoff.abandoned:  # the hook gave up before this ran: create nothing
                handoff.cleanup_finished.set()
                return
            handoff.started = True
        engine: AsyncEngine | None = None

        async def work() -> None:
            nonlocal engine
            self.created_on_loop = asyncio.get_running_loop()
            engine = self._engine_factory(self._settings)
            await self._verify(engine, self._settings)

        try:
            remaining = handoff.work_deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            await asyncio.wait_for(work(), timeout=remaining)
            if self._publish_barrier is not None:
                await self._publish_barrier(handoff)
        except BaseException:
            await self._cleanup(engine, handoff)
            raise
        with handoff.lock:
            if not handoff.abandoned:
                handoff.engine = engine
                handoff.published = True
                return
        # The hook gave up while this finished: the coroutine owns the engine.
        await self._cleanup(engine, handoff)

    async def _cleanup(self, engine: AsyncEngine | None, handoff: _Handoff) -> None:
        """Dispose of an unpublished engine; shielded so a cancellation cannot interrupt it."""
        if engine is None:
            handoff.cleanup_finished.set()
            return
        task = asyncio.get_running_loop().create_task(
            self._dispose_bounded(engine, self._cleanup_reserve)
        )
        self._cleanup_tasks.add(task)

        def finished(done: "asyncio.Task[None]") -> None:
            self._cleanup_tasks.discard(done)
            handoff.cleanup_finished.set()

        task.add_done_callback(finished)
        await asyncio.shield(task)

    async def _dispose_bounded(self, engine: AsyncEngine, seconds: float) -> None:
        try:
            await asyncio.wait_for(engine.dispose(), timeout=seconds)
        except Exception as exc:
            logger.error("Worker database engine disposal failed (%s)", type(exc).__name__)

    def _abandon(
        self,
        handoff: _Handoff,
        future: "Future[None]",
        loop: asyncio.AbstractEventLoop,
        deadline: float,
    ) -> None:
        """The hook gives up: decide under the lock who owns the engine, then clean up."""
        if self._before_abandon is not None:
            self._before_abandon(handoff)
        with handoff.lock:
            handoff.abandoned = True
            started = handoff.started
            engine = handoff.engine if handoff.published else None
            handoff.engine = None
            handoff.published = False
        future.cancel()

        def remaining() -> float:
            return max(0.0, deadline - time.monotonic())

        if engine is not None:
            # Published just as the hook gave up: the hook owns it and disposes of it.
            confirmed = self._dispose_from_hook(engine, loop, remaining())
        elif not started:
            # The coroutine never began; if it ever runs it sees `abandoned` and creates nothing.
            confirmed = True
        else:
            confirmed = handoff.cleanup_finished.wait(remaining())
        if not confirmed:
            logger.error(
                "Worker database boot clean-up was not confirmed before the deadline; "
                "the engine was never published"
            )

    def _dispose_from_hook(
        self, engine: AsyncEngine, loop: asyncio.AbstractEventLoop, seconds: float
    ) -> bool:
        try:
            done = asyncio.run_coroutine_threadsafe(self._dispose_bounded(engine, seconds), loop)
        except RuntimeError:
            return False
        try:
            done.result(timeout=seconds)
        except Exception:
            return False
        return True

    # --- Shutdown ------------------------------------------------------------------------

    def after_worker_shutdown(self, broker: Broker, worker: Worker) -> None:
        with self._lock:
            engine, loop = self._engine, self._loop
            self._engine = None  # unreachable from here on, whatever happens next
        try:
            if engine is None or loop is None:
                return
            self._set_state(self._dispose_at_shutdown(engine, loop))
        finally:
            _release(self)

    def _dispose_at_shutdown(
        self, engine: AsyncEngine, loop: asyncio.AbstractEventLoop
    ) -> WorkerDatabaseState:
        if not loop.is_running():
            logger.error("Worker database engine not disposed: the event loop is not running")
            return WorkerDatabaseState.DISPOSE_FAILED
        try:
            done = asyncio.run_coroutine_threadsafe(self._dispose_on_loop(engine, loop), loop)
        except RuntimeError:
            logger.error("Worker database engine not disposed: the event loop is closed")
            return WorkerDatabaseState.DISPOSE_FAILED
        try:
            done.result(timeout=self._shutdown_dispose)
        except TimeoutError:
            if done.done():
                logger.error("Worker database engine disposal failed (TimeoutError)")
                return WorkerDatabaseState.DISPOSE_FAILED
            # Not cancelled: it may still finish while the loop runs. Not claimed as disposed.
            logger.error(
                "Worker database engine disposal not confirmed within %.1f s",
                self._shutdown_dispose,
            )
            return WorkerDatabaseState.DISPOSE_TIMED_OUT
        except Exception as exc:
            logger.error("Worker database engine disposal failed (%s)", type(exc).__name__)
            return WorkerDatabaseState.DISPOSE_FAILED
        return WorkerDatabaseState.DISPOSED

    async def _dispose_on_loop(self, engine: AsyncEngine, loop: asyncio.AbstractEventLoop) -> None:
        running = asyncio.get_running_loop()
        if running is not loop:
            raise WorkerDatabaseError(
                "The worker engine must be disposed of on the loop that created it"
            )
        self.disposed_on_loop = running
        await engine.dispose()


def install_worker_database(broker: Broker, database: WorkerDatabase) -> WorkerDatabase:
    """Insert ``database`` directly after the broker's ``AsyncIO`` middleware.

    Refuses unless the broker has exactly one ``AsyncIO``, no ``WorkerDatabase`` yet, and
    ``database`` has never booted. The Stage 1e entrypoint will use this same function.
    """
    if sum(isinstance(m, AsyncIO) for m in broker.middleware) != 1:
        raise WorkerDatabaseError("The broker must have exactly one AsyncIO middleware")
    if any(isinstance(m, WorkerDatabase) for m in broker.middleware):
        raise WorkerDatabaseError("The broker already has a WorkerDatabase")
    if database.state is not WorkerDatabaseState.NEW:
        raise WorkerDatabaseError("This WorkerDatabase has already been used")
    broker.add_middleware(database, after=AsyncIO)
    return database


def get_worker_engine() -> AsyncEngine:
    """The worker's engine, for code running on the worker's event loop only.

    Raises ``WorkerEngineUnavailable`` before the worker database is ready, after it has
    failed or been disposed of, outside an event loop (e.g. from a worker thread) and on
    any loop other than the one the engine was created on.
    """
    with _active_lock:
        active = _active
    if active is None:
        raise WorkerEngineUnavailable("The worker database is not active")
    with active._lock:
        engine, loop = active._engine, active._loop
    if engine is None or loop is None:
        raise WorkerEngineUnavailable("The worker engine is not ready or has been disposed of")
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        raise WorkerEngineUnavailable(
            "The worker engine is only usable on the worker's event loop"
        ) from None
    if running is not loop:
        raise WorkerEngineUnavailable("The worker engine is only usable on the worker's event loop")
    return engine
