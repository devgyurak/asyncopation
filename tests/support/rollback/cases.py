"""``RollbackTestCase`` over the fake drivers: each test here is run as a runner does, in a thread without an event loop,
and without Django's own connection."""

from __future__ import annotations

import asyncio
import contextvars
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, ClassVar

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.test import TestCase

import asyncopation
from asyncopation.connection import django_guard, registry
from asyncopation.connection.executor import current_executor
from asyncopation.testing import RollbackTestCase, rolled_back
from asyncopation.testing import cases as rollback_cases
from tests.support.aio import yield_to_the_loop
from tests.support.executors.fakes import ExecEnv
from tests.support.executors.ops import raised_by
from tests.support.rollback.entering import is_open, query


class WithoutDjangosConnection(RollbackTestCase):
    """What a test needs is given to its class (``env``); what it did is in ``steps``."""

    env: ClassVar[ExecEnv]
    steps: ClassVar[list[str]]

    @classmethod
    def _pre_setup(cls) -> None:
        pass

    def _post_teardown(self) -> None:
        pass


class Steps(WithoutDjangosConnection):
    async def asyncSetUp(self) -> None:
        self.steps.append("setup")
        if "setup_fails" in self._testMethodName:
            raise ValueError("setup")

    async def asyncTearDown(self) -> None:
        self.steps.append("teardown")
        if "teardown_fails" in self._testMethodName:
            raise ValueError("teardown")

    async def test_passes(self) -> None:
        self.steps.append("test")

    async def test_fails(self) -> None:
        self.steps.append("test")
        raise AssertionError("test")

    async def test_setup_fails(self) -> None:
        self.steps.append("test")

    async def test_teardown_fails(self) -> None:
        self.steps.append("test")

    async def test_fails_and_teardown_fails(self) -> None:
        self.steps.append("test")
        raise AssertionError("test")


class Ends(WithoutDjangosConnection):
    """What a test leaves behind."""

    task: asyncio.Task[Any]

    async def test_half_read_stream(self) -> None:
        self.env.default.results_by_sql["rows"] = [(1,), (2,)]

        async def rows() -> Any:
            async with current_executor("default").stream("rows", None, 1) as chunks:
                async for chunk in chunks:
                    yield chunk

        stream = rows()
        assert await anext(stream) == "something else"

    async def test_task_in_a_statement(self) -> None:
        hold = self.env.default.hold_sql("poll")

        async def poll() -> None:
            while True:
                await query(sql="poll")

        self.task = asyncio.create_task(poll())
        await hold.wait_entered()
        asyncio.get_running_loop().call_later(0.05, hold.release)

    async def test_task_in_a_block(self) -> None:
        opened = asyncio.Event()

        async def block() -> None:
            async with asyncopation.async_atomic():
                opened.set()
                await asyncio.Event().wait()

        self.task = asyncio.create_task(block())
        await opened.wait()

    async def test_task_in_a_statement_that_fails(self) -> None:
        """What the server refused is undone before the next statement of the task, which it sends when it ends."""
        hold = self.env.default.hold_sql("refused")
        self.env.default.results_by_sql["refused"] = ValueError("refused")

        async def work() -> None:
            try:
                await query(sql="refused")
            finally:
                await query(sql="status")

        self.task = asyncio.create_task(work())
        await hold.wait_entered()
        asyncio.get_running_loop().call_later(0.05, hold.release)

    async def test_statement_that_its_group_cancels(self) -> None:
        """The test has ended and waits for the statement when another task of the group fails."""
        hold = self.env.default.hold_sql("slow")

        async def fail() -> None:
            await asyncio.sleep(0.05)
            asyncio.get_running_loop().call_later(0.05, hold.release)
            raise ValueError("another task")

        async def group() -> None:
            with suppress(ExceptionGroup):
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(query(sql="slow"))
                    await hold.wait_entered()
                    tasks.create_task(fail())

        self.task = asyncio.create_task(group())
        await hold.wait_entered()

    async def test_task_that_fails_when_it_is_ended(self) -> None:
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _, context: self.steps.append(str(context["message"])))

        async def work() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                raise ValueError("cleanup")

        self.task = asyncio.create_task(work(), name="the worker")
        await asyncio.sleep(0)

    async def test_statement_cancelled_while_another_pool_closes(self) -> None:
        """The first thing that the end of the test does."""
        hold, closed = self.env.default.hold_sql("slow"), self.env.other.close

        async def close() -> None:
            self.task.cancel()
            asyncio.get_running_loop().call_later(0.02, hold.release)
            await yield_to_the_loop()
            await closed()

        await asyncopation.setup()
        self.env.other.close = close
        self.task = asyncio.create_task(query(sql="slow"))
        await hold.wait_entered()

    async def test_other_pool_that_does_not_open(self) -> None:
        opening = asyncio.Event()

        async def hang() -> None:
            opening.set()
            await asyncio.Event().wait()

        self.env.other.open = hang
        self.task = asyncio.create_task(asyncopation.setup(["other"]))
        await opening.wait()

    async def test_task_cancelled_twice_in_a_block(self) -> None:
        """A second cancel comes while it rolls its block back, as from a ``TaskGroup`` around it."""
        opened = asyncio.Event()

        async def cancel_again() -> None:
            self.env.default.control_during = None
            self.task.cancel()
            await yield_to_the_loop()
            self.steps.append("rolled back")

        async def block() -> None:
            async with asyncopation.async_atomic():
                self.env.default.control_during = cancel_again
                opened.set()
                await asyncio.Event().wait()

        self.task = asyncio.create_task(block())
        await opened.wait()

    async def test_task_whose_last_statement_hangs(self) -> None:
        hold = self.env.default.hold_sql("hangs")

        async def work() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                await query(sql="hangs")

        self.task = asyncio.create_task(work(), name="hanging")
        await asyncio.sleep(0)
        self.steps.append(f"entered: {hold.entered}")

    async def test_task_that_starts_another(self) -> None:
        """Its cleanup starts one that writes in its own cleanup, and so on."""
        self.task = asyncio.create_task(self._writes_when_it_ends(3))
        await asyncio.sleep(0)

    async def _writes_when_it_ends(self, others: int) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await query(sql=f"cleanup {others}")
            if others:
                self.task = asyncio.create_task(self._writes_when_it_ends(others - 1))
                await asyncio.sleep(0)

    async def test_task_that_never_stops_starting_others(self) -> None:
        async def again() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                if not self.env.default.closed:  # or the loop could not end either
                    self.task = asyncio.create_task(again())
                    await asyncio.sleep(0)

        self.task = asyncio.create_task(again(), name="hydra")
        await asyncio.sleep(0)

    async def test_task_that_ignores_the_cancel(self) -> None:
        async def stubborn() -> None:
            while True:
                try:
                    await asyncio.sleep(0.2)
                except asyncio.CancelledError:
                    if self.env.default.closed:  # the loop ends
                        raise

        self.task = asyncio.create_task(stubborn(), name="stubborn")
        await asyncio.sleep(0)

    async def test_generator_that_writes_when_the_loop_ends(self) -> None:
        async def rows() -> Any:
            try:
                yield 1
            finally:
                await query(sql="too late")

        self.rows = rows()
        await anext(self.rows)

    async def test_pool_of_another_alias(self) -> None:
        """A pool with a task of its own, which ``close()`` ends."""
        opened, closed = self.env.other.open, self.env.other.close

        async def work() -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError as exc:
                self.steps.append(f"ended by {exc}")

        async def open_with_a_task() -> None:
            await opened()
            self.task = asyncio.create_task(work())

        async def close_the_task() -> None:
            self.task.cancel("close()")
            await self.task
            await closed()

        self.env.other.open, self.env.other.close = open_with_a_task, close_the_task
        await asyncopation.setup()
        await asyncio.sleep(0)
        self.steps.append(f"other open: {is_open(self.env, 'other')}")

    async def test_fails_with_a_pool_that_does_not_close(self) -> None:
        async def refuse() -> None:
            raise ValueError("close")

        await asyncopation.setup()
        self.env.other.close = refuse
        raise AssertionError("test")


class FailsTwice(WithoutDjangosConnection):
    """The test fails, and then its teardown, in a way that says something else."""

    async def asyncTearDown(self) -> None:
        if "skip" in self._testMethodName:
            pytest.skip("teardown")
        if "pytest_fail" in self._testMethodName:
            pytest.fail("teardown")
        if "interrupted" in self._testMethodName:
            raise KeyboardInterrupt
        if "without_a_str" in self._testMethodName:
            self.env.default.close = _close_without_a_str
        if "without_a_repr" in self._testMethodName:
            raise type("Odd", (ValueError,), {"__repr__": _broken_repr})
        if "is_cancelled" in self._testMethodName:
            task = asyncio.current_task()
            assert task is not None
            task.cancel("from outside")
            await asyncio.sleep(1)
        if "cancelled_task" in self._testMethodName:
            task = asyncio.create_task(asyncio.sleep(1))
            task.cancel()
            await task

    async def test_skip(self) -> None:
        raise AssertionError("test")

    async def test_pytest_fail(self) -> None:
        raise AssertionError("test")

    async def test_without_a_str(self) -> None:
        raise AssertionError("test")

    async def test_without_a_repr(self) -> None:
        raise AssertionError("test")

    async def test_interrupted(self) -> None:
        raise AssertionError("test")

    async def test_is_cancelled(self) -> None:
        raise AssertionError("test")

    async def test_cancelled_task(self) -> None:
        raise AssertionError("test")

    async def test_cancelled_task_after_a_cancel_that_was_caught(self) -> None:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.sleep(0)
        raise AssertionError("test")


class Skips(WithoutDjangosConnection):
    """Each says that it did not fail, and leaves something that did."""

    async def asyncTearDown(self) -> None:
        if "teardown" in self._testMethodName:
            raise ValueError("teardown")

    async def test_nothing_else(self) -> None:
        self.skipTest("why")

    async def test_teardown_fails(self) -> None:
        self.skipTest("why")

    async def test_transaction_is_lost(self) -> None:
        self.env.default.fail_next("rollback_to_savepoint", ValueError("no such savepoint"))
        self.skipTest("why")

    async def test_transaction_is_lost_for_pytest(self) -> None:
        self.env.default.fail_next("rollback_to_savepoint", ValueError("no such savepoint"))
        pytest.skip("why")

    async def test_transaction_is_lost_for_an_xfail(self) -> None:
        self.env.default.fail_next("rollback_to_savepoint", ValueError("no such savepoint"))
        pytest.xfail("why")

    async def test_pool_of_another_alias_does_not_close(self) -> None:
        async def refuse() -> None:
            raise ValueError("close")

        await asyncopation.setup()
        self.env.other.close = refuse
        self.skipTest("why")

    async def test_task_does_not_end(self) -> None:
        async def stubborn() -> None:
            while not self.env.default.closed:
                with suppress(asyncio.CancelledError):
                    await asyncio.sleep(0.2)

        self.task = asyncio.create_task(stubborn())
        await asyncio.sleep(0)
        self.skipTest("why")


class Both(WithoutDjangosConnection):
    databases: set[str] | str = {"default", "other"}  # noqa: RUF012 - as Django declares it

    async def test_databases(self) -> None:
        await query("default")
        await query("other")


class All(Both):
    databases = "__all__"


class Longer(WithoutDjangosConnection):
    rollback_timeout = 7

    async def test_limit(self) -> None:
        found = registry.entry("default", asyncio.get_running_loop())
        assert found is not None
        self.steps.append(str(found.driver.turns.timeout))  # ty: ignore[missing-attribute]


@dataclass(frozen=True)
class Outcome:
    failures: list[str]
    """What the runner prints of each."""
    errors: list[str]
    skipped: list[str]
    steps: list[str]
    sent: list[str]
    """To ``default``."""
    sent_to_other: list[str]
    open: list[str]
    """The aliases whose pool is open after it."""
    leaked: list[Any]


def run(env: ExecEnv, case: type[WithoutDjangosConnection], name: str) -> Outcome:
    steps: list[str] = []
    found = type(case.__name__, (case,), {"env": env, "steps": steps})(name)
    result = unittest.TestResult()
    found(result)
    registry.purge_closed_loops()
    return Outcome(
        [text for _, text in result.failures],
        [text for _, text in result.errors],
        [reason for _, reason in result.skipped],
        steps,
        [str(s.sql or s.kind) for s in env.default.statements],
        [str(s.sql or s.kind) for s in env.other.statements],
        [name for name in env.drivers if is_open(env, name)],
        registry.take_leaked(),
    )


async def run_alone(env: ExecEnv, case: type[WithoutDjangosConnection], name: str) -> Outcome:
    """``run()`` with a loop of its own. Not with ``to_thread()``: that may take a thread that ``sync_to_async()`` has used
    in an earlier test, and asgiref then goes on using the loop of that call, which is the one of all tests here."""
    with ThreadPoolExecutor(max_workers=1) as thread:
        return await asyncio.get_running_loop().run_in_executor(thread, run, env, case, name)


async def outcome(env: ExecEnv, case: str, name: str) -> Outcome:
    return await run_alone(env, CASES[case], name)


async def query_after_a_test_on_the_same_loop(env: ExecEnv) -> Any:
    """A runner that is itself called with ``sync_to_async`` has its tests run on the loop of its caller."""
    ran = await sync_to_async(run)(env, Steps, "test_passes")
    assert ran.errors == ran.failures == []
    env.default.opened = False
    return await query()


async def query_between_the_rollback_and_the_end(env: ExecEnv, monkeypatch: Any) -> Any:
    """The runner's loop has a pool of its own, which the test used: a task asks for it when the transaction is gone and
    ``close()`` has not begun. Its error, and what was sent."""
    await asyncopation.setup(["default"])
    late: list[asyncio.Task[Any]] = []
    take_away = registry.take_away

    def then_ask(alias: str, loop: asyncio.AbstractEventLoop) -> registry.Entry:
        entry = take_away(alias, loop)
        late.append(loop.create_task(raised_by(query(sql="late"))))
        return entry

    monkeypatch.setattr(registry, "take_away", then_ask)
    ran = await sync_to_async(run)(env, Steps, "test_passes")
    assert ran.errors == ran.failures == []
    return await late[0], ran.sent


class LeavesACallback(WithoutDjangosConnection):
    """Of something that lives longer than the test: no task yet when the test ends."""

    later: ClassVar[asyncio.Future[None]]
    late: ClassVar[list[asyncio.Task[Any]]]

    async def test_callback(self) -> None:
        self.later.add_done_callback(
            lambda _: self.late.append(asyncio.create_task(raised_by(query(sql="late"))))
        )


async def callback_after_a_test_on_the_same_loop(
    env: ExecEnv,
) -> tuple[BaseException | None, Any, list[str]]:
    """The error of its query, what a query of the runner itself gives then, and what the callback's sent."""
    later: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    late: list[asyncio.Task[Any]] = []
    case = type("Case", (LeavesACallback,), {"later": later, "late": late})
    ran = await sync_to_async(run)(env, case, "test_callback")
    assert ran.errors == ran.failures == []
    env.default.opened = False
    later.set_result(None)
    await yield_to_the_loop()
    error = await late[0]
    return error, await query(), [str(s.sql) for s in env.default.statements if s.sql == "late"]


async def callback_inside_the_next_test(env: ExecEnv) -> BaseException | None:
    """It is of a test that has ended, and the next one has the transaction."""
    later: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    late: list[asyncio.Task[Any]] = []
    case = type("Case", (LeavesACallback,), {"later": later, "late": late})
    ran = await sync_to_async(run)(env, case, "test_callback")
    assert ran.errors == ran.failures == []
    env.default.opened = False
    async with rolled_back():
        later.set_result(None)
        await yield_to_the_loop()
        return await late[0]


CASES: dict[str, type[WithoutDjangosConnection]] = {
    "steps": Steps,
    "ends": Ends,
    "skips": Skips,
    "fails twice": FailsTwice,
    "hanging": type("Hanging", (Ends,), {"rollback_timeout": 0.05}),
    "both": Both,
    "all": All,
    "longer": Longer,
}


def _broken_repr(_: BaseException) -> str:
    raise RuntimeError("no repr")


async def _close_without_a_str() -> None:
    raise type("Odd", (ValueError,), {"__str__": _broken_repr, "__repr__": lambda _: "Odd()"})


class InSynchronousHooks(WithoutDjangosConnection):
    """Each hook runs a query in a loop of its own, as code with ``async_to_sync()`` does."""

    hook: ClassVar[str]

    @classmethod
    def query_in(cls, hook: str) -> None:
        if cls.hook == hook:
            async_to_sync(query)(sql=hook)

    @classmethod
    def setUpTestData(cls) -> None:
        cls.query_in("setUpTestData")

    def setUp(self) -> None:
        self.query_in("setUp")

    def tearDown(self) -> None:
        self.query_in("tearDown")

    async def test_passes(self) -> None:
        self.steps.append("test")


class LeavesATaskWithoutItsContext(WithoutDjangosConnection):
    """As ``ApplicationCommunicator`` runs an application."""

    async def test_task(self) -> None:
        async def work() -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError as exc:
                self.steps.append(str(exc))

        self.task = asyncio.create_task(work(), context=contextvars.Context())
        await asyncio.sleep(0)


async def with_a_task_of_the_pool(env: ExecEnv) -> tuple[list[str], list[str]]:
    """The pool that the test opens has a task: what ended it, and what ended the one of the test."""
    opened, closed = env.default.open, env.default.close
    ended: list[str] = []
    tasks: list[asyncio.Task[None]] = []

    async def work() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as exc:
            ended.append(str(exc))

    async def open_with_a_task() -> None:
        await opened()
        tasks.append(asyncio.create_task(work()))
        await asyncio.sleep(0)

    async def close_the_task() -> None:
        tasks[0].cancel("close()")
        await tasks[0]
        await closed()

    env.default.open, env.default.close = open_with_a_task, close_the_task
    ran = await run_alone(env, LeavesATaskWithoutItsContext, "test_task")
    assert ran.errors == ran.failures == []
    return ended, ran.steps


async def in_the_context_of_the_class(
    env: ExecEnv,
) -> tuple[list[str], BaseException | None, list[str]]:
    """What a fixture does between ``setUpClass()`` and the test: the pools that ``setup()`` opens, the error of a query
    on them, and what was sent."""
    with registry.around_a_test():
        await asyncopation.setup()
        found = [name for name in env.drivers if is_open(env, name)]
        error = await raised_by(query())
        await asyncopation.close()
    return found, error, [str(s.sql) for s in env.default.statements]


def query_in_a_hook(env: ExecEnv, hook: str, monkeypatch: Any) -> tuple[list[str], list[str]]:
    """The errors of a whole class, and what was sent."""
    monkeypatch.setattr(TestCase, "setUpClass", classmethod(lambda cls: cls.setUpTestData()))
    monkeypatch.setattr(TestCase, "tearDownClass", classmethod(lambda _: None))
    attributes = {"env": env, "steps": [], "hook": hook}
    case = type("Case", (InSynchronousHooks,), attributes)
    result = unittest.TestResult()
    unittest.TestSuite([case("test_passes")]).run(result)
    assert registry._test.get() is None
    registry.purge_closed_loops()
    errors = [text.strip().splitlines()[-1] for _, text in result.errors]
    return errors, [str(s.sql) for s in env.default.statements if s.sql == hook]


@unittest.expectedFailure
class Expected(WithoutDjangosConnection):
    """``expectedFailure`` with something else that fails."""

    async def asyncSetUp(self) -> None:
        if "setup_of_pytest" in self._testMethodName:
            pytest.fail("setup")
        if "setup" in self._testMethodName:
            raise ValueError("setup")

    async def asyncTearDown(self) -> None:
        if "teardown_of_pytest" in self._testMethodName:
            pytest.fail("teardown")
        if "teardown_skips" in self._testMethodName:
            self.skipTest("teardown")
        if "teardown" in self._testMethodName:
            raise ValueError("teardown")

    def _lose(self) -> None:
        self.env.default.fail_next("rollback_to_savepoint", ValueError("no such savepoint"))

    async def test_fails(self) -> None:
        raise AssertionError("test")

    async def test_passes(self) -> None:
        pass

    async def test_passes_and_is_lost(self) -> None:
        self._lose()

    async def test_fails_and_is_lost(self) -> None:
        self._lose()
        raise AssertionError("test")

    async def test_passes_and_teardown_fails(self) -> None:
        pass

    async def test_setup_fails(self) -> None:
        pass

    async def test_setup_of_pytest_fails(self) -> None:
        pass

    async def test_teardown_of_pytest_fails(self) -> None:
        pass

    async def test_fails_and_teardown_skips(self) -> None:
        raise AssertionError("test")


def expected_failure(env: ExecEnv, name: str) -> tuple[int, int, list[str]]:
    """How often the runner counts an expected failure and an unexpected success, and its errors."""
    result = unittest.TestResult()
    type("Case", (Expected,), {"env": env, "steps": []})(name)(result)
    registry.purge_closed_loops()
    assert result.failures == []
    errors = [text for _, text in result.errors]
    return len(result.expectedFailures), len(result.unexpectedSuccesses), errors


class LeavesAWorker(WithoutDjangosConnection):
    """It opened the pool of another alias, too."""

    worker: ClassVar[list[asyncio.Task[Any]]]

    async def test_worker(self) -> None:
        await asyncopation.setup()
        self.worker.append(asyncio.create_task(asyncio.Event().wait()))
        await asyncio.sleep(0)


async def cancelled_while_a_pool_closes(
    env: ExecEnv, alias: str, *, open_before: bool = False, fails: bool = False
) -> tuple[BaseException | None, bool, list[str], bool]:
    """A test on a loop that goes on is cancelled at its end, while the pool of ``alias`` closes: its error, whether the
    task that it left has ended, the pools that are open, and whether the loop still refuses to open one."""
    closing, go_on = asyncio.Event(), asyncio.Event()
    driver = env.drivers[alias]
    closed = driver.close

    async def slow_close() -> None:
        closing.set()
        await go_on.wait()
        await closed()
        if fails:
            raise ValueError("close")

    if open_before:
        await asyncopation.setup([alias])
    driver.close = slow_close
    worker: list[asyncio.Task[Any]] = []
    loop = asyncio.get_running_loop()
    case = type("Case", (LeavesAWorker,), {"env": env, "steps": [], "worker": worker})(
        "test_worker"
    )
    running = asyncio.create_task(raised_by(case._wrapped(case.test_worker, [])()))
    await closing.wait()
    running.cancel()
    await yield_to_the_loop()
    go_on.set()
    error = await running
    registry.after_test(loop)
    found = [name for name in env.drivers if is_open(env, name)]
    ended = worker[0].done()
    worker[0].cancel()
    return error, ended, found, registry.is_closing(loop)


async def child_of_another_task(env: ExecEnv) -> bool:
    """A task of the runner's own loop starts one while the test runs: whether that is still running after the test."""
    children: list[asyncio.Task[Any]] = []
    begun, started = asyncio.Event(), asyncio.Event()

    async def service() -> None:
        await begun.wait()
        children.append(asyncio.create_task(asyncio.Event().wait()))
        started.set()

    class During(WithoutDjangosConnection):
        async def test_during(self) -> None:
            begun.set()
            await started.wait()

    other = asyncio.create_task(service())
    ran = await sync_to_async(run)(env, During, "test_during")
    assert ran.errors == ran.failures == []
    await other
    await yield_to_the_loop()
    is_running = not children[0].done()
    children[0].cancel()
    return is_running


async def stopped_by(env: ExecEnv, name: str, *, is_expected: bool) -> BaseException | None:
    """What reaches the caller of the test method itself, without a runner that catches it. The failure of the test may
    be an expected one."""
    attributes = {"env": env, "steps": [], "__unittest_expecting_failure__": is_expected}
    case = type("Case", (FailsTwice,), attributes)(name)
    error = await raised_by(case._wrapped(getattr(case, name), [])())
    registry.after_test(asyncio.get_running_loop())
    return error


def class_that_is_skipped_in_its_setup(monkeypatch: Any) -> tuple[list[str], bool, bool]:
    """``pytest.skip()`` in ``setUpTestData()``, called as pytest does it: what was done to Django's side, and whether a
    later test finds the check of Django's connection, or the Context of the class."""
    done: list[str] = []

    def begin_and_skip(_: type[TestCase]) -> None:
        done.append("begin")
        pytest.skip("no data")

    monkeypatch.setattr(TestCase, "setUpClass", classmethod(begin_and_skip))
    monkeypatch.setattr(TestCase, "tearDownClass", classmethod(lambda _: done.append("roll back")))
    case = type("Case", (Steps,), {})
    with suppress(pytest.skip.Exception):
        case.setUpClass()
    return done, django_guard._in_a_transaction("default"), registry.is_before_its_test()


async def task_of_a_synchronous_hook(env: ExecEnv) -> tuple[BaseException | None, list[str]]:
    """``setUp()`` starts a task on the loop of the runner, which queries in the moment in which the transaction is about
    to be opened: its error, and what was sent before BEGIN."""
    late: list[asyncio.Task[Any]] = []
    hold = env.default.hold_controls()

    async def start() -> None:
        async def later() -> BaseException | None:
            await hold.wait_entered()
            error = await raised_by(query(sql="early"))
            hold.release()
            return error

        late.append(asyncio.create_task(later()))

    class InSetUp(Steps):
        def setUp(self) -> None:
            async_to_sync(start)()

    await asyncopation.setup(["default"])
    ran = await sync_to_async(run)(env, InSetUp, "test_passes")
    assert ran.errors == ran.failures == []
    return await late[0], [sql for sql in ran.sent if sql == "early"]


async def with_a_task_of_the_driver(env: ExecEnv) -> tuple[list[str], list[str]]:
    """A driver whose statements run in tasks of their own, as those of python-oracledb do, and one that takes longer than
    the limit when the test ends: who cancelled it, and the errors of the runner."""
    ended: list[str] = []

    async def on_the_wire() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as exc:
            ended.append(str(exc))

    async def statement() -> None:
        call = asyncio.create_task(on_the_wire())
        try:
            await asyncio.wait({call})
        except asyncio.CancelledError:
            call.cancel("by the driver")
            await asyncio.wait({call})
            raise

    class Slow(WithoutDjangosConnection):
        rollback_timeout = 0.05

        async def test_slow(self) -> None:
            self.env.default.during = statement
            self.task = asyncio.create_task(query(sql="slow"))
            await asyncio.sleep(0.01)

    ran = await run_alone(env, Slow, "test_slow")
    return ended, ran.errors


def class_that_cannot_be_configured(monkeypatch: Any) -> tuple[list[str], list[str]]:
    """``setUpClass()`` whose second ``configure()`` is refused: what was done to Django's side, and the errors."""
    done: list[str] = []

    def configure() -> None:
        done.append("configure")
        if done.count("configure") == 2:
            raise RuntimeError("a driver is open")

    monkeypatch.setattr(rollback_cases, "configure_if_changed", configure)
    monkeypatch.setattr(TestCase, "setUpClass", classmethod(lambda _: done.append("begin")))
    monkeypatch.setattr(TestCase, "tearDownClass", classmethod(lambda _: done.append("roll back")))
    result = unittest.TestResult()
    unittest.TestSuite([Steps("test_passes")]).run(result)
    return done, [text.strip().splitlines()[-1] for _, text in result.errors]


def aliases_of(databases: Any) -> list[str]:
    return type("Case", (RollbackTestCase,), {"databases": databases})._rolled_back_aliases()
