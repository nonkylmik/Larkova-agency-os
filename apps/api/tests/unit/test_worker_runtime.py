"""Unit tests: worker settings, engine options and the WorkerDatabase lifecycle (Stage 1c).

No database is contacted: these tests inject a verifier that does nothing, and
``create_async_engine`` opens no connection until first use. Each worker runs on Dramatiq's
``StubBroker`` with the production middleware stack and is always stopped, also after a
failed start. The live behaviour against PostgreSQL and Redis is in
``tests/integration/test_worker_runtime.py``.
"""

import asyncio
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import dramatiq
import pytest
from dramatiq import Worker
from dramatiq.asyncio import EventLoopThread, get_event_loop_thread
from dramatiq.brokers.stub import StubBroker
from dramatiq.middleware import AsyncIO, Middleware, Retries, TimeLimit
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import APP_DB_ROLE, Settings
from app.workers import database as worker_database
from app.workers.broker import task_broker_middleware
from app.workers.runtime import (
    BOOT_CLEANUP_RESERVE_SECONDS,
    BOOT_DEADLINE_SECONDS,
    SHUTDOWN_DISPOSE_SECONDS,
    WorkerDatabase,
    WorkerDatabaseError,
    WorkerDatabaseState,
    WorkerEngineUnavailable,
    get_worker_engine,
    install_worker_database,
)
from tests.conftest import TEST_DB_PASSWORD
from tests.worker_support import (
    CoroutineTracker,
    EngineSpy,
    EventLog,
    assert_event_loop_terminated,
    coroutine_tracker,
    event_loop_threads,
    running_worker,
    wait_for,
)

# Scheduling tolerance on top of a bounded wait (approved plan: "subject only to the
# explicitly tested scheduling tolerance").
TOLERANCE_SECONDS = 0.5


async def _no_verify(engine: AsyncEngine, settings: Settings) -> None:
    return None


__all__ = ["coroutine_tracker"]  # the tracker fixture, imported for this module


@pytest.fixture(autouse=True)
def _no_leaked_event_loop(coroutine_tracker: CoroutineTracker) -> Iterator[None]:
    assert get_event_loop_thread() is None and not event_loop_threads()
    baseline = threading.active_count()
    yield
    assert_event_loop_terminated()
    coroutine_tracker.assert_clean()  # nothing dropped unstarted or cut off
    assert wait_for(lambda: threading.active_count() <= baseline, 5.0), "threads leaked"


def _broker() -> StubBroker:
    return StubBroker(middleware=task_broker_middleware())


def _queue() -> str:
    return f"u-{uuid.uuid4().hex[:12]}"


# --- Settings ---------------------------------------------------------------------------


def test_worker_setting_defaults(settings: Settings) -> None:
    assert settings.worker_threads == 2
    assert settings.worker_statement_timeout_ms == 5000
    assert settings.worker_idle_in_transaction_timeout_ms == 10000


@pytest.mark.parametrize(
    "overrides",
    [
        {"worker_threads": 0},
        {"worker_threads": 17},
        {"worker_statement_timeout_ms": 99},
        {"worker_statement_timeout_ms": 5001},  # ADR-009: 5 s is a ceiling
        {"worker_idle_in_transaction_timeout_ms": 99},
        {"worker_idle_in_transaction_timeout_ms": 10001},
    ],
)
def test_worker_settings_are_validated(overrides: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            app_env="test",
            postgres_app_password=TEST_DB_PASSWORD,
            **overrides,  # type: ignore[arg-type]
        )


def test_timeouts_accept_their_ceilings() -> None:
    at_ceiling = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="test",
        postgres_app_password=TEST_DB_PASSWORD,
        worker_statement_timeout_ms=5000,
        worker_idle_in_transaction_timeout_ms=10000,
    )
    assert at_ceiling.worker_statement_timeout_ms == 5000
    assert at_ceiling.worker_idle_in_transaction_timeout_ms == 10000


def test_boot_bounds_are_the_approved_values() -> None:
    assert BOOT_DEADLINE_SECONDS == 15.0  # total hook time, cleanup included
    assert BOOT_CLEANUP_RESERVE_SECONDS == 3.0  # so the work gets 12 s
    assert SHUTDOWN_DISPOSE_SECONDS == 5.0


@pytest.mark.parametrize("reserve", [0.0, 15.0, 20.0])
def test_cleanup_reserve_must_fit_inside_the_deadline(settings: Settings, reserve: float) -> None:
    with pytest.raises(ValueError):
        WorkerDatabase(settings, cleanup_reserve_seconds=reserve)


# --- Engine options -----------------------------------------------------------------------


@pytest.mark.parametrize("threads", [1, 2, 3])
def test_worker_engine_options(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, threads: int
) -> None:
    captured: dict[str, Any] = {}

    def capture(url: object, **kwargs: Any) -> str:
        captured.update(kwargs, url=url)
        return "engine"

    monkeypatch.setattr(worker_database, "create_async_engine", capture)
    worker_database.create_worker_engine(settings.model_copy(update={"worker_threads": threads}))

    assert captured["url"].username == APP_DB_ROLE  # the API's role, nothing else
    assert captured["isolation_level"] == "READ COMMITTED"  # D30, set explicitly
    assert captured["pool_size"] == threads * 2  # ADR-009
    assert captured["max_overflow"] == 0
    assert captured["hide_parameters"] is True
    assert captured["pool_pre_ping"] is True
    assert captured["connect_args"] == {
        "timeout": 5.0,
        # D16: per connection, never on the role.
        "server_settings": {
            "statement_timeout": "5000",
            "idle_in_transaction_session_timeout": "10000",
            "application_name": "larkova-worker",
        },
    }


def test_worker_engine_opens_no_connection(settings: Settings) -> None:
    engine = worker_database.create_worker_engine(settings)
    assert engine.sync_engine.pool.size() == 4
    assert engine.sync_engine.pool.checkedout() == 0
    asyncio.run(engine.dispose())


# --- Middleware stack and installation ----------------------------------------------------


def test_task_broker_middleware_is_retries_time_limit_then_asyncio() -> None:
    first, second = task_broker_middleware(), task_broker_middleware()
    assert [type(m) for m in first] == [Retries, TimeLimit, AsyncIO]
    assert first[0].max_retries == 0
    assert all(a is not b for a, b in zip(first, second, strict=True))  # fresh instances


def test_install_puts_the_database_directly_after_asyncio(settings: Settings) -> None:
    broker = _broker()
    database = install_worker_database(broker, WorkerDatabase(settings))
    types = [type(m) for m in broker.middleware]
    assert types == [Retries, TimeLimit, AsyncIO, WorkerDatabase]
    assert broker.middleware[3] is database


def test_install_refuses_without_exactly_one_asyncio(settings: Settings) -> None:
    with pytest.raises(WorkerDatabaseError, match="exactly one AsyncIO"):
        install_worker_database(
            StubBroker(middleware=[Retries(max_retries=0)]), WorkerDatabase(settings)
        )
    with pytest.raises(WorkerDatabaseError, match="exactly one AsyncIO"):
        install_worker_database(
            StubBroker(middleware=[*task_broker_middleware(), AsyncIO()]),
            WorkerDatabase(settings),
        )


def test_install_refuses_a_second_database(settings: Settings) -> None:
    broker = _broker()
    install_worker_database(broker, WorkerDatabase(settings))
    with pytest.raises(WorkerDatabaseError, match="already has"):
        install_worker_database(broker, WorkerDatabase(settings))


def test_a_database_boots_only_once(settings: Settings) -> None:
    broker = _broker()
    database = install_worker_database(broker, WorkerDatabase(settings, verify=_no_verify))
    with running_worker(broker):
        pass
    assert database.state is WorkerDatabaseState.DISPOSED
    with pytest.raises(WorkerDatabaseError, match="already been used"):
        install_worker_database(_broker(), database)
    again = _broker()
    again.add_middleware(database, after=AsyncIO)  # bypassing the install check
    with pytest.raises(WorkerDatabaseError, match="boots only once"), running_worker(again):
        pass


# --- Lifecycle and accessor rules ---------------------------------------------------------


def test_engine_lifecycle_and_accessor_rules(settings: Settings) -> None:
    spy = EngineSpy()
    broker = _broker()
    database = install_worker_database(
        broker, WorkerDatabase(settings, engine_factory=spy, verify=_no_verify)
    )
    queue = _queue()
    seen: dict[str, Any] = {}

    @dramatiq.actor(broker=broker, queue_name=queue, actor_name=f"{queue}-async")
    async def on_loop() -> None:
        seen["engine"] = get_worker_engine()
        seen["loop"] = asyncio.get_running_loop()
        seen["thread"] = threading.current_thread()

    @dramatiq.actor(broker=broker, queue_name=queue, actor_name=f"{queue}-sync")
    def on_worker_thread() -> None:
        try:
            get_worker_engine()
        except WorkerEngineUnavailable as exc:
            seen["worker_thread_error"] = exc

    with pytest.raises(WorkerEngineUnavailable, match="not active"):
        get_worker_engine()  # before initialization
    assert database.state is WorkerDatabaseState.NEW

    with running_worker(broker, threads=2):
        assert database.state is WorkerDatabaseState.READY
        loop_thread = get_event_loop_thread()
        assert loop_thread is not None
        on_loop.send()
        on_worker_thread.send()
        assert wait_for(lambda: "engine" in seen and "worker_thread_error" in seen), seen

        assert seen["engine"] is spy.created[0]
        assert seen["loop"] is loop_thread.loop is database.created_on_loop
        assert seen["thread"] is loop_thread  # async actors run on the event-loop thread

        with pytest.raises(WorkerEngineUnavailable, match="event loop"):
            get_worker_engine()  # from this (non-loop) thread

        other_loop_error: list[BaseException] = []

        async def on_another_loop() -> None:
            get_worker_engine()

        def run_elsewhere() -> None:
            try:
                asyncio.run(on_another_loop())
            except WorkerEngineUnavailable as exc:
                other_loop_error.append(exc)

        elsewhere = threading.Thread(target=run_elsewhere)
        elsewhere.start()
        elsewhere.join(5)
        assert other_loop_error, "a different event loop must not get the worker engine"

    assert database.state is WorkerDatabaseState.DISPOSED
    assert database.disposed_on_loop is database.created_on_loop is seen["loop"]
    assert spy.dispose_calls == 1
    with pytest.raises(WorkerEngineUnavailable, match="not active"):
        get_worker_engine()  # after disposal


def test_disposal_refuses_any_other_loop(settings: Settings) -> None:
    database = WorkerDatabase(settings)
    engine = worker_database.create_worker_engine(settings)
    creating_loop = asyncio.new_event_loop()
    try:
        with pytest.raises(WorkerDatabaseError, match="loop that created it"):
            asyncio.run(database._dispose_on_loop(engine, creating_loop))
    finally:
        creating_loop.close()
        asyncio.run(engine.dispose())


def test_misordered_middleware_refuses_to_boot(settings: Settings) -> None:
    spy = EngineSpy()
    broker = _broker()
    database = WorkerDatabase(settings, engine_factory=spy, verify=_no_verify)
    broker.add_middleware(database, before=AsyncIO)  # raw, bypassing install
    queue = _queue()
    ran: list[int] = []

    @dramatiq.actor(broker=broker, queue_name=queue, actor_name=f"{queue}-never")
    async def never() -> None:
        ran.append(1)

    never.send()
    with (
        pytest.raises(WorkerDatabaseError, match="after exactly one AsyncIO"),
        running_worker(broker),
    ):
        pass
    time.sleep(0.2)
    assert ran == [] and spy.created == []
    assert database.state is WorkerDatabaseState.FAILED


def test_missing_asyncio_refuses_to_boot(settings: Settings) -> None:
    broker = StubBroker(middleware=[Retries(max_retries=0)])
    database = WorkerDatabase(settings, verify=_no_verify)
    broker.add_middleware(database)
    with pytest.raises(WorkerDatabaseError), running_worker(broker):
        pass
    assert database.state is WorkerDatabaseState.FAILED


def test_a_swallowed_asyncio_start_failure_still_fails_the_boot(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dramatiq logs and swallows AsyncIO's own start failure; the worker must not start."""

    def failing_start(self: EventLoopThread, *, timeout: float | None = None) -> None:
        self.loop.close()
        raise RuntimeError("forced event-loop start failure")

    monkeypatch.setattr(EventLoopThread, "start", failing_start)
    spy = EngineSpy()
    broker = _broker()
    database = install_worker_database(
        broker, WorkerDatabase(settings, engine_factory=spy, verify=_no_verify)
    )
    with (
        pytest.raises(WorkerDatabaseError, match="event loop is not running"),
        running_worker(broker),
    ):
        pass
    assert spy.created == []
    assert database.state is WorkerDatabaseState.FAILED


def test_only_one_active_database_per_process(settings: Settings) -> None:
    """The duplicate-WorkerDatabase guard: a second instance refuses while one is active.

    This verifies the guard only. It does NOT show that several real Worker instances can
    safely share a process; they cannot. A second ``Worker.start()`` in the same process
    makes Dramatiq's AsyncIO replace its process-global loop thread before any later
    middleware runs, so the hook is called directly here. Enforcing exactly one Worker per
    process before starting it is the Stage 1e entrypoint's job (see app.workers.runtime).
    """
    first_broker, second_broker = _broker(), _broker()
    first = install_worker_database(first_broker, WorkerDatabase(settings, verify=_no_verify))
    second = install_worker_database(second_broker, WorkerDatabase(settings, verify=_no_verify))
    with running_worker(first_broker):
        with pytest.raises(WorkerDatabaseError, match="already active"):
            second.before_worker_boot(second_broker, None)  # type: ignore[arg-type]
        assert second.state is WorkerDatabaseState.FAILED
        assert first.state is WorkerDatabaseState.READY
    assert first.state is WorkerDatabaseState.DISPOSED


def test_a_disposal_failure_still_clears_the_engine_and_stops_the_loop(
    settings: Settings,
) -> None:
    async def failing() -> None:
        raise RuntimeError("forced disposal failure")

    spy = EngineSpy(after_dispose=failing)
    broker = _broker()
    database = install_worker_database(
        broker, WorkerDatabase(settings, engine_factory=spy, verify=_no_verify)
    )
    with running_worker(broker):
        assert database.state is WorkerDatabaseState.READY
    assert database.state is WorkerDatabaseState.DISPOSE_FAILED
    with pytest.raises(WorkerEngineUnavailable):
        get_worker_engine()


# --- Bounded boot: the publish/abandon handoff (B3, B4) -----------------------------------


def test_b3_published_at_the_boundary_is_disposed_by_the_hook_exactly_once(
    settings: Settings,
) -> None:
    """The coroutine publishes just as the hook gives up: the hook owns and disposes it."""
    hook_gave_up = threading.Event()

    async def publish_after_the_hook_gives_up(handoff: Any) -> None:
        while not hook_gave_up.is_set():  # noqa: ASYNC110 - cross-thread flag, polled
            await asyncio.sleep(0.01)

    def let_the_coroutine_publish_first(handoff: Any) -> None:
        hook_gave_up.set()
        assert wait_for(lambda: handoff.published, 2.0), "coroutine did not publish"

    spy = EngineSpy()
    broker = _broker()
    database = install_worker_database(
        broker,
        WorkerDatabase(
            settings,
            engine_factory=spy,
            verify=_no_verify,
            boot_deadline_seconds=2.0,
            cleanup_reserve_seconds=1.0,
            _test_publish_barrier=publish_after_the_hook_gives_up,
            _test_before_abandon=let_the_coroutine_publish_first,
        ),
    )
    started = time.monotonic()
    with pytest.raises(WorkerDatabaseError, match="timed out"), running_worker(broker):
        pass
    assert time.monotonic() - started <= 2.0 + TOLERANCE_SECONDS
    assert len(spy.created) == 1
    assert spy.dispose_calls == 1  # exactly once: by the hook, never also by the coroutine
    assert database.state is WorkerDatabaseState.FAILED


def test_b4_finished_after_abandonment_is_disposed_by_the_coroutine(settings: Settings) -> None:
    """The coroutine completes after the hook gave up: it sees `abandoned` and disposes."""

    async def finish_despite_cancellation(handoff: Any) -> None:
        try:
            while not handoff.abandoned:  # noqa: ASYNC110 - cross-thread flag, polled
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            pass  # simulate work that completes regardless of the cancellation

    spy = EngineSpy()
    broker = _broker()
    database = install_worker_database(
        broker,
        WorkerDatabase(
            settings,
            engine_factory=spy,
            verify=_no_verify,
            boot_deadline_seconds=2.0,
            cleanup_reserve_seconds=1.0,
            _test_publish_barrier=finish_despite_cancellation,
        ),
    )
    started = time.monotonic()
    with pytest.raises(WorkerDatabaseError, match="timed out"), running_worker(broker):
        pass
    assert time.monotonic() - started <= 2.0 + TOLERANCE_SECONDS
    assert len(spy.created) == 1 and spy.dispose_calls == 1
    dispose = spy.events.first("engine.dispose")
    assert dispose.details["loop"] is database.created_on_loop  # disposed of on its own loop
    assert database.state is WorkerDatabaseState.FAILED
    with pytest.raises(WorkerEngineUnavailable):
        get_worker_engine()


def test_b7_a_task_created_but_not_started_before_abandonment_exits_cleanly(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, coroutine_tracker: CoroutineTracker
) -> None:
    """The remaining window: the boot task exists but has not run when the hook gives up.

    The loop is kept busy right after the task is created (its first step is queued), so
    the hook gives up while the task is unstarted. The hook does not cancel it; when the
    loop resumes, the task's first step runs before AsyncIO's stop request, sees
    `abandoned` and creates nothing. Nothing is dropped and no engine exists.
    """
    from app.workers import runtime

    original_begin = runtime._LoopCall._begin

    def begin_then_block(self: Any, make: Any) -> None:
        original_begin(self, make)
        time.sleep(1.5)  # the loop is busy: the new task's first step stays queued

    monkeypatch.setattr(runtime._LoopCall, "_begin", begin_then_block)
    at_abandon: dict[str, Any] = {}

    def record(handoff: Any) -> None:
        at_abandon.update(
            started=handoff.started, boot_coroutines=len(coroutine_tracker.coroutines)
        )

    spy = EngineSpy()
    broker = _broker()
    database = install_worker_database(
        broker,
        WorkerDatabase(
            settings,
            engine_factory=spy,
            verify=_no_verify,
            boot_deadline_seconds=1.0,
            cleanup_reserve_seconds=0.3,
            _test_before_abandon=record,
        ),
    )
    started = time.monotonic()
    with pytest.raises(WorkerDatabaseError, match="timed out"), running_worker(broker):
        pass
    # The task existed (its coroutine was created) but had not started when the hook gave up.
    assert at_abandon == {"started": False, "boot_coroutines": 1}
    assert time.monotonic() - started >= 1.5  # stop() waited for the busy loop
    assert spy.created == [] and spy.dispose_calls == 0  # no engine, no disposal
    assert database.state is WorkerDatabaseState.FAILED
    # The autouse check then requires that coroutine to have run to completion.


class _BlockLoop(Middleware):
    """Blocks the AsyncIO loop for a while as the boot hook submits its work."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def before_worker_boot(self, broker: Any, worker: Any) -> None:
        if self.seconds:
            thread = get_event_loop_thread()
            assert thread is not None
            thread.loop.call_soon_threadsafe(time.sleep, self.seconds)


# Boot deadline 0.6 s with 0.2 s reserved for cleanup: the hook gives up at 0.4 s. The grid
# places loop scheduling (a blocked loop) and boot completion (verification time) before,
# at and after that moment, so abandonment races both the creation of the boot task and
# its completion. Anchors (no block, no wait / a 1 s wait) guarantee both outcomes occur.
_RACE_LOOP_BLOCKS = (0.0, 0.2, 0.39, 0.41)
_RACE_VERIFY_SECONDS = (0.0, 0.19, 0.21, 0.39, 0.41, 1.0)
_RACE_ROUNDS = 2


def test_b8_repeated_race_between_abandonment_and_loop_scheduling_or_completion(
    settings: Settings, coroutine_tracker: CoroutineTracker
) -> None:
    """Repeated race: caller abandonment vs. loop scheduling, task start-up and completion.

    For every run: exactly one owner disposes of each engine created (no double disposal,
    no leak); nothing is published after abandonment; every submitted coroutine has run to
    completion once Worker.stop() returns; the synchronous hook never waits beyond its
    deadline (plus the tested tolerance).
    """
    outcomes: dict[str, int] = {"ready": 0, "abandoned": 0}
    for _ in range(_RACE_ROUNDS):
        for block in _RACE_LOOP_BLOCKS:
            for verify_seconds in _RACE_VERIFY_SECONDS:

                async def slow_verify(
                    engine: AsyncEngine, settings: Settings, wait: float = verify_seconds
                ) -> None:
                    await asyncio.sleep(wait)

                spy = EngineSpy()
                abandoned_handoffs: list[Any] = []
                broker = _broker()
                database = install_worker_database(
                    broker,
                    WorkerDatabase(
                        settings,
                        engine_factory=spy,
                        verify=slow_verify,
                        boot_deadline_seconds=0.6,
                        cleanup_reserve_seconds=0.2,
                        _test_before_abandon=abandoned_handoffs.append,
                    ),
                )
                broker.add_middleware(_BlockLoop(block), after=AsyncIO)
                worker = Worker(broker, worker_threads=1, worker_timeout=50)
                started = time.monotonic()
                try:
                    try:
                        worker.start()
                        ready = True
                    except WorkerDatabaseError:
                        ready = False
                    elapsed = time.monotonic() - started
                    if ready:
                        assert database.state is WorkerDatabaseState.READY
                        assert database._engine is spy.created[0]
                finally:
                    worker.stop()

                case = f"block={block} verify={verify_seconds}"
                # 5. The synchronous caller never waits beyond its deadline.
                assert elapsed <= 0.6 + TOLERANCE_SECONDS, (case, elapsed)
                # 3. Nothing left behind after Worker.stop(): no loop thread, and every
                #    submitted coroutine ran to completion (none unstarted or cut off).
                assert_event_loop_terminated()
                coroutine_tracker.assert_clean()
                with pytest.raises(WorkerEngineUnavailable):
                    get_worker_engine()
                if ready:
                    outcomes["ready"] += 1
                    # 1 and 4. Published once, then disposed of once, by shutdown only.
                    assert not abandoned_handoffs, case
                    assert len(spy.created) == 1 and spy.dispose_calls == 1, case
                    assert database.state is WorkerDatabaseState.DISPOSED, case
                else:
                    outcomes["abandoned"] += 1
                    assert database.state is WorkerDatabaseState.FAILED, case
                    # 2. Nothing published after abandonment, not even by a late finisher.
                    (handoff,) = abandoned_handoffs
                    assert handoff.abandoned and not handoff.published, case
                    assert handoff.engine is None and database._engine is None, case
                    # 1 and 4. Each engine created had exactly one owner and was disposed
                    #    of exactly once (by the hook or by the coroutine, never both).
                    assert len(spy.created) <= 1, case
                    assert spy.dispose_calls == len(spy.created), case
    assert outcomes["ready"] > 0 and outcomes["abandoned"] > 0, outcomes


def test_shared_event_log_is_ordered_across_threads() -> None:
    log = EventLog()
    log.add("a")
    threading.Thread(target=log.add, args=("b",)).start()
    assert wait_for(lambda: log.names() == ["a", "b"])


# --- API boundary ---------------------------------------------------------------------------


def test_the_api_never_loads_the_worker_runtime() -> None:
    """In a fresh interpreter, building the API imports neither worker database module."""
    code = (
        "import sys, app.main; app.main.create_app; "
        "bad = [m for m in ('app.workers.runtime', 'app.workers.database') if m in sys.modules]; "
        "assert not bad, bad"
    )
    result = subprocess.run(  # noqa: S603 - constant code, this interpreter
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
