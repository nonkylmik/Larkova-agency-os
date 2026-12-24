"""Unit tests: the cooperative-timeout helper (Stage 1d; ADR-009 D15, ADR-008 C1).

The helper is cooperative, not a hard limit. These tests pin down its contract: validation
before any coroutine exists, TIMED_OUT (never COMPLETED) once the deadline has passed,
outside cancellation propagating unchanged, and nothing left running after it returns.
"""

import asyncio
import inspect
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

import pytest

from app.workers.timeouts import (
    COOPERATIVE_TIMEOUT_CEILING_SECONDS,
    DEFAULT_COOPERATIVE_TIMEOUT_SECONDS,
    CooperativeOutcome,
    run_with_cooperative_timeout,
    validate_cooperative_timeout,
)

MAX = 900


class Work:
    """An async callable that records each coroutine it creates and what happened to it."""

    def __init__(self, body: Callable[["Work"], Awaitable[Any]]) -> None:
        self._body = body
        self.calls = 0
        self.coroutines: list[Coroutine[Any, Any, Any]] = []
        self.saw_cancellation = False
        self.finished = False

    def __call__(self) -> Coroutine[Any, Any, Any]:
        self.calls += 1
        coroutine = self._run()
        self.coroutines.append(coroutine)
        return coroutine

    async def _run(self) -> Any:
        try:
            return await self._body(self)
        except asyncio.CancelledError:
            self.saw_cancellation = True
            raise
        finally:
            self.finished = True

    def all_closed(self) -> bool:
        return all(inspect.getcoroutinestate(c) == inspect.CORO_CLOSED for c in self.coroutines)


async def _forever(work: Work) -> None:
    await asyncio.Event().wait()


def test_constants_match_adr_009() -> None:
    assert DEFAULT_COOPERATIVE_TIMEOUT_SECONDS == 60.0
    assert COOPERATIVE_TIMEOUT_CEILING_SECONDS == 900.0
    default = inspect.signature(run_with_cooperative_timeout).parameters["timeout_seconds"]
    assert default.default == DEFAULT_COOPERATIVE_TIMEOUT_SECONDS


async def test_completed_work_returns_its_value() -> None:
    async def body(work: Work) -> str:
        await asyncio.sleep(0)
        return "done"

    work = Work(body)
    result = await run_with_cooperative_timeout(work, max_timeout_seconds=MAX)
    assert result.outcome is CooperativeOutcome.COMPLETED
    assert result.value == "done"
    assert not result.returned_after_deadline
    assert work.calls == 1 and work.all_closed()


async def test_the_default_needs_a_maximum_of_at_least_60_seconds() -> None:
    work = Work(lambda w: asyncio.sleep(0))
    assert (await run_with_cooperative_timeout(work, max_timeout_seconds=60)).outcome is (
        CooperativeOutcome.COMPLETED
    )
    refused = Work(lambda w: asyncio.sleep(0))
    with pytest.raises(ValueError, match="timeout_seconds"):
        await run_with_cooperative_timeout(refused, max_timeout_seconds=59)
    assert refused.calls == 0


@pytest.mark.parametrize(
    ("timeout_value", "maximum"),
    [
        (0, MAX),
        (-1, MAX),
        (MAX + 0.001, MAX),
        (float("nan"), MAX),
        (float("inf"), MAX),
        (True, MAX),
        ("5", MAX),
        (None, MAX),
        (5, 0),
        (5, 901),
        (5, float("inf")),
        (5, float("nan")),
        (5, True),
    ],
)
async def test_an_invalid_timeout_is_refused_before_any_coroutine_exists(
    timeout_value: object, maximum: object
) -> None:
    work = Work(_forever)
    with pytest.raises(ValueError):
        await run_with_cooperative_timeout(
            work,
            max_timeout_seconds=maximum,  # type: ignore[arg-type]
            timeout_seconds=timeout_value,  # type: ignore[arg-type]
        )
    assert work.calls == 0 and work.coroutines == []


def test_validation_accepts_the_bounds() -> None:
    assert validate_cooperative_timeout(900, 900) == 900.0
    assert validate_cooperative_timeout(0.001, 60) == 0.001


async def test_a_coroutine_object_is_refused() -> None:
    coroutine = _forever(Work(_forever))
    try:
        with pytest.raises(TypeError, match="async callable"):
            await run_with_cooperative_timeout(coroutine, max_timeout_seconds=MAX)  # type: ignore[arg-type]
    finally:
        coroutine.close()


async def test_a_timeout_cancels_the_work_and_leaves_nothing_running() -> None:
    work = Work(_forever)
    before = asyncio.all_tasks()
    result = await run_with_cooperative_timeout(work, max_timeout_seconds=MAX, timeout_seconds=0.05)
    assert result.outcome is CooperativeOutcome.TIMED_OUT
    assert result.value is None and not result.returned_after_deadline
    assert work.saw_cancellation and work.finished and work.all_closed()
    assert asyncio.all_tasks() == before  # the helper created no task of its own
    assert asyncio.current_task().cancelling() == 0  # type: ignore[union-attr]


async def test_work_that_swallows_cancellation_is_still_timed_out(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def stubborn(work: Work) -> str:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            work.saw_cancellation = True
        await asyncio.sleep(0.02)  # keeps going after the cancellation
        return "late value"

    work = Work(stubborn)
    with caplog.at_level(logging.WARNING, logger="app.workers.timeouts"):
        result = await run_with_cooperative_timeout(
            work, max_timeout_seconds=MAX, timeout_seconds=0.05
        )
    assert result.outcome is CooperativeOutcome.TIMED_OUT
    assert result.value is None  # the late value is discarded
    assert result.returned_after_deadline
    # The helper returned only after the work had finished: nothing is left orphaned.
    assert work.saw_cancellation and work.finished and work.all_closed()
    assert "cooperative deadline" in caplog.text


async def test_work_that_blocks_the_loop_is_timed_out_not_completed() -> None:
    """Without an await the deadline cannot be delivered; the helper still never reports
    COMPLETED after it, and returns only once the work has returned (not a hard limit)."""

    async def blocking(work: Work) -> str:
        time.sleep(0.15)  # noqa: ASYNC251 - deliberately blocks the loop
        return "late value"

    work = Work(blocking)
    started = time.monotonic()
    result = await run_with_cooperative_timeout(work, max_timeout_seconds=MAX, timeout_seconds=0.05)
    assert time.monotonic() - started >= 0.15  # the deadline did not stop the work
    assert result.outcome is CooperativeOutcome.TIMED_OUT
    assert result.value is None and result.returned_after_deadline
    assert not work.saw_cancellation and work.all_closed()


async def test_outside_cancellation_propagates_unchanged() -> None:
    work = Work(_forever)
    task = asyncio.create_task(
        run_with_cooperative_timeout(work, max_timeout_seconds=MAX, timeout_seconds=10)
    )
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert work.saw_cancellation and work.finished and work.all_closed()


@pytest.mark.parametrize("order", ["deadline-first", "outside-first"])
async def test_outside_cancellation_at_the_deadline_still_propagates(order: str) -> None:
    """Both the deadline and an outside cancellation reach the task before it resumes:
    the outside cancellation must win, never be converted into TIMED_OUT."""
    work = Work(_forever)
    task = asyncio.create_task(
        run_with_cooperative_timeout(work, max_timeout_seconds=MAX, timeout_seconds=0.1)
    )
    await asyncio.sleep(0.02)
    loop = asyncio.get_running_loop()
    # Block the loop past the deadline, then cancel: both requests are pending together.
    if order == "deadline-first":
        time.sleep(0.15)  # noqa: ASYNC251 - the deadline expires first
        loop.call_soon(task.cancel)
    else:
        task.cancel()
        time.sleep(0.15)  # noqa: ASYNC251 - the deadline expires after the cancel
    with pytest.raises(asyncio.CancelledError):
        await task
    assert work.finished and work.all_closed()


async def test_outside_cancellation_during_timeout_handling_propagates() -> None:
    """An outside cancel that arrives while the work handles the deadline's cancellation."""

    async def body(work: Work) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            asyncio.current_task().cancel()  # type: ignore[union-attr] - the outside request
            raise

    work = Work(body)
    task = asyncio.create_task(
        run_with_cooperative_timeout(work, max_timeout_seconds=MAX, timeout_seconds=0.05)
    )
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_the_works_own_timeout_error_propagates() -> None:
    async def body(work: Work) -> None:
        raise TimeoutError("the work's own timeout")

    with pytest.raises(TimeoutError, match="the work's own timeout"):
        await run_with_cooperative_timeout(Work(body), max_timeout_seconds=MAX, timeout_seconds=5)


async def test_other_exceptions_propagate() -> None:
    async def body(work: Work) -> None:
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await run_with_cooperative_timeout(Work(body), max_timeout_seconds=MAX, timeout_seconds=5)
