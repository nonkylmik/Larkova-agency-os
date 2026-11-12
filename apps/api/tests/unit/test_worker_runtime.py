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
from dramatiq.asyncio import EventLoopThread, get_event_loop_thread
from dramatiq.brokers.stub import StubBroker
from dramatiq.middleware import AsyncIO, Retries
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
    EngineSpy,
    EventLog,
    assert_event_loop_terminated,
    event_loop_threads,
    running_worker,
    wait_for,
)

# Scheduling tolerance on top of a bounded wait (approved plan: "subject only to the
# explicitly tested scheduling tolerance").
TOLERANCE_SECONDS = 0.5


async def _no_verify(engine: AsyncEngine, settings: Settings) -> None:
    return None


@pytest.fixture(autouse=True)
def _no_leaked_event_loop() -> Iterator[None]:
    assert get_event_loop_thread() is None and not event_loop_threads()
    baseline = threading.active_count()
    yield
    assert_event_loop_terminated()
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
        {"worker_statement_timeout_ms": 10001},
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


def test_task_broker_middleware_is_retries_then_asyncio() -> None:
    first, second = task_broker_middleware(), task_broker_middleware()
    assert [type(m) for m in first] == [Retries, AsyncIO]
    assert first[0].max_retries == 0
    assert all(a is not b for a, b in zip(first, second, strict=True))  # fresh instances


def test_install_puts_the_database_directly_after_asyncio(settings: Settings) -> None:
    broker = _broker()
    database = install_worker_database(broker, WorkerDatabase(settings))
    types = [type(m) for m in broker.middleware]
    assert types == [Retries, AsyncIO, WorkerDatabase]
    assert broker.middleware[2] is database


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
    """A second WorkerDatabase refuses to boot while one is active.

    Its hook is called directly: a second ``Worker.start()`` in the same process would make
    Dramatiq's AsyncIO replace its process-global loop thread before any later middleware
    runs (a Dramatiq limitation: one Worker per process; see app.workers.runtime).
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
