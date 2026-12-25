"""A synchronous scripted loop for the sans-I/O cores of ``async_atomic`` (ADR-0011 Decision 2).

``run_scripted`` serves the control requests of ``enter_core`` / ``exit_core`` the way the drive
loop does (Decision 3): every request is recorded; the request at a scripted index fails with the
scripted exception - an ``Exception`` is thrown into the core, a ``BaseException`` ends it with
``close()`` and is the run's error. No database, no event loop. State builders and hook values
keep the core tests straight-line.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Generator, Mapping
from dataclasses import dataclass, field
from typing import Any

from asyncopation.transaction.core import AtomicState, Block, ExitResult, exit_core


@dataclass
class Scripted:
    """What a core asked for, what it returned and what it raised."""

    requests: list[Any] = field(default_factory=list)
    result: Any = None
    error: BaseException | None = None


def run_scripted(core: Any, failures: Mapping[int, BaseException] | None = None) -> Scripted:
    """Drive ``core``; ``failures[i]`` is raised by the ``i``-th request (0-based)."""
    scripted = dict(failures or {})
    run = Scripted()
    try:
        request = next(core)
        while True:
            index = len(run.requests)
            run.requests.append(request)
            failure = scripted.get(index)
            if failure is None:
                request = core.send(None)
            elif isinstance(failure, Exception):
                request = core.throw(failure)
            else:
                core.close()
                run.error = failure
                return run
    except StopIteration as stop:
        run.result = stop.value
    except NotImplementedError:  # the red phase: an unimplemented core fails loudly
        raise
    except BaseException as exc:  # what the core raised
        run.error = exc
    return run


def outermost(**fields: Any) -> AtomicState:
    """The state of a transaction whose only open block is the outermost one."""
    return AtomicState(atomic_blocks=[Block()], savepoint_ids=[], **fields)


def nested(sid: str | None = "s_x1", **fields: Any) -> AtomicState:
    """The state of a transaction with an outermost block and one nested block (``sid``)."""
    return AtomicState(atomic_blocks=[Block(), Block()], savepoint_ids=[sid], **fields)


def exit_innermost(
    state: AtomicState, exc: BaseException | None, *, broken: bool
) -> Generator[Any, None, ExitResult]:
    """``exit_core`` for the innermost open block of ``state`` (the block a correct exit leaves)."""
    return exit_core(state, state.atomic_blocks[-1], exc, broken=broken)


def open_blocks(count: int) -> AtomicState:
    """A healthy state with ``count`` open blocks and a savepoint for each nested one."""
    sids: list[str | None] = [f"s_x{n}" for n in range(1, count)]
    return AtomicState(atomic_blocks=[Block() for _ in range(count)], savepoint_ids=sids)


def named_hook(name: str) -> Callable[[], None]:
    """A distinct no-op callback named ``name`` (hooks are compared by identity)."""

    def hook() -> None:
        return None

    hook.__qualname__ = hook.__name__ = name
    return hook


def hook_entry(sids: set[str | None], name: str, robust: bool = False) -> tuple[Any, ...]:
    """A ``run_on_commit`` entry: ``(sids, func, robust)``."""
    return (set(sids), named_hook(name), robust)


def hook_names(state: AtomicState) -> list[str]:
    """The names of the hooks still registered, in order."""
    return [_name_of(func) for _sids, func, _robust in state.run_on_commit]


def _name_of(func: Any) -> str:
    return func.__name__


def shape(state: AtomicState) -> tuple[int, int]:
    """``(len(atomic_blocks), len(savepoint_ids))``."""
    return len(state.atomic_blocks), len(state.savepoint_ids)


def enter_twice(state: AtomicState) -> list[Any]:
    """Enter two nested blocks in a row; the requests of both."""
    from asyncopation.transaction.core import enter_core

    first = run_scripted(enter_core(state, Block(), broken=False))
    second = run_scripted(enter_core(state, Block(), broken=False))
    return [*first.requests, *second.requests]


def check_durable_error(state: AtomicState | None, durable: bool) -> BaseException | None:
    """What ``check_durable`` raised, ``None`` when it passed."""
    from asyncopation.transaction.core import check_durable

    try:
        check_durable(state, durable)
    except NotImplementedError:
        raise
    except BaseException as exc:
        return exc
    return None


async def raised_by(awaitable: Awaitable[Any]) -> BaseException | None:
    """The exception ``awaitable`` raises (cancellation included), ``None`` when it returns; a
    ``NotImplementedError`` (an unimplemented interface) propagates so that it fails the test."""
    try:
        await awaitable
    except NotImplementedError:
        raise
    except BaseException as exc:
        return exc
    return None
