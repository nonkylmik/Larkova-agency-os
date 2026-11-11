"""Dependency readiness checks.

Failures are logged server-side with their cause; callers only ever receive
``ok`` or ``unavailable`` so that no infrastructure details leak.
"""

import asyncio
import logging

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.modules.system.schemas import CheckStatus, DependencyChecks, ReadinessResponse

logger = logging.getLogger(__name__)


async def check_database(engine: AsyncEngine, timeout_seconds: float) -> CheckStatus:
    try:
        async with asyncio.timeout(timeout_seconds), engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning("Readiness: database unavailable (%s)", type(exc).__name__)
        return "unavailable"
    return "ok"


async def check_redis(client: Redis, timeout_seconds: float) -> CheckStatus:
    try:
        async with asyncio.timeout(timeout_seconds):
            if not await client.ping():
                raise ConnectionError("PING returned a falsy response")
    except Exception as exc:
        logger.warning("Readiness: redis unavailable (%s)", type(exc).__name__)
        return "unavailable"
    return "ok"


class ReadinessService:
    def __init__(self, engine: AsyncEngine, redis: Redis, timeout: float) -> None:
        self._engine = engine
        self._redis = redis
        self._timeout = timeout

    async def check(self) -> ReadinessResponse:
        database, redis = await asyncio.gather(
            check_database(self._engine, self._timeout),
            check_redis(self._redis, self._timeout),
        )
        checks = DependencyChecks(database=database, redis=redis)
        ready = database == "ok" and redis == "ok"
        return ReadinessResponse(status="ready" if ready else "not_ready", checks=checks)
