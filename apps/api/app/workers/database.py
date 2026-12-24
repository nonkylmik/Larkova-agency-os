"""The worker's database engine and its start-up checks (ADR-008, ADR-009, D16, D30).

The worker connects as ``larkova_app``, the same least-privileged role as the API
(ADR-006); it gains nothing extra. What differs is per connection only:

- ``READ COMMITTED`` is set explicitly and asserted at start-up (D30);
- ``statement_timeout`` and ``idle_in_transaction_session_timeout`` are sent as asyncpg
  ``server_settings`` on every connection, so the shared role is never altered (D16);
- ``application_name`` is ``larkova-worker``, so worker connections are identifiable.

``create_worker_engine`` opens no connection. It must be called on the worker's event
loop (``app.workers.runtime.WorkerDatabase`` does so); asyncpg connections belong to the
loop they were created on.
"""

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import APP_DB_ROLE, Settings
from app.database.security import find_security_problems

logger = logging.getLogger(__name__)

WORKER_APPLICATION_NAME = "larkova-worker"
WORKER_ISOLATION_LEVEL = "READ COMMITTED"
# Bounded wait for a new connection; the boot hook has its own overall deadline.
WORKER_CONNECT_TIMEOUT_SECONDS = 5.0


class WorkerDatabaseCheckFailed(RuntimeError):
    """The worker's database connection is not what it must be. The worker must not start.

    Messages name the failed check only; never credentials, hosts or bound values.
    """


def create_worker_engine(settings: Settings) -> AsyncEngine:
    """Create the worker's engine. No connection is opened until first use."""
    return create_async_engine(
        settings.database_url,
        isolation_level=WORKER_ISOLATION_LEVEL,
        pool_size=settings.worker_threads * 2,
        max_overflow=0,
        pool_pre_ping=True,
        # Never include bound values (credentials, personal data) in error messages.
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


_CONNECTION_FACTS = text(
    "SELECT current_user AS role, "
    "current_setting('transaction_isolation') AS isolation, "
    "(SELECT setting FROM pg_settings WHERE name = 'statement_timeout') AS statement_ms, "
    "(SELECT setting FROM pg_settings WHERE name = 'idle_in_transaction_session_timeout') "
    "AS idle_ms"
)


async def verify_worker_database(engine: AsyncEngine, settings: Settings) -> None:
    """Fail closed unless the worker's connection is exactly as required.

    Always refused, in every environment: a role other than ``larkova_app``, an isolation
    level other than READ COMMITTED (D30), or timeouts other than the configured ones (D16).
    The M1 security self-check (ADR-006 §2) refuses in staging and production and is
    reported as a warning in development and test, matching the API's start-up rule.
    """
    async with engine.connect() as connection:
        facts = (await connection.execute(_CONNECTION_FACTS)).one()
        if facts.role != APP_DB_ROLE:
            raise WorkerDatabaseCheckFailed("worker is not connected as the application role")
        if facts.isolation != "read committed":
            raise WorkerDatabaseCheckFailed("worker transactions are not READ COMMITTED")
        if int(facts.statement_ms) != settings.worker_statement_timeout_ms:
            raise WorkerDatabaseCheckFailed("worker statement_timeout is not the configured value")
        if int(facts.idle_ms) != settings.worker_idle_in_transaction_timeout_ms:
            raise WorkerDatabaseCheckFailed(
                "worker idle_in_transaction_session_timeout is not the configured value"
            )
        problems = await find_security_problems(connection)
        await connection.rollback()
    if problems:
        if settings.enforce_strict_startup:
            raise WorkerDatabaseCheckFailed(
                "Database security check failed: " + "; ".join(problems)
            )
        logger.warning("Worker database security check found problems: %s", "; ".join(problems))
