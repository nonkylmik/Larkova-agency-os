"""Database security self-check (ADR-006 §2, fail closed).

Verifies that the role the application is connected as cannot bypass row-level
security: it is not a superuser, has no BYPASSRLS, owns no application objects,
and every tenant table has RLS enabled and forced.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.database.models import RLS_ENFORCED_TABLES

APPLICATION_SCHEMAS = ("public", "app")


async def find_security_problems(connection: AsyncConnection) -> list[str]:
    problems: list[str] = []

    role = (
        await connection.execute(
            text(
                "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )
        )
    ).one()
    if role.rolsuper:
        problems.append("connected role is a superuser")
    if role.rolbypassrls:
        problems.append("connected role has BYPASSRLS")

    owned = await connection.scalar(
        text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user) "
            "AND n.nspname = ANY(:schemas)"
        ),
        {"schemas": list(APPLICATION_SCHEMAS)},
    )
    if owned:
        problems.append(f"connected role owns {owned} application object(s)")

    rows = (
        await connection.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relname = ANY(:tables)"
            ),
            {"tables": list(RLS_ENFORCED_TABLES)},
        )
    ).all()
    found = {row.relname: row for row in rows}
    for table in RLS_ENFORCED_TABLES:
        row = found.get(table)
        if row is None:
            problems.append(f"tenant table {table} is missing")
        elif not (row.relrowsecurity and row.relforcerowsecurity):
            problems.append(f"tenant table {table} does not have forced row-level security")

    return problems


async def verify_database_security(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as connection:
        return await find_security_problems(connection)
