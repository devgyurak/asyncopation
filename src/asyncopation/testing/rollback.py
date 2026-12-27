"""``rolled_back()``: what a test writes is rolled back when it ends (ADR-0025)."""

from __future__ import annotations

import asyncio
import logging
import sys
from types import TracebackType
from typing import Any
from unittest import SkipTest

from asyncopation.connection import registry
from asyncopation.connection.executor import describe_error, forget_retired
from asyncopation.connection.lifecycle import close_entries, ensure_driver
from asyncopation.testing.rollback_driver import (
    DEFAULT_TIMEOUT,
    TRAITS,
    RollbackDriver,
    is_of_a_driver,
    named,
    to_the_end,
)

__all__ = ["rolled_back"]

logger = logging.getLogger("asyncopation")


class rolled_back:
    """Run the queries of Asyncopation on ``aliases`` (default: ``"default"``) in one transaction for each, and roll
    it back at the end::

        async with rolled_back():
            book = await Book.aobjects.acreate(title="old")
            await rename(book.pk, "new")  # its async_atomic and its on_commit() hooks work as in production

    It may be entered in one task and left in another of the same event loop, so a fixture can hold it. All tasks of
    the loop share the connection: their queries, and their ``async_atomic`` blocks, wait for each other. Who waits
    raises ``RuntimeError`` when the connection has not changed hands for ``timeout`` seconds (``None``: no limit).

    Meanwhile a query on another alias, or from another event loop, raises ``RuntimeError``, and a write on Django's own
    connection raises ``TransactionEscapeError``: none of them would be rolled back.
    """

    def __init__(self, *aliases: str, timeout: float | None = DEFAULT_TIMEOUT) -> None:
        self._aliases = aliases or ("default",)
        self._timeout = timeout
        self._held: list[_Held] | None = None

    async def __aenter__(self) -> None:
        if self._held is not None:
            raise RuntimeError("call rolled_back() again for each `async with`")
        held = self._held = []
        try:
            for alias in self._aliases:
                held.append(await _enter(alias, self._timeout))
        except BaseException as exc:
            await self._leave(exc)
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._leave(exc)

    async def _leave(self, exc: BaseException | None) -> None:
        held, self._held = self._held or [], []
        problems: list[Exception] = []
        try:
            await to_the_end(_leave_all(held[::-1], asyncio.current_task(), problems))
        except asyncio.CancelledError as cancelled:
            _add_notes(cancelled, problems)
            if exc is not None:
                cancelled.add_note(f"the test had raised {describe_error(exc)}")
            raise
        finally:
            for one in held:
                forget_retired(one.alias)
        failed = exc is not None and not is_a_skip(exc)
        first = exc if failed else None
        try:
            if first is None and problems:
                first = problems.pop(0)
            if first is None:
                return
            _add_notes(first, problems)  # the error of the test counts
            if not failed:
                raise first
        finally:
            del first  # raised from this frame
            problems.clear()

    async def _end_tasks_since(self, before: set[asyncio.Task[Any]], *, is_shared: bool) -> None:
        """End the tasks that a test left running, and those that they start while they end: they would write after
        the rollback, or hold the connection. None of them is interrupted inside a statement, which would lose the
        transaction and fail a test that passed (``RollbackDriver.unit()``)."""
        loop = asyncio.get_running_loop()
        registry.end_test(loop)
        drivers = [one.driver for one in self._held or []]
        for driver in drivers:
            driver.test_ended()
        # The pools of other aliases, which setup() in the test may have opened, have tasks too.
        others = registry.not_rolled_back(loop)
        problems = await close_entries(others, loop.time() + DEFAULT_TIMEOUT)
        this = asyncio.current_task()

        def running() -> set[asyncio.Task[Any]]:
            """Without those of the driver: they end before the task that they work for. In a loop that
            ``is_shared`` with others, only what began in the test: they may have started tasks too."""
            return {
                task
                for task in asyncio.all_tasks() - before
                if task is not this
                and not is_of_a_driver(task)
                and (not is_shared or registry.is_of_this_test(task))
            }

        for _ in range(_ROUNDS):
            if not running():
                break
            try:
                for driver in drivers:
                    await driver.pause()
                left = running()
                for task in left:
                    task.cancel("the test ended")
            finally:
                for driver in drivers:
                    driver.resume()
            if not left:
                continue
            ended, stubborn = await asyncio.wait(left, timeout=DEFAULT_TIMEOUT)
            for task in ended:
                _report(task)
            if stubborn:
                break
        if left := running():
            error = RuntimeError(
                f"the test left {', '.join(sorted(named(task) for task in left))} running, which did not end when"
                " cancelled"
            )
            # The runner may never come to print it: asyncio.run() waits for such a task without a limit.
            logger.error("asyncopation: %s", error)
            problems.append(error)
        if problems:
            _add_notes(problems[0], problems[1:])
            raise problems[0]


def _report(task: asyncio.Task[Any]) -> None:
    """As ``asyncio.run()`` does for the tasks that it ends: the error is logged, and is not one of the test."""
    if not task.cancelled() and (exc := task.exception()) is not None:
        message = f"unhandled exception in {named(task)}, which the test left running"
        context = {"message": message, "exception": exc, "task": task}
        asyncio.get_running_loop().call_exception_handler(context)


_ROUNDS = 10
"""How often tasks may start others while they end."""


def is_a_skip(exc: BaseException) -> bool:
    """It says that the test did not fail, so what goes wrong after it is the first error."""
    pytest = sys.modules.get("pytest")  # it can only raise its own when it was imported
    of_pytest = () if pytest is None else (pytest.skip.Exception, pytest.xfail.Exception)
    return isinstance(exc, (SkipTest, *of_pytest))


def _add_notes(exc: BaseException, problems: list[Exception]) -> None:
    for problem in problems:
        exc.add_note(f"rolled_back() also found: {_text(problem)}")


def _text(exc: Exception) -> str:
    try:
        return str(exc)
    except Exception:
        return describe_error(exc)


class _Held:
    """One alias that is rolled back."""

    __slots__ = ("alias", "driver", "loop")

    def __init__(self, alias: str, loop: asyncio.AbstractEventLoop, driver: RollbackDriver) -> None:
        self.alias = alias
        self.loop = loop
        self.driver = driver


async def _enter(alias: str, timeout: float | None) -> _Held:  # noqa: ASYNC109 - for the driver
    loop = asyncio.get_running_loop()
    if (alias, loop) in registry.rolled_back:
        raise RuntimeError(f"rolled_back() is already open for {alias!r}")
    forget_retired(alias)  # when the last test was left in another Context
    before = registry.entry(alias, loop)
    was_open = before is not None and before.driver is not None
    real = await ensure_driver(alias, lazy=False)
    entry = registry.entry_or_create(alias, loop)
    opener = None if entry.opener is None else entry.opener()
    opened_here = not was_open and opener is asyncio.current_task()
    driver = RollbackDriver(alias, real, TRAITS[registry.configs()[alias].engine_name], timeout)
    try:
        if (alias, loop) in registry.rolled_back:  # another task was faster
            raise RuntimeError(f"rolled_back() is already open for {alias!r}")
        _check_nothing_runs()
        await driver.start()
        try:
            # From here to the exchange there is no await.
            if entry.driver is not real or entry.closing:
                raise RuntimeError(
                    f"{alias!r} was closed, or rolled back by another task, while rolled_back() was being entered"
                )
            _check_nothing_runs()
            registry.put_in_front(alias, loop, driver)
            try:
                # What another thread did meanwhile. From now on it is refused.
                _check_nothing_runs()
                if registry.is_rolled_back(alias, besides=loop):
                    raise RuntimeError(f"rolled_back() is open for {alias!r} in another event loop")
            except BaseException:
                registry.take_away(alias, loop)
                raise
        except BaseException:
            await to_the_end(driver.stop(None))
            raise
        entry.ends_with_the_test = opened_here
    except BaseException:
        if opened_here:
            if entry.real is not None:  # another task was faster, with this pool
                entry.ends_with_the_test = True
            else:
                await to_the_end(_close(entry))
        raise
    return _Held(alias, loop, driver)


def _check_nothing_runs() -> None:
    """On no alias, named or not, and in no event loop: what has its connection already is not asked again."""
    if busy := registry.busy_outside_the_test():
        raise RuntimeError(
            f"a query or an async_atomic block on {', '.join(map(repr, busy))} is under way: it would commit. Enter"
            " rolled_back() before it"
        )


async def _leave_all(
    held: list[_Held], leaver: asyncio.Task[Any] | None, problems: list[Exception]
) -> None:
    for one in held:
        try:
            problem = await one.driver.stop(leaver)
        except Exception as exc:
            problem = exc
        if problem is not None:
            problems.append(problem)
        del problem  # its traceback, or that of its cause, may have this frame
        entry = registry.entry_or_create(one.alias, one.loop)
        is_ours = entry.ends_with_the_test
        registry.take_away(one.alias, one.loop)
        if is_ours:
            problems.extend(await _close(entry))


async def _close(entry: registry.Entry) -> list[Exception]:
    entry.closing = True  # nobody opens it again while it is being closed
    try:
        return await close_entries([entry])
    finally:
        registry.forget(entry)
