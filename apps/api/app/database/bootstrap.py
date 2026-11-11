"""Idempotent database role bootstrap (ADR-006).

Run as the bootstrap administrator, before migrations::

    python -m app.database.bootstrap

Creates or updates:
- ``larkova_migrator``: owns the schema, runs Alembic. No superuser, no BYPASSRLS.
- ``larkova_app``: used by the API; owns nothing. No superuser, no BYPASSRLS.

Passwords are passed to PostgreSQL as quoted literals built server-side with
``format(%L)`` and are never logged.
"""

import asyncio
import logging

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import (
    APP_DB_ROLE,
    MIGRATOR_DB_ROLE,
    RLS_READER_DB_ROLE,
    Settings,
    get_settings,
)

logger = logging.getLogger("app.database.bootstrap")

_ROLE_ATTRIBUTES = "LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"


async def _ensure_role(conn: AsyncConnection, role: str, password: str) -> None:
    exists = await conn.scalar(
        text("SELECT 1 FROM pg_roles WHERE rolname = CAST(:r AS text)"), {"r": role}
    )
    verb = "ALTER" if exists else "CREATE"
    statement = await conn.scalar(
        text(
            f"SELECT format('{verb} ROLE %I {_ROLE_ATTRIBUTES} PASSWORD %L', "
            "CAST(:r AS text), CAST(:p AS text))"
        ),
        {"r": role, "p": password},
    )
    try:
        await conn.execute(text(statement))
    except DBAPIError:
        # The statement embeds the password literal: never let it reach a traceback or log.
        raise RuntimeError(f"{verb} ROLE {role} failed (details suppressed)") from None
    logger.info("Role %s %s", role, "updated" if exists else "created")


async def _ensure_nologin_role(conn: AsyncConnection, role: str) -> None:
    exists = await conn.scalar(
        text("SELECT 1 FROM pg_roles WHERE rolname = CAST(:r AS text)"), {"r": role}
    )
    verb = "ALTER" if exists else "CREATE"
    await conn.execute(
        text(f"{verb} ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE")
    )
    logger.info("Role %s %s", role, "updated" if exists else "created")


async def _quoted(conn: AsyncConnection, identifier: str) -> str:
    return str(await conn.scalar(text("SELECT quote_ident(CAST(:i AS text))"), {"i": identifier}))


async def bootstrap(settings: Settings) -> None:
    if settings.postgres_migrator_password is None:
        raise SystemExit("POSTGRES_MIGRATOR_PASSWORD is required for bootstrap")
    # hide_parameters: database errors must never echo the passwords bound below.
    engine = create_async_engine(
        settings.admin_database_url, poolclass=NullPool, hide_parameters=True
    )
    try:
        async with engine.begin() as conn:
            await _ensure_role(
                conn, MIGRATOR_DB_ROLE, settings.postgres_migrator_password.get_secret_value()
            )
            await _ensure_role(conn, APP_DB_ROLE, settings.postgres_app_password.get_secret_value())
            await _ensure_nologin_role(conn, RLS_READER_DB_ROLE)

            db = await _quoted(conn, settings.postgres_db)
            for statement in (
                f"REVOKE ALL ON DATABASE {db} FROM PUBLIC",
                f"GRANT CONNECT, TEMPORARY ON DATABASE {db} TO {MIGRATOR_DB_ROLE}, {APP_DB_ROLE}",
                f"GRANT CREATE ON DATABASE {db} TO {MIGRATOR_DB_ROLE}",
                "REVOKE CREATE ON SCHEMA public FROM PUBLIC",
                f"GRANT USAGE, CREATE ON SCHEMA public TO {MIGRATOR_DB_ROLE}",
                f"GRANT USAGE ON SCHEMA public TO {APP_DB_ROLE}, {RLS_READER_DB_ROLE}",
                # Lets the migrator hand ownership of RLS helper functions to the reader role.
                f"GRANT {RLS_READER_DB_ROLE} TO {MIGRATOR_DB_ROLE}",
                # M0 created alembic_version as the bootstrap admin; hand it to the migrator.
                f"ALTER TABLE IF EXISTS public.alembic_version OWNER TO {MIGRATOR_DB_ROLE}",
            ):
                await conn.execute(text(statement))
        logger.info("Database role bootstrap complete")
    finally:
        await engine.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s [bootstrap] %(message)s")
    asyncio.run(bootstrap(get_settings()))


if __name__ == "__main__":
    main()
