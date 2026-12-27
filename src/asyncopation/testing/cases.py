"""``RollbackTestCase``: a Django ``TestCase`` whose async tests roll back what Asyncopation writes (ADR-0025)."""

from __future__ import annotations

import asyncio
import functools
import inspect
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any, NoReturn

from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase

from asyncopation.connection import registry
from asyncopation.connection.django_guard import as_if_in_a_block
from asyncopation.connection.lifecycle import close, close_entries, configure_if_changed
from asyncopation.testing.rollback import DEFAULT_TIMEOUT, rolled_back
from asyncopation.testing.rollback_driver import TRAITS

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

    async def asyncSetUp(self) -> None:
        """Before each test, in the transaction of the test."""

    async def asyncTearDown(self) -> None:
        """After each test whose ``asyncSetUp()`` succeeded, in the transaction of the test."""

    @classmethod
    def setUpClass(cls) -> None:
        configure_if_changed()  # the test databases have their names now
        cls.enterClassContext(as_if_in_a_block(cls._rolled_back_aliases()))
        super().setUpClass()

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
        setattr(self, name, self._wrapped(method))
        try:
            yield
        finally:
            if before is None:
                del self.__dict__[name]
            else:
                setattr(self, name, before)

    def _wrapped(self, method: Callable[..., Any]) -> Callable[..., Any]:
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
            try:
                async with rolled_back(*self._rolled_back_aliases()):
                    before = asyncio.all_tasks()  # those of the pools
                    try:
                        await self._run_test(functools.partial(method, *args, **kwargs))
                    finally:
                        await _end_tasks_since(before)
            finally:
                await close()

        return wrapped

    async def _run_test(self, test: Callable[[], Any]) -> None:
        await self.asyncSetUp()
        try:
            await test()
        except BaseException as exc:
            try:
                await self.asyncTearDown()
            except Exception as failure:  # the error of the test counts
                exc.add_note(f"asyncTearDown() also raised {failure!r}")
            raise
        await self.asyncTearDown()


async def _end_tasks_since(before: set[asyncio.Task[Any]]) -> None:
    """End the tasks that the test left running: they would write after the rollback, or hold the connection."""
    loop = asyncio.get_running_loop()
    # The pools of other aliases, which setup() in the test may have opened, have tasks too.
    await close_entries(registry.not_rolled_back(loop))
    left = asyncio.all_tasks() - before
    for task in left:
        task.cancel("the test ended")
    if left:
        await asyncio.wait(left, timeout=DEFAULT_TIMEOUT)
