"""Dependency readiness checks.

Failures are logged server-side with their cause; callers only ever receive
``ok`` or ``unavailable`` so that no infrastructure details leak.
"""

import asyncio
import logging

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.database.security import verify_database_security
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


async def check_database_security(engine: AsyncEngine, timeout_seconds: float) -> CheckStatus:
    try:
        async with asyncio.timeout(timeout_seconds):
            problems = await verify_database_security(engine)
    except Exception as exc:
        logger.warning("Readiness: database security check failed (%s)", type(exc).__name__)
        return "unavailable"
    if problems:
        logger.error("Readiness: database security problems: %s", "; ".join(problems))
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
        database, database_security, redis = await asyncio.gather(
            check_database(self._engine, self._timeout),
            check_database_security(self._engine, self._timeout),
            check_redis(self._redis, self._timeout),
        )
        checks = DependencyChecks(
            database=database, database_security=database_security, redis=redis
        )
        ready = all(status == "ok" for status in (database, database_security, redis))
        return ReadinessResponse(status="ready" if ready else "not_ready", checks=checks)
