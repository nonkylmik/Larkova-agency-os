"""Unit tests for the dependency checks, using stubs instead of real connections."""

import asyncio
from contextlib import asynccontextmanager
from typing import Any, cast

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.modules.system.service import ReadinessService, check_database, check_redis


class StubConnection:
    async def execute(self, _statement: Any) -> None:
        return None


class StubEngine:
    def __init__(self, *, fail: bool = False, delay: float = 0.0) -> None:
        self.fail = fail
        self.delay = delay

    @asynccontextmanager
    async def connect(self):  # type: ignore[no-untyped-def]
        await asyncio.sleep(self.delay)
        if self.fail:
            raise OSError("connection refused to 10.0.0.5:5432")
        yield StubConnection()


class StubRedis:
    def __init__(self, *, result: bool = True, fail: bool = False, delay: float = 0.0) -> None:
        self.result = result
        self.fail = fail
        self.delay = delay

    async def ping(self) -> bool:
        await asyncio.sleep(self.delay)
        if self.fail:
            raise ConnectionError("redis down")
        return self.result


def db_status(engine: StubEngine, timeout: float = 1) -> str:
    return asyncio.run(check_database(cast(AsyncEngine, engine), timeout_seconds=timeout))


def redis_status(client: StubRedis, timeout: float = 1) -> str:
    return asyncio.run(check_redis(cast(Redis, client), timeout_seconds=timeout))


def service(engine: StubEngine, client: StubRedis) -> ReadinessService:
    return ReadinessService(cast(AsyncEngine, engine), cast(Redis, client), timeout=1)


def test_database_ok() -> None:
    assert db_status(StubEngine()) == "ok"


def test_database_failure_is_unavailable() -> None:
    assert db_status(StubEngine(fail=True)) == "unavailable"


def test_database_timeout_is_unavailable() -> None:
    assert db_status(StubEngine(delay=1), timeout=0.05) == "unavailable"


def test_redis_ok() -> None:
    assert redis_status(StubRedis()) == "ok"


def test_redis_failure_is_unavailable() -> None:
    assert redis_status(StubRedis(fail=True)) == "unavailable"


def test_redis_falsy_ping_is_unavailable() -> None:
    assert redis_status(StubRedis(result=False)) == "unavailable"


def test_redis_timeout_is_unavailable() -> None:
    assert redis_status(StubRedis(delay=1), timeout=0.05) == "unavailable"


def test_service_ready_only_when_all_ok() -> None:
    assert asyncio.run(service(StubEngine(), StubRedis()).check()).status == "ready"

    result = asyncio.run(service(StubEngine(fail=True), StubRedis()).check())
    assert result.status == "not_ready"
    assert result.checks.database == "unavailable"
    assert result.checks.redis == "ok"


def test_checks_run_concurrently() -> None:
    checker = service(StubEngine(delay=0.3), StubRedis(delay=0.3))

    async def timed() -> float:
        loop = asyncio.get_running_loop()
        start = loop.time()
        await checker.check()
        return loop.time() - start

    assert asyncio.run(timed()) < 0.55
