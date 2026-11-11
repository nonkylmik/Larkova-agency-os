"""Transaction-local database security context (ADR-006 §3).

The ``ExecutionContext`` bound to a session is written into PostgreSQL with
``set_config(name, value, is_local => true)`` at the start of EVERY transaction.
Transaction-local settings vanish on COMMIT/ROLLBACK, so a pooled connection
never carries a previous request's or job's context. A session without a context
gets empty values, which the RLS helper functions turn into NULL: no rows (fail closed).

Session-level ``SET app.*`` / ``set_config(..., false)`` is forbidden; a test scans
the codebase for it.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, SessionTransaction

from app.core.identity import ExecutionContext, MissingExecutionContextError

CONTEXT_KEY = "larkova_execution_context"

_APPLY_SQL = text(
    "SELECT set_config('app.organization_id', :organization_id, true), "
    "set_config('app.client_id', :client_id, true), "
    "set_config('app.principal_kind', :principal_kind, true), "
    "set_config('app.acting_user_id', :acting_user_id, true)"
)


def _settings_for(context: ExecutionContext | None) -> dict[str, str]:
    if context is None:
        return {"organization_id": "", "client_id": "", "principal_kind": "", "acting_user_id": ""}
    principal = context.principal
    return {
        "organization_id": str(principal.organization_id or ""),
        "client_id": str(context.client_id or ""),
        "principal_kind": principal.kind,
        "acting_user_id": str(principal.acting_user_id or ""),
    }


@event.listens_for(Session, "after_begin")
def _apply_context_on_begin(
    session: Session, _transaction: SessionTransaction, connection: Connection
) -> None:
    connection.execute(_APPLY_SQL, _settings_for(session.info.get(CONTEXT_KEY)))


def get_context(session: AsyncSession) -> ExecutionContext | None:
    return session.info.get(CONTEXT_KEY)


async def bind_context(session: AsyncSession, context: ExecutionContext | None) -> None:
    """Attach a context to the session and apply it to the current transaction, if any.

    Later transactions on the same session are re-populated by the ``after_begin`` hook.
    """
    session.info[CONTEXT_KEY] = context
    if session.in_transaction():
        await session.execute(_APPLY_SQL, _settings_for(context))


async def run_in_context[T](
    session_factory: async_sessionmaker[AsyncSession],
    context: ExecutionContext | None,
    work: Callable[[AsyncSession], Awaitable[T]],
) -> T:
    """Run ``work`` in its own session and transaction under an explicit context.

    This is the entry point for CLI commands and (from M2a) background jobs. It refuses
    to run without a principal, before any SQL executes (ADR-003 principles A and C).
    """
    if context is None or not isinstance(context, ExecutionContext):
        raise MissingExecutionContextError("run_in_context requires an ExecutionContext")
    async with session_factory() as session:
        session.info[CONTEXT_KEY] = context
        async with session.begin():
            return await work(session)


def describe(context: ExecutionContext | None) -> dict[str, Any]:
    """Loggable summary of a context (no secrets)."""
    return _settings_for(context)
