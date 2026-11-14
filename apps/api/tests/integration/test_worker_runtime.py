"""Integration tests: the worker runtime against real PostgreSQL and Redis (Stage 1c, C5).

Every actor here is a test-only harness actor (S1-D4) on a fresh queue, declared with an
explicit broker. Tests marked ``broker`` run twice: on Dramatiq's ``StubBroker`` and on the
real ``RedisBroker`` from ``create_task_broker``, both with ``task_broker_middleware()`` and
an in-process ``Worker`` (C5; the same tests run on the Windows host and in Linux).

Every worker is stopped, also after a failed start; after each test no event-loop thread,
no extra thread and no ``larkova-worker`` database connection may remain.
"""

import asyncio
import logging
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

import dramatiq
import pytest
from dramatiq import Worker
from dramatiq.asyncio import get_event_loop_thread
from dramatiq.broker import Broker
from dramatiq.brokers.stub import StubBroker
from dramatiq.middleware import AsyncIO, Middleware, Retries, TimeLimit
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from app.core.config import APP_DB_ROLE, Settings
from app.database.models import RLS_ENFORCED_TABLES
from app.database.session import create_engine
from app.workers.broker import create_task_broker, task_broker_middleware
from app.workers.database import (
    WORKER_APPLICATION_NAME,
    WORKER_CONNECT_TIMEOUT_SECONDS,
    create_worker_engine,
)
from app.workers.runtime import (
    WorkerDatabase,
    WorkerDatabaseError,
    WorkerDatabaseState,
    WorkerEngineUnavailable,
    get_worker_engine,
    install_worker_database,
)
from tests.integration.conftest import admin_engine
from tests.worker_support import (
    CoroutineTracker,
    EngineSpy,
    EventLog,
    LifecycleRecorder,
    assert_event_loop_terminated,
    coroutine_tracker,
    event_loop_threads,
    running_worker,
    wait_for,
)

TOLERANCE_SECONDS = 0.5  # scheduling tolerance on top of every bounded wait


# --- Fixtures and helpers -----------------------------------------------------------------


async def _count_worker_connections(settings: Settings) -> int:
    engine = admin_engine(settings)
    try:
        async with engine.connect() as conn:
            return int(
                await conn.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE application_name = :name AND datname = current_database()"
                    ),
                    {"name": WORKER_APPLICATION_NAME},
                )
            )
    finally:
        await engine.dispose()


def worker_connections(settings: Settings) -> int:
    return asyncio.run(_count_worker_connections(settings))


__all__ = ["coroutine_tracker"]  # the tracker fixture, imported for this module


@pytest.fixture(autouse=True)
def _nothing_left_running(
    live_settings: Settings, coroutine_tracker: CoroutineTracker
) -> Iterator[None]:
    assert get_event_loop_thread() is None and not event_loop_threads()
    baseline = threading.active_count()
    yield
    assert_event_loop_terminated()
    coroutine_tracker.assert_clean()  # nothing dropped unstarted or cut off
    assert wait_for(lambda: threading.active_count() <= baseline, 5.0), "threads leaked"
    assert wait_for(lambda: worker_connections(live_settings) == 0, 5.0), (
        "a larkova-worker database connection is still open"
    )


@pytest.fixture
def queue() -> str:
    return f"w-{uuid.uuid4().hex[:12]}"


@pytest.fixture(params=["stub", "redis"])
def broker(request: pytest.FixtureRequest, live_settings: Settings, queue: str) -> Iterator[Broker]:
    if request.param == "stub":
        stub = StubBroker(middleware=task_broker_middleware())
        yield stub
        stub.close()
        return
    if live_settings.task_broker_password_file is None:
        pytest.fail("integration tests need TASK_BROKER_PASSWORD_FILE (see secrets/README.md)")
    redis_broker = create_task_broker(live_settings)
    try:
        yield redis_broker
    finally:
        redis_broker.flush(queue)  # test clean-up: DEL of this test's queue keys only
        redis_broker.close()
        redis_broker.client.close()


@pytest.fixture
def stub_broker() -> Iterator[StubBroker]:
    stub = StubBroker(middleware=task_broker_middleware())
    yield stub
    stub.close()


def test_both_brokers_have_the_same_middleware_stack(live_settings: Settings) -> None:
    redis_broker = create_task_broker(live_settings)
    try:
        stub = StubBroker(middleware=task_broker_middleware())
        assert [type(m) for m in stub.middleware] == [type(m) for m in redis_broker.middleware]
        assert [type(m) for m in stub.middleware] == [Retries, TimeLimit, AsyncIO]
    finally:
        redis_broker.close()
        redis_broker.client.close()


# --- C5: async actors on the worker loop, per-connection settings -----------------------------

_CONNECTION_FACTS = (
    "SELECT current_user AS role, "
    "current_setting('transaction_isolation') AS isolation, "
    "current_setting('statement_timeout') AS statement_timeout, "
    "current_setting('idle_in_transaction_session_timeout') AS idle_timeout, "
    "current_setting('application_name') AS application_name, "
    "(SELECT source FROM pg_settings WHERE name = 'statement_timeout') AS statement_source, "
    "(SELECT source FROM pg_settings WHERE name = 'idle_in_transaction_session_timeout') "
    "AS idle_source"
)


def test_c5_async_actor_uses_the_engine_on_the_worker_loop(
    broker: Broker, queue: str, live_settings: Settings
) -> None:
    database = install_worker_database(broker, WorkerDatabase(live_settings))
    seen: dict[str, Any] = {}

    @dramatiq.actor(broker=broker, queue_name=queue, actor_name=f"{queue}-facts")
    async def facts() -> None:
        async with get_worker_engine().begin() as conn:
            raw = await conn.get_raw_connection()
            seen["connection_loop"] = raw.driver_connection._loop  # asyncpg's own loop
            seen.update((await conn.execute(text(_CONNECTION_FACTS))).one()._asdict())
        seen["loop"] = asyncio.get_running_loop()
        seen["thread"] = threading.current_thread()

    with running_worker(broker, threads=live_settings.worker_threads):
        facts.send()
        assert wait_for(lambda: "thread" in seen), seen
        loop_thread = get_event_loop_thread()
        assert loop_thread is not None
        assert seen["thread"] is loop_thread
        assert seen["loop"] is loop_thread.loop is seen["connection_loop"]
        assert database.created_on_loop is loop_thread.loop

    assert seen["role"] == APP_DB_ROLE
    assert seen["isolation"] == "read committed"  # D30
    assert seen["statement_timeout"] == "5s"
    assert seen["idle_timeout"] == "10s"
    assert seen["application_name"] == WORKER_APPLICATION_NAME
    # D16: sent by the client for this connection, not inherited from the role or database.
    assert seen["statement_source"] == seen["idle_source"] == "client"
    assert database.state is WorkerDatabaseState.DISPOSED


def test_markers_commit_and_a_failing_actor_rolls_back(
    broker: Broker, queue: str, live_settings: Settings, harness_schema: str
) -> None:
    install_worker_database(broker, WorkerDatabase(live_settings))
    label = uuid.uuid4().hex
    finished: list[str] = []

    @dramatiq.actor(broker=broker, queue_name=queue, actor_name=f"{queue}-mark")
    async def mark(suffix: str, fail: bool) -> None:
        try:
            async with get_worker_engine().begin() as conn:
                await conn.execute(
                    text(f"INSERT INTO {harness_schema} (label) VALUES (:label)"),  # noqa: S608
                    {"label": f"{label}-{suffix}"},
                )
                if fail:
                    raise RuntimeError("expected test failure")
        finally:
            finished.append(suffix)

    with running_worker(broker):
        mark.send("committed", False)
        mark.send("rolled-back", True)
        assert wait_for(lambda: sorted(finished) == ["committed", "rolled-back"]), finished

    async def labels() -> list[str]:
        engine = admin_engine(live_settings)
        try:
            async with engine.connect() as conn:
                rows = await conn.execute(
                    text(f"SELECT label FROM {harness_schema} WHERE label LIKE :p"),  # noqa: S608
                    {"p": f"{label}-%"},
                )
                return sorted(row.label for row in rows)
        finally:
            await engine.dispose()

    assert asyncio.run(labels()) == [f"{label}-committed"]


async def test_the_harness_schema_usage_grant_is_required(
    live_settings: Settings, harness_schema: str
) -> None:
    """Without USAGE on the schema, table privileges alone are not enough for larkova_app."""
    admin = admin_engine(live_settings)
    app_engine = create_engine(live_settings)
    try:
        async with admin.begin() as conn:
            await conn.execute(text("DROP SCHEMA IF EXISTS test_harness_nousage CASCADE"))
            await conn.execute(text("CREATE SCHEMA test_harness_nousage"))
            await conn.execute(text("CREATE TABLE test_harness_nousage.markers (label text)"))
            await conn.execute(
                text("GRANT SELECT, INSERT ON test_harness_nousage.markers TO larkova_app")
            )
        with pytest.raises(DBAPIError, match="permission denied for schema"):
            async with app_engine.begin() as conn:
                await conn.execute(
                    text("INSERT INTO test_harness_nousage.markers (label) VALUES ('x')")
                )
        async with app_engine.begin() as conn:  # the real harness schema has USAGE
            await conn.execute(
                text(f"INSERT INTO {harness_schema} (label) VALUES ('usage-ok')")  # noqa: S608
            )
    finally:
        async with admin.begin() as conn:
            await conn.execute(text("DROP SCHEMA IF EXISTS test_harness_nousage CASCADE"))
        await app_engine.dispose()
        await admin.dispose()


# --- Lifecycle ordering -------------------------------------------------------------------


def test_lifecycle_order_and_same_loop(broker: Broker, queue: str, live_settings: Settings) -> None:
    events = EventLog()
    spy = EngineSpy(events)
    broker.add_middleware(LifecycleRecorder(events, "outer"), before=Retries)  # list position 0
    database = install_worker_database(broker, WorkerDatabase(live_settings, engine_factory=spy))
    assert [type(m) for m in broker.middleware][1:] == [Retries, TimeLimit, AsyncIO, WorkerDatabase]

    @dramatiq.actor(broker=broker, queue_name=queue, actor_name=f"{queue}-work")
    async def work() -> None:
        events.add("actor.start")
        async with get_worker_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
        events.add("actor.done")

    with running_worker(broker):
        loop_thread = get_event_loop_thread()
        assert loop_thread is not None
        loop = loop_thread.loop
        work.send()
        assert wait_for(lambda: "actor.done" in events.names()), events.names()

    names = events.names()
    # Boot: the loop is not running before AsyncIO; the engine is created on the running loop
    # before any worker thread exists, and before any actor runs.
    assert events.first("outer.before_worker_boot").details["loop_running"] is False
    create = events.first("engine.create")
    assert create.details["loop"] is loop and create.details["loop_running"] is True
    assert create.thread == loop_thread.name
    assert (
        names.index("outer.before_worker_boot")
        < names.index("engine.create")
        < names.index("worker_thread.boot")
        < names.index("actor.start")
    )
    # Shutdown: every worker thread has finished before the engine is disposed of; disposal
    # runs on the same loop while it is still running; the loop is stopped only afterwards.
    assert (
        events.last_index("actor.done")
        < events.last_index("worker_thread.shutdown")
        < names.index("engine.dispose")
        < names.index("outer.after_worker_shutdown")
    )
    dispose = events.first("engine.dispose")
    assert dispose.details["loop"] is loop and dispose.details["loop_running"] is True
    after = events.first("outer.after_worker_shutdown")
    assert after.details["loop_running"] is False and after.details["loop_threads"] == 0
    assert database.created_on_loop is database.disposed_on_loop is loop
    assert spy.dispose_calls == 1
    assert database.state is WorkerDatabaseState.DISPOSED
    with pytest.raises(WorkerEngineUnavailable):
        get_worker_engine()


# --- Identity: the worker is exactly the API's role -----------------------------------------

_IDENTITY_QUERIES = {
    "user": "SELECT current_user::text, session_user::text",
    "attributes": (
        "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication, "
        "rolinherit, rolcanlogin FROM pg_roles WHERE rolname = current_user"
    ),
    "memberships": (
        "WITH RECURSIVE m(oid) AS (SELECT oid FROM pg_roles WHERE rolname = current_user "
        "UNION SELECT am.roleid FROM pg_auth_members am JOIN m ON am.member = m.oid) "
        "SELECT r.rolname FROM m JOIN pg_roles r ON r.oid = m.oid "
        "WHERE r.rolname <> current_user ORDER BY 1"
    ),
    "set_role_targets": (
        "SELECT rolname FROM pg_roles WHERE pg_has_role(current_user, oid, 'SET') ORDER BY 1"
    ),
    "usage_targets": (
        "SELECT rolname FROM pg_roles WHERE pg_has_role(current_user, oid, 'USAGE') ORDER BY 1"
    ),
    "database": (
        "SELECT has_database_privilege(current_database(), 'CREATE'), "
        "has_database_privilege(current_database(), 'TEMPORARY'), "
        "has_database_privilege(current_database(), 'CONNECT')"
    ),
    "schemas": (
        "SELECT n.nspname, has_schema_privilege(n.oid, 'USAGE'), "
        "has_schema_privilege(n.oid, 'CREATE') FROM pg_namespace n "
        "WHERE n.nspname IN ('public', 'app') ORDER BY 1"
    ),
    "relations": (
        "SELECT n.nspname, c.relname, p.priv, has_table_privilege(c.oid, p.priv) "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE',"
        "'REFERENCES','TRIGGER']) AS p(priv) "
        "WHERE n.nspname IN ('public', 'app') AND c.relkind IN ('r','p','v','m','f') "
        "ORDER BY 1, 2, 3"
    ),
    "sequences": (
        "SELECT n.nspname, c.relname, p.priv, has_sequence_privilege(c.oid, p.priv) "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "CROSS JOIN unnest(ARRAY['USAGE','SELECT','UPDATE']) AS p(priv) "
        "WHERE n.nspname IN ('public', 'app') AND c.relkind = 'S' ORDER BY 1, 2, 3"
    ),
    "functions": (
        "SELECT n.nspname, p.oid::regprocedure::text, has_function_privilege(p.oid, 'EXECUTE') "
        "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname IN ('public', 'app') ORDER BY 1, 2"
    ),
}


async def _identity(conn: AsyncConnection) -> dict[str, list[tuple[Any, ...]]]:
    return {
        name: [tuple(row) for row in (await conn.execute(text(sql))).all()]
        for name, sql in _IDENTITY_QUERIES.items()
    }


def test_worker_identity_and_privileges_equal_the_apis(
    stub_broker: StubBroker, queue: str, live_settings: Settings
) -> None:
    install_worker_database(stub_broker, WorkerDatabase(live_settings))
    worker_snapshot: dict[str, Any] = {}

    @dramatiq.actor(broker=stub_broker, queue_name=queue, actor_name=f"{queue}-identity")
    async def identity() -> None:
        async with get_worker_engine().connect() as conn:
            worker_snapshot.update(await _identity(conn))

    with running_worker(stub_broker):
        identity.send()
        assert wait_for(lambda: "functions" in worker_snapshot)

    async def api_snapshot() -> dict[str, Any]:
        engine = create_engine(live_settings)
        try:
            async with engine.connect() as conn:
                return await _identity(conn)
        finally:
            await engine.dispose()

    api = asyncio.run(api_snapshot())
    assert worker_snapshot == api  # identical role, memberships, SET ROLE targets, privileges
    assert worker_snapshot["user"] == [(APP_DB_ROLE, APP_DB_ROLE)]
    superuser, bypassrls, *_ = worker_snapshot["attributes"][0]
    assert superuser is False and bypassrls is False
    assert worker_snapshot["relations"], "the privilege snapshot must not be empty"
    assert worker_snapshot["functions"], "the privilege snapshot must not be empty"


async def test_d16_the_shared_role_has_no_timeout_settings(live_settings: Settings) -> None:
    admin = admin_engine(live_settings)
    api_engine = create_engine(live_settings)
    try:
        async with admin.connect() as conn:
            rolconfig = await conn.scalar(
                text("SELECT rolconfig FROM pg_roles WHERE rolname = :r"), {"r": APP_DB_ROLE}
            )
            per_database = await conn.scalar(
                text(
                    "SELECT count(*) FROM pg_db_role_setting s "
                    "JOIN pg_roles r ON r.oid = s.setrole WHERE r.rolname = :r"
                ),
                {"r": APP_DB_ROLE},
            )
        assert rolconfig is None and per_database == 0
        async with api_engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT name, source FROM pg_settings WHERE name IN "
                        "('statement_timeout', 'idle_in_transaction_session_timeout')"
                    )
                )
            ).all()
            application_name = await conn.scalar(text("SELECT current_setting('application_name')"))
        # The API's connections keep the server's defaults: the worker's values never leak.
        assert {row.source for row in rows} <= {"default", "configuration file"}
        assert application_name != WORKER_APPLICATION_NAME
    finally:
        await api_engine.dispose()
        await admin.dispose()


# --- Refusals: each failed start is followed by stop() --------------------------------------


def _repeatable_read(settings: Settings) -> AsyncEngine:
    return create_worker_engine(settings).execution_options(isolation_level="REPEATABLE READ")


def _admin_role(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.admin_database_url,
        isolation_level="READ COMMITTED",
        hide_parameters=True,
        connect_args={
            "timeout": WORKER_CONNECT_TIMEOUT_SECONDS,
            "server_settings": {
                "statement_timeout": str(settings.worker_statement_timeout_ms),
                "idle_in_transaction_session_timeout": str(
                    settings.worker_idle_in_transaction_timeout_ms
                ),
                "application_name": WORKER_APPLICATION_NAME,
            },
        },
    )


def _wrong_timeout(settings: Settings) -> AsyncEngine:
    return create_worker_engine(settings.model_copy(update={"worker_statement_timeout_ms": 4000}))


@pytest.mark.parametrize(
    ("factory", "message"),
    [
        (_repeatable_read, "not READ COMMITTED"),
        (_admin_role, "not connected as the application role"),
        (_wrong_timeout, "statement_timeout is not the configured value"),
    ],
    ids=["repeatable-read", "admin-role", "wrong-timeout"],
)
@pytest.mark.parametrize("app_env", ["test", "staging"])
def test_connection_checks_refuse_in_every_environment(
    stub_broker: StubBroker,
    live_settings: Settings,
    factory: Any,
    message: str,
    app_env: str,
) -> None:
    spy = EngineSpy(factory=factory)
    settings = live_settings.model_copy(update={"app_env": app_env})
    database = install_worker_database(stub_broker, WorkerDatabase(settings, engine_factory=spy))
    with pytest.raises(WorkerDatabaseError, match=message), running_worker(stub_broker):
        pass
    assert database.state is WorkerDatabaseState.FAILED
    assert len(spy.created) == 1 and spy.dispose_calls == 1


@pytest.fixture
def unforced_rls_table(live_settings: Settings) -> Iterator[str]:
    """Temporarily break one tenant table's forced RLS (test DB only), then restore it."""
    table = RLS_ENFORCED_TABLES[0]

    async def alter(force: bool) -> None:
        engine = admin_engine(live_settings)
        try:
            async with engine.begin() as conn:
                mode = "FORCE" if force else "NO FORCE"
                await conn.execute(text(f"ALTER TABLE public.{table} {mode} ROW LEVEL SECURITY"))
        finally:
            await engine.dispose()

    asyncio.run(alter(force=False))
    try:
        yield table
    finally:
        asyncio.run(alter(force=True))


def test_security_check_warns_in_test_and_refuses_in_staging(
    live_settings: Settings,
    unforced_rls_table: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The session fixture's `alembic upgrade` runs logging.fileConfig, which disables every
    # logger that already exists (disable_existing_loggers=True). Test-environment only.
    monkeypatch.setattr(logging.getLogger("app.workers.database"), "disabled", False)
    broker = StubBroker(middleware=task_broker_middleware())
    database = install_worker_database(broker, WorkerDatabase(live_settings))
    with caplog.at_level(logging.WARNING, logger="app.workers.database"), running_worker(broker):
        assert database.state is WorkerDatabaseState.READY
    assert f"tenant table {unforced_rls_table} does not have forced row-level" in caplog.text

    strict = StubBroker(middleware=task_broker_middleware())
    staging = live_settings.model_copy(update={"app_env": "staging"})
    refused = install_worker_database(strict, WorkerDatabase(staging))
    with (
        pytest.raises(WorkerDatabaseError, match="Database security check failed"),
        running_worker(strict),
    ):
        pass
    assert refused.state is WorkerDatabaseState.FAILED


# --- Bounded boot (B1, B2, B5) and bounded shutdown disposal (B6) ---------------------------


def _timed_failed_start(broker: Broker) -> float:
    """Start a worker that must fail; return how long start() took; always stop()."""
    worker = Worker(broker, worker_threads=1, worker_timeout=50)
    started = time.monotonic()
    try:
        with pytest.raises(WorkerDatabaseError, match="timed out"):
            worker.start()
        return time.monotonic() - started
    finally:
        worker.stop()


@pytest.fixture
def silent_listener() -> Iterator[int]:
    """A TCP port that accepts connections and never answers (a hung database)."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    try:
        yield server.getsockname()[1]
    finally:
        server.close()


def test_b1_a_hung_connect_is_bounded_and_cleaned_up(
    stub_broker: StubBroker, live_settings: Settings, silent_listener: int
) -> None:
    settings = live_settings.model_copy(
        update={"postgres_host": "127.0.0.1", "postgres_port": silent_listener}
    )
    spy = EngineSpy()
    database = install_worker_database(
        stub_broker,
        WorkerDatabase(
            settings, engine_factory=spy, boot_deadline_seconds=3.0, cleanup_reserve_seconds=1.0
        ),
    )
    elapsed = _timed_failed_start(stub_broker)
    assert 2.0 - TOLERANCE_SECONDS <= elapsed <= 3.0 + TOLERANCE_SECONDS
    assert len(spy.created) == 1 and spy.dispose_calls == 1
    assert database.state is WorkerDatabaseState.FAILED


def test_b1_a_hung_query_is_bounded_and_leaves_no_connection(
    stub_broker: StubBroker, live_settings: Settings
) -> None:
    async def hung_verify(engine: AsyncEngine, settings: Settings) -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT pg_sleep(30)"))

    spy = EngineSpy()
    database = install_worker_database(
        stub_broker,
        WorkerDatabase(
            live_settings,
            engine_factory=spy,
            verify=hung_verify,
            boot_deadline_seconds=3.0,
            cleanup_reserve_seconds=1.0,
        ),
    )
    elapsed = _timed_failed_start(stub_broker)
    assert 2.0 - TOLERANCE_SECONDS <= elapsed <= 3.0 + TOLERANCE_SECONDS
    assert len(spy.created) == 1 and spy.dispose_calls == 1
    assert database.state is WorkerDatabaseState.FAILED
    # The autouse fixture then requires 0 larkova-worker connections on the server.


class _LoopBlocker(Middleware):
    """Blocks the AsyncIO loop thread with synchronous code (a defective handler)."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def before_worker_boot(self, broker: Broker, worker: Worker) -> None:
        thread = get_event_loop_thread()
        assert thread is not None
        thread.loop.call_soon_threadsafe(time.sleep, self.seconds)


def test_b2_the_hook_returns_even_when_the_loop_stops_scheduling(
    stub_broker: StubBroker, live_settings: Settings, coroutine_tracker: CoroutineTracker
) -> None:
    spy = EngineSpy()
    database = install_worker_database(
        stub_broker,
        WorkerDatabase(
            live_settings,
            engine_factory=spy,
            boot_deadline_seconds=2.0,
            cleanup_reserve_seconds=0.5,
        ),
    )
    stub_broker.add_middleware(_LoopBlocker(4.0), after=AsyncIO)  # between AsyncIO and us
    assert [type(m) for m in stub_broker.middleware][2:5] == [
        AsyncIO,
        _LoopBlocker,
        WorkerDatabase,
    ]
    elapsed = _timed_failed_start(stub_broker)  # stop() then waits for the block to end
    # The synchronous wait does not depend on the loop: it gave up at the work deadline.
    assert 1.5 - TOLERANCE_SECONDS <= elapsed <= 2.0 + TOLERANCE_SECONDS
    # The boot coroutine was never even created: no engine exists and none is disposed of.
    assert coroutine_tracker.coroutines == []
    assert spy.created == [] and spy.dispose_calls == 0
    assert database.state is WorkerDatabaseState.FAILED


def test_b5_the_real_15_second_deadline_bounds_the_hook(
    stub_broker: StubBroker, live_settings: Settings
) -> None:
    async def never_finishes(engine: AsyncEngine, settings: Settings) -> None:
        await asyncio.sleep(60)

    spy = EngineSpy()
    database = install_worker_database(
        stub_broker, WorkerDatabase(live_settings, engine_factory=spy, verify=never_finishes)
    )
    elapsed = _timed_failed_start(stub_broker)
    assert 12.0 - TOLERANCE_SECONDS <= elapsed <= 15.0 + TOLERANCE_SECONDS
    assert len(spy.created) == 1 and spy.dispose_calls == 1
    assert database.state is WorkerDatabaseState.FAILED


def test_b6_shutdown_disposal_is_bounded(
    stub_broker: StubBroker, live_settings: Settings, coroutine_tracker: CoroutineTracker
) -> None:
    async def slow_after_closing() -> None:
        await asyncio.sleep(3.0)  # connections are already closed; only the wait is slow

    spy = EngineSpy(after_dispose=slow_after_closing)
    database = install_worker_database(
        stub_broker,
        WorkerDatabase(live_settings, engine_factory=spy, shutdown_dispose_seconds=1.0),
    )
    durations: list[float] = []
    original = database.after_worker_shutdown

    def timed(broker: Broker, worker: Worker) -> None:
        started = time.monotonic()
        try:
            original(broker, worker)
        finally:
            durations.append(time.monotonic() - started)

    database.after_worker_shutdown = timed  # type: ignore[method-assign]
    with running_worker(stub_broker):
        assert database.state is WorkerDatabaseState.READY
    assert durations and durations[0] <= 1.0 + TOLERANCE_SECONDS
    assert database.state is WorkerDatabaseState.DISPOSE_TIMED_OUT
    with pytest.raises(WorkerEngineUnavailable):
        get_worker_engine()
    # The documented unconfirmed-disposal case: the disposal coroutine started (connections
    # are closed) and only its slow tail was cut off when AsyncIO stopped the loop. Nothing
    # was dropped unstarted. It is not claimed as disposed (state DISPOSE_TIMED_OUT).
    assert coroutine_tracker.cut_off() == ["_dispose_on_loop"]
    coroutine_tracker.allow_cut_off = True
