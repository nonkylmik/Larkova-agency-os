"""Cooperative timeouts for async work on the worker's event loop (ADR-009 D15, ADR-008 C1).

``run_with_cooperative_timeout`` runs one piece of async work under a deadline. When the
deadline passes, the work is cancelled at its current ``await``: an awaited asyncpg query
is then cancelled on the PostgreSQL server (C1 evidence), and transactions opened with
``async with`` are rolled back on the way out.

This is **cooperative cancellation, not hard termination**:

- Cancellation takes effect only at an ``await``. Work that blocks the event loop
  synchronously, or that catches ``asyncio.CancelledError`` and carries on, keeps running.
  The helper cannot stop it: it returns only once the work has finished, so the configured
  timeout is **not** an absolute wall-clock limit on execution.
- Because the work is awaited inline, the helper never leaves anything behind: when it
  returns, the work has finished. It creates no tasks of its own.
- Once the deadline has passed, the result is ``TIMED_OUT``, never ``COMPLETED``, even if
  the work ignored the cancellation, or never awaited so it could not be cancelled, and
  returned a value. That value is discarded and the result is flagged
  ``returned_after_deadline``. The deadline is checked against the loop's clock, because
  ``asyncio.timeout`` notices it only when the work yields to the loop.
- Cancellation from outside (for example, of the task running the helper) is never turned
  into a timeout: ``asyncio.CancelledError`` propagates unchanged.

Production handlers must never suppress ``asyncio.CancelledError``. PostgreSQL's
``statement_timeout`` (applied per connection by ``app.workers.database``) remains an
independent bound on every statement, and Dramatiq's ``TimeLimit`` is a best-effort
backstop only (ADR-009 §7). Correctness never rests on this helper's timing: from Stage 4
it rests on lease fencing (ADR-009, C1d).

Status: Stage 1d. Used by test-only harness actors; no production actors exist yet.
"""

import asyncio
import enum
import logging
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

logger = logging.getLogger(__name__)


# ADR-009 D15.
DEFAULT_COOPERATIVE_TIMEOUT_SECONDS = 60.0
COOPERATIVE_TIMEOUT_CEILING_SECONDS = 900.0


class CooperativeOutcome(enum.Enum):
    COMPLETED = "completed"
    TIMED_OUT = "timed_out"


@dataclass(frozen=True)
class CooperativeResult[T]:
    outcome: CooperativeOutcome
    # The work's return value; always None when the outcome is TIMED_OUT.
    value: T | None = None
    # The deadline passed, yet the work returned instead of being cancelled: it caught the
    # cancellation, or it blocked the loop and never reached an await.
    returned_after_deadline: bool = False


def _seconds(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be a number of seconds")
    seconds = float(value)
    if not math.isfinite(seconds):
        raise ValueError(f"{name} must be finite")
    return seconds


def validate_cooperative_timeout(timeout_seconds: object, max_timeout_seconds: object) -> float:
    """Return the timeout in seconds if 0 < timeout <= max <= 900; raise ``ValueError``."""
    maximum = _seconds(max_timeout_seconds, "max_timeout_seconds")
    if not 0 < maximum <= COOPERATIVE_TIMEOUT_CEILING_SECONDS:
        raise ValueError(
            f"max_timeout_seconds must be > 0 and <= {COOPERATIVE_TIMEOUT_CEILING_SECONDS:g}"
        )
    timeout = _seconds(timeout_seconds, "timeout_seconds")
    if not 0 < timeout <= maximum:
        raise ValueError("timeout_seconds must be > 0 and <= max_timeout_seconds")
    return timeout


async def run_with_cooperative_timeout[T](
    work: Callable[[], Awaitable[T]],
    *,
    max_timeout_seconds: float,
    timeout_seconds: float = DEFAULT_COOPERATIVE_TIMEOUT_SECONDS,
) -> CooperativeResult[T]:
    """Await ``work()`` under a cooperative deadline of ``timeout_seconds``.

    ``work`` is an async callable, not a coroutine: it is called only after the timeout
    has been validated, inside the deadline, so a rejected call creates no coroutine.
    ``max_timeout_seconds`` is the configured bound (``Settings.task_max_timeout_seconds``).

    Returns ``COMPLETED`` with the value, or ``TIMED_OUT`` once the deadline has passed.
    Raises ``ValueError`` for an invalid timeout, propagates ``asyncio.CancelledError``
    from outside cancellation, and propagates any other exception the work raises (also
    one raised while it was being cancelled; asyncio then chains a ``TimeoutError`` to it).
    See the module docstring for what "cooperative" does not guarantee.
    """
    seconds = validate_cooperative_timeout(timeout_seconds, max_timeout_seconds)
    if not callable(work):
        raise TypeError("work must be an async callable, not a coroutine or awaitable")
    deadline = asyncio.timeout(seconds)
    try:
        async with deadline:
            value = await work()
    except TimeoutError:
        if deadline.expired():
            return CooperativeResult(CooperativeOutcome.TIMED_OUT)
        raise  # a TimeoutError of the work's own, before our deadline
    when = deadline.when()
    if deadline.expired() or (when is not None and asyncio.get_running_loop().time() >= when):
        # asyncio.timeout raises only if the work let its cancellation propagate, and it
        # fires only if the work yields to the loop.
        logger.warning(
            "Work returned after its %.3f s cooperative deadline (cancellation ignored or "
            "never delivered); its result was discarded",
            seconds,
        )
        return CooperativeResult(CooperativeOutcome.TIMED_OUT, returned_after_deadline=True)
    return CooperativeResult(CooperativeOutcome.COMPLETED, value)
