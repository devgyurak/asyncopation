"""One table of throw / close / note cases for every loop that drives a sans-I/O core.

ADR-0007 (Option D and Decision 1, amended for #19) and ADR-0011 Decision 3 give all loops one
contract: an ``Exception`` raised while serving a request is thrown into the core (which may catch
it and go on); a ``CancelledError`` or another ``BaseException`` is not thrown in - the loop ends
the core with ``close()`` and re-raises the original; an ``Exception`` raised by ``close()`` (a
``finally`` that raises, a core that ignores ``GeneratorExit``) becomes a note on the original,
formatted defensively; a ``BaseException`` raised by ``close()`` propagates instead.

A loop is an adapter (``Loop``): a *step* - a sub-generator that yields one request of the kinds the
loop serves - and a ``run`` coroutine that makes the next served request fail with the scripted
exception and drives the core. The contract cores (``returning``, ``catching``, ...) are written
once over any step, so every case runs unchanged against every loop. There are three adapters:
``engine.runner.run_core`` (a ``Compile`` + ``Execute`` step; the statement fails),
``engine.runner.run_scopeless_core`` (an ``Evaluate`` step; the statement of the evaluation fails)
and ``transaction.atomic.drive`` (a ``_SavepointCreate`` step on a pinned executor; the control
call fails).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass
from typing import Any

import pytest

from tests.support.engine.runs import BrokenRepr, Interrupt
from tests.support.executors.fakes import ExecEnv

type Step = Callable[[], Generator[Any, Any, Any]]
type CoreBuilder = Callable[[Step, list[str]], Generator[Any, Any, Any]]
type Runner = Callable[
    [ExecEnv, Callable[[Step], Generator[Any, Any, Any]], BaseException | None], Awaitable[Any]
]


# -- contract cores (written once, over any loop's step) ----------------------------------------
def returning(step: Step, log: list[str]) -> Generator[Any, Any, str]:
    yield from step()
    return "done"


def catching(step: Step, log: list[str]) -> Generator[Any, Any, str]:
    """Handles the error of its request and returns."""
    try:
        yield from step()
    except Exception as exc:
        log.append(type(exc).__name__)
        return f"caught {exc}"
    return "no error"


def continuing(step: Step, log: list[str]) -> Generator[Any, Any, str]:
    """Handles the error of its request and asks for another one."""
    try:
        yield from step()
    except Exception as exc:
        log.append(type(exc).__name__)
        yield from step()
        return "continued"
    return "no error"


def recording(step: Step, log: list[str]) -> Generator[Any, Any, str]:
    """Records every exception that reaches it and lets it go on."""
    try:
        yield from step()
    except BaseException as exc:
        log.append(type(exc).__name__)
        raise
    return "done"


def stubborn(step: Step, log: list[str]) -> Generator[Any, Any, str]:
    """Ignores ``GeneratorExit`` and yields again, so ``close()`` raises ``RuntimeError``."""
    try:
        yield from step()
    except GeneratorExit:
        log.append("ignored GeneratorExit")
        yield from step()
    return "done"


def raising_finally(error: BaseException) -> CoreBuilder:
    """A core whose cleanup raises ``error``."""

    def core(step: Step, log: list[str]) -> Generator[Any, Any, str]:
        try:
            yield from step()
        finally:
            log.append("finally")
            raise error

    return core


# -- the table ------------------------------------------------------------------------------
@dataclass(frozen=True)
class Outcome:
    returned: Any = None
    raised: str | None = None
    """The type name of what the run raised."""
    is_failure: bool = False
    """The run raised the very exception the request failed with."""
    notes: tuple[str, ...] = ()
    core_saw: tuple[str, ...] = ()


@dataclass(frozen=True)
class Case:
    failure: Callable[[], BaseException | None]
    core: CoreBuilder
    expected: Outcome


def _note(text: str) -> str:
    return f"closing the core also raised {text}"


CASES: dict[str, Case] = {
    "a-core-that-is-not-failed-returns-its-value": Case(
        lambda: None, returning, Outcome(returned="done")
    ),
    "an-exception-is-thrown-into-the-core": Case(
        lambda: ValueError("boom"),
        catching,
        Outcome(returned="caught boom", core_saw=("ValueError",)),
    ),
    "a-core-may-go-on-after-a-thrown-exception": Case(
        lambda: ValueError("boom"),
        continuing,
        Outcome(returned="continued", core_saw=("ValueError",)),
    ),
    "an-exception-the-core-does-not-handle-propagates": Case(
        lambda: ValueError("boom"),
        recording,
        Outcome(raised="ValueError", is_failure=True, core_saw=("ValueError",)),
    ),
    "a-cancellation-is-not-thrown-in-the-core-is-closed": Case(
        asyncio.CancelledError,
        recording,
        Outcome(raised="CancelledError", is_failure=True, core_saw=("GeneratorExit",)),
    ),
    "a-base-exception-is-not-thrown-in-the-core-is-closed": Case(
        lambda: Interrupt("interrupted"),
        recording,
        Outcome(raised="Interrupt", is_failure=True, core_saw=("GeneratorExit",)),
    ),
    "an-exception-from-close-is-a-note-on-the-cancellation": Case(
        asyncio.CancelledError,
        raising_finally(ValueError("cleanup failed")),
        Outcome(
            raised="CancelledError",
            is_failure=True,
            notes=(_note("ValueError('cleanup failed')"),),
            core_saw=("finally",),
        ),
    ),
    "an-exception-from-close-is-a-note-on-a-base-exception": Case(
        lambda: Interrupt("interrupted"),
        raising_finally(RuntimeError("cleanup failed")),
        Outcome(
            raised="Interrupt",
            is_failure=True,
            notes=(_note("RuntimeError('cleanup failed')"),),
            core_saw=("finally",),
        ),
    ),
    "a-core-ignoring-generator-exit-is-a-note": Case(
        asyncio.CancelledError,
        stubborn,
        Outcome(
            raised="CancelledError",
            is_failure=True,
            notes=(_note("RuntimeError('generator ignored GeneratorExit')"),),
            core_saw=("ignored GeneratorExit",),
        ),
    ),
    "a-close-error-whose-repr-fails-is-named-by-its-type": Case(
        asyncio.CancelledError,
        raising_finally(BrokenRepr()),
        Outcome(
            raised="CancelledError",
            is_failure=True,
            notes=(_note("BrokenRepr (its repr failed)"),),
            core_saw=("finally",),
        ),
    ),
    "a-base-exception-from-close-propagates": Case(
        asyncio.CancelledError,
        raising_finally(Interrupt("cleanup interrupted")),
        Outcome(raised="Interrupt", is_failure=False, core_saw=("finally",)),
    ),
}


# -- the loops ------------------------------------------------------------------------------
def _raise_once(failure: BaseException) -> Callable[[], Awaitable[None]]:
    """A driver gate that raises ``failure`` the first time it is awaited, then lets calls pass."""
    pending = [failure]

    async def gate() -> None:
        if pending:
            raise pending.pop()

    return gate


def _engine_step() -> Generator[Any, Any, Any]:
    from asyncopation.engine.compiled import ResultKind
    from asyncopation.engine.runner import Compile, Execute
    from tests.support.engine.cores import book_query

    compiled = yield Compile(book_query(), ResultKind.MULTI)
    return (yield Execute(compiled))


async def _run_engine(
    env: ExecEnv, build: Callable[[Step], Generator[Any, Any, Any]], failure: BaseException | None
) -> Any:
    from asyncopation.engine.runner import run_core

    if failure is not None:
        env.default.during = _raise_once(failure)  # the statement of `Execute` fails
    core = build(_engine_step)  # referenced: garbage collection must not close it
    return await run_core(core, "default")


def _scopeless_step() -> Generator[Any, Any, Any]:
    from asyncopation.engine.runner import Evaluate
    from harness.catalog.models import Book

    return (yield Evaluate(Book.objects.all()))


async def _run_scopeless(
    env: ExecEnv, build: Callable[[Step], Generator[Any, Any, Any]], failure: BaseException | None
) -> Any:
    from asyncopation.engine.runner import run_scopeless_core

    env.default.queue([], [])  # an empty result for each evaluation a contract core asks for
    if failure is not None:
        env.default.during = _raise_once(failure)  # the statement of `Evaluate` fails
    core = build(_scopeless_step)  # referenced: garbage collection must not close it
    return await run_scopeless_core(core)


def _control_step() -> Generator[Any, Any, Any]:
    from asyncopation.transaction.core import _SavepointCreate

    return (yield _SavepointCreate("s_x1"))


async def _run_drive(
    env: ExecEnv, build: Callable[[Step], Generator[Any, Any, Any]], failure: BaseException | None
) -> Any:
    from asyncopation.connection.executor import pin
    from asyncopation.transaction.atomic import drive

    async with pin("default") as executor:
        if failure is not None:
            env.default.control_during = _raise_once(failure)  # the SAVEPOINT call fails
        core = build(_control_step)  # referenced: garbage collection must not close it
        return await drive(core, executor)


@dataclass(frozen=True)
class Loop:
    name: str
    run: Runner


LOOPS = [
    Loop("run_core", _run_engine),
    Loop("drive", _run_drive),
    Loop("run_scopeless_core", _run_scopeless),
]

LOOP_FUNCTIONS = [
    ("asyncopation.engine.runner", "run_core"),
    ("asyncopation.transaction.atomic", "drive"),
    ("asyncopation.engine.runner", "run_scopeless_core"),
]
"""Every loop that drives a sans-I/O core, known or announced: ``(module, function)``."""


def existing_loop_names() -> list[str]:
    """The names of the ``LOOP_FUNCTIONS`` that exist in ``src`` today."""
    import importlib

    return sorted(
        name for module, name in LOOP_FUNCTIONS if hasattr(importlib.import_module(module), name)
    )


def contract_loop_names() -> list[str]:
    """The names of the loops the contract table runs against."""
    return sorted(loop.name for loop in LOOPS)


LOOP_PARAMS = [pytest.param(loop, id=loop.name) for loop in LOOPS]
CASE_PARAMS = [pytest.param(case, id=name) for name, case in CASES.items()]


async def run_case(loop: Loop, case: Case, env: ExecEnv) -> Outcome:
    """Run ``case`` through ``loop`` and describe how the run ended."""
    log: list[str] = []
    failure = case.failure()

    def build(step: Step) -> Generator[Any, Any, Any]:
        return case.core(step, log)

    try:
        returned = await loop.run(env, build, failure)
    except NotImplementedError:  # the red phase: an unimplemented loop fails loudly
        raise
    except BaseException as exc:
        return Outcome(
            raised=type(exc).__name__,
            is_failure=exc is failure,
            notes=tuple(getattr(exc, "__notes__", ())),
            core_saw=tuple(log),
        )
    return Outcome(returned=returned, core_saw=tuple(log))
