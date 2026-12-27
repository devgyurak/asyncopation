"""``RollbackTestCase``: a Django ``TestCase`` whose async tests roll back what Asyncopation writes (ADR-0025)."""

from __future__ import annotations

import asyncio
import functools
import inspect
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from functools import partial
from typing import Any, NoReturn

from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase

from asyncopation.connection import registry
from asyncopation.connection.django_guard import as_if_in_a_block
from asyncopation.connection.executor import describe_error
from asyncopation.connection.lifecycle import close, configure_if_changed
from asyncopation.testing.rollback import is_a_skip, rolled_back
from asyncopation.testing.rollback_driver import DEFAULT_TIMEOUT, TRAITS, to_the_end

__all__ = ["RollbackTestCase"]


class RollbackTestCase(TestCase):
    """Each async test, with ``asyncSetUp()`` before and ``asyncTearDown()`` after it, runs inside
    ``rolled_back()`` for the aliases in ``databases``::

        class RenameTests(RollbackTestCase):
            async def asyncSetUp(self):
                self.book = await Book.aobjects.acreate(title="old")

            async def test_the_new_title_is_saved(self):
                await rename(self.book.pk, "new")
                self.assertEqual((await Book.aobjects.aget()).title, "new")

    Django's own connection is another session: what ``setUp()``, ``setUpTestData()`` or ``fixtures`` would write there
    raises ``TransactionEscapeError``.
    """

    rollback_timeout: float | None = DEFAULT_TIMEOUT
    """``timeout`` of ``rolled_back()``."""

    async def asyncSetUp(self) -> None:
        """Before each test, in the transaction of the test."""

    async def asyncTearDown(self) -> None:
        """After each test whose ``asyncSetUp()`` succeeded, in the transaction of the test."""

    @classmethod
    def setUpClass(cls) -> None:
        configure_if_changed()  # the test databases have their names now
        cls.addClassCleanup(configure_if_changed)  # after those of Django: its settings are back
        cls.enterClassContext(as_if_in_a_block(cls._rolled_back_aliases()))
        cls.enterClassContext(registry.around_a_test())  # setUpTestData() has no transaction
        super().setUpClass()
        try:
            configure_if_changed()  # with the override_settings() of the class
        except BaseException:  # a pool is open, for example
            super().tearDownClass()  # the runner does not call it: Django's transactions would stay open
            raise

    def __call__(self, result: Any = None) -> None:
        with self._in_one_transaction():
            super().__call__(result)

    def debug(self) -> None:
        with self._in_one_transaction():
            super().debug()

    def assertNumQueries(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise NotImplementedError(
            "assertNumQueries() counts the queries of Django's connection: use"
            " `async with asyncopation.testing.assert_num_queries(n):`"
        )

    @classmethod
    def captureOnCommitCallbacks(cls, *args: Any, **kwargs: Any) -> NoReturn:
        raise NotImplementedError(
            "captureOnCommitCallbacks() looks at Django's connection. The on_commit() hooks of Asyncopation run in a"
            " RollbackTestCase when the outermost async_atomic block ends, as in production"
        )

    @classmethod
    def _rolled_back_aliases(cls) -> list[str]:
        configs = registry.configs()
        names = configs if cls.databases == "__all__" else cls.databases
        # An alias of another ENGINE is Django's alone.
        found = [name for name in configs if name in names and configs[name].engine_name in TRAITS]
        if not found:
            raise ImproperlyConfigured(
                f"{cls.__qualname__}.databases names no database that Asyncopation supports: there is nothing to roll"
                " back. Use django.test.SimpleTestCase"
            )
        return found

    @contextmanager
    def _in_one_transaction(self) -> Generator[None]:
        """Have the runner find the test method with everything around it. Not in ``__init__()``: Django's parallel
        runner pickles the tests, and pytest sets the attribute itself."""
        name = self._testMethodName
        method = getattr(self, name)
        before = self.__dict__.get(name)
        loops: list[asyncio.AbstractEventLoop] = []
        try:
            with registry.around_a_test() as test:
                setattr(self, name, self._wrapped(method, loops, test))
                yield
        finally:
            for loop in loops:
                registry.after_test(loop)
            if before is None:
                del self.__dict__[name]
            else:
                setattr(self, name, before)

    def _wrapped(
        self, method: Callable[..., Any], loops: list[asyncio.AbstractEventLoop], test: Any
    ) -> Callable[..., Any]:
        """``method`` with everything around it; ``loops`` gets the event loop it ran in, and ``test`` is told when it
        runs."""
        if not inspect.iscoroutinefunction(method):

            @functools.wraps(method)
            def refused(*args: Any, **kwargs: Any) -> NoReturn:
                raise TypeError(
                    f"{type(self).__qualname__}.{self._testMethodName}() is not async: a RollbackTestCase rolls back"
                    " async tests. Use django.test.TestCase for synchronous code"
                )

            return refused

        @functools.wraps(method)
        async def wrapped(*args: Any, **kwargs: Any) -> None:
            loops.append(asyncio.get_running_loop())
            rollback = rolled_back(*self._rolled_back_aliases(), timeout=self.rollback_timeout)
            end_tasks = partial(rollback._end_tasks_since, asyncio.all_tasks())
            test.running = True
            try:
                async with (
                    self._as_expected() as body,
                    _afterwards(partial(_not_interrupted, close), "asyncopation.close()"),
                    rollback,
                    _afterwards(
                        partial(_not_interrupted, end_tasks), "ending the tasks of the test"
                    ),
                ):
                    await self.asyncSetUp()
                    async with _afterwards(self.asyncTearDown, "asyncTearDown()"), body:
                        await method(*args, **kwargs)
            finally:
                test.running, test.over = False, True

        return wrapped

    @asynccontextmanager
    async def _as_expected(self) -> AsyncGenerator[_Body]:
        """``unittest.expectedFailure`` is about the test method. What fails around it is an error of its own, as that of
        ``tearDown()`` is, so it is raised in a cleanup, where the runner reports it. Only the mark of a class counts:
        Django's test cases lose the one of an async method."""
        body = _Body()
        try:
            yield body
        except Exception as exc:
            if not getattr(self, "__unittest_expecting_failure__", False):
                raise
            if exc is not body.error:
                self.addCleanup(_raise, exc)
                return
            if others := exc.__notes__[body.notes :] if hasattr(exc, "__notes__") else []:
                self.addCleanup(_raise, RuntimeError("; ".join(others)))
            raise
        finally:
            body.error = None


class _Body:
    """Notes what the test method itself raised."""

    def __init__(self) -> None:
        self.error: BaseException | None = None
        self.notes = 0

    async def __aenter__(self) -> None:
        pass

    async def __aexit__(self, _: Any, exc: BaseException | None, tb: Any) -> None:
        self.error, self.notes = exc, len(getattr(exc, "__notes__", ()))


def _raise(exc: Exception) -> NoReturn:
    raise exc


async def _not_interrupted(step: Callable[[], Awaitable[None]]) -> None:
    """A cancel is raised after ``step``, with what that raised as a note: a task or a pool would be left behind."""
    failed: list[str] = []

    async def run() -> None:
        try:
            await step()
        except Exception as exc:
            failed.append(describe_error(exc))
            raise

    try:
        await to_the_end(run())
    except asyncio.CancelledError as cancelled:
        for error in failed:
            cancelled.add_note(f"then {error} was raised")
        raise


@asynccontextmanager
async def _afterwards(step: Callable[[], Awaitable[None]], name: str) -> AsyncGenerator[None]:
    """Run ``step`` after the body. When both fail, the error of the body counts, and gets a note. A skip is no error."""
    try:
        yield
    except BaseException as exc:
        if is_a_skip(exc):
            await step()
            raise
        task = asyncio.current_task()
        assert task is not None
        cancels = task.cancelling()  # the test may have caught some
        try:
            await step()
        except BaseException as failure:  # those of pytest are no Exception
            if isinstance(failure, KeyboardInterrupt | SystemExit | GeneratorExit) or (
                # one that the code itself raised, by awaiting a task that was cancelled for example, is none
                isinstance(failure, asyncio.CancelledError) and task.cancelling() > cancels
            ):
                failure.add_note(f"the test had raised {describe_error(exc)}")
                raise
            exc.add_note(f"{name} also raised {describe_error(failure)}")
        raise
    await step()
