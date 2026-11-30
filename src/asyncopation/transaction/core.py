"""Sans-I/O cores of ``async_atomic`` (ADR-0011 Decisions 2, 4-9; ADR-0007 Decision 1 amendment).

``enter_core`` / ``exit_core`` are Django's ``Atomic.__enter__`` / ``Atomic.__exit__`` with every
connection call turned into a private control request; ``AtomicState`` holds what Django keeps on
the connection (``atomic_blocks``, ``savepoint_ids``, ``needs_rollback``, ``run_on_commit``,
``savepoint_state``), one per transaction, attached to the pinned executor (``transaction`` slot).
The cores contain no ``await`` and no I/O; ``asyncopation.transaction.atomic`` drives them.
"""

# Ported from django/db/transaction.py::Atomic.__enter__, Atomic.__exit__ @ 6.1.3
# Ported from django/db/backends/base/base.py::BaseDatabaseWrapper.on_commit, savepoint, savepoint_rollback, rollback @ 6.1.3
# Changes: every connection call is a request (`_Begin`, `_Commit`, `_Rollback`, `_SavepointCreate`,
# `_SavepointRelease`, `_SavepointRollback`); the state lives on `AtomicState`, not the connection;
# dropped: `_from_testcase`, the non-autocommit entry branch (`commit_on_exit = False`), Django's
# `connection.close()` after a failed ROLLBACK (the driver resets the connection on return); a broken
# executor takes the `closed_in_transaction` branch; savepoint ids come from a per-transaction
# counter (`s_x{n}`); `rollback_exc` is set with every `needs_rollback = True`; a nested exit that
# fails with an exception the ported clauses do not handle marks the transaction (ADR-0011).

from __future__ import annotations

from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "AtomicState",
    "Block",
    "ControlCore",
    "ControlRequest",
    "ExitResult",
    "check_durable",
    "enter_core",
    "exit_core",
]

DURABLE_MESSAGE = "A durable atomic block cannot be nested within another atomic block."
"""Django's exact text (``Atomic.__enter__``)."""

MARKED_EXIT_MESSAGE = (
    "The atomic block ended without an exception, but an earlier error marked its transaction "
    "for rollback; its changes were not committed."
)
"""The D3 error of ADR-0011 Decision 7."""


# -- requests (private: ADR-0007 reserves `Savepoint` / `Atomic` for engine requests) ---------
@dataclass(frozen=True, slots=True)
class _Begin:
    """Leave autocommit (``PinnedExecutor.begin``)."""


@dataclass(frozen=True, slots=True)
class _Commit:
    """``PinnedExecutor.commit`` (open streams are closed first)."""


@dataclass(frozen=True, slots=True)
class _Rollback:
    """``PinnedExecutor.rollback`` (it closes open streams itself)."""


@dataclass(frozen=True, slots=True)
class _SavepointCreate:
    sid: str


@dataclass(frozen=True, slots=True)
class _SavepointRelease:
    """RELEASE SAVEPOINT (open streams are closed first)."""

    sid: str


@dataclass(frozen=True, slots=True)
class _SavepointRollback:
    """ROLLBACK TO SAVEPOINT (open streams are closed first)."""

    sid: str


type ControlRequest = (
    _Begin | _Commit | _Rollback | _SavepointCreate | _SavepointRelease | _SavepointRollback
)
type ControlCore[T] = Generator[ControlRequest, None, T]
type Hook = tuple[set[str | None], Callable[[], Any], bool]


# -- state -------------------------------------------------------------------------------
@dataclass(eq=False, slots=True)
class Block:
    """One open ``async_atomic`` block (Django's ``atomic_blocks`` entry)."""

    savepoint: bool = True
    durable: bool = False


@dataclass(eq=False, slots=True)
class AtomicState:
    """Django's per-connection transaction state, one per transaction (ADR-0011 Decision 4).

    It satisfies ``connection.executor.TransactionState`` (``needs_rollback``, ``rollback_exc``):
    the pinned executor reads it to refuse statements while the transaction is marked.
    """

    atomic_blocks: list[Block] = field(default_factory=list)
    savepoint_ids: list[str | None] = field(default_factory=list)
    needs_rollback: bool = False
    rollback_exc: BaseException | None = None
    run_on_commit: list[Hook] = field(default_factory=list)
    savepoint_state: int = 0
    committed: bool = False

    def new_savepoint_id(self) -> str:
        """``s_x{n}`` from the per-transaction counter (Django's ``s{thread}_x{n}`` minus the
        thread id)."""
        raise NotImplementedError

    def mark_for_rollback(self, exc: BaseException | None) -> None:
        """``needs_rollback = True`` and ``rollback_exc = exc`` (ADR-0011 Decision 8)."""
        raise NotImplementedError

    def clear_rollback(self) -> None:
        """The transaction is healthy again: ``needs_rollback = False``, ``rollback_exc = None``."""
        raise NotImplementedError

    def add_hook(self, func: Callable[[], Any], robust: bool) -> None:
        """``BaseDatabaseWrapper.on_commit`` inside a block: ``(set(savepoint_ids), func, robust)``."""
        raise NotImplementedError

    def drop_hooks_of(self, sid: str) -> None:
        """``BaseDatabaseWrapper.savepoint_rollback``: drop every hook registered under ``sid``."""
        raise NotImplementedError

    def take_hooks(self) -> list[Hook]:
        """Swap the hook list out (``run_and_clear_commit_hooks``) and return it."""
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class ExitResult:
    """What ``exit_core`` decided; the caller raises after the pin has exited (Decision 7)."""

    outermost: bool
    marked_exit: bool
    """The block exited without an exception while marked for rollback or broken (D3)."""
    cause: BaseException | None = None
    """``rollback_exc`` at the time of a marked exit (the D3 error is raised ``from`` it)."""


# -- cores -------------------------------------------------------------------------------
def check_durable(state: AtomicState | None, durable: bool) -> None:
    """The durable check of ``Atomic.__enter__``: ``RuntimeError(DURABLE_MESSAGE)`` when a
    durable block is entered inside another block of the same transaction."""
    raise NotImplementedError


def enter_core(state: AtomicState, block: Block, *, broken: bool) -> ControlCore[None]:
    """``Atomic.__enter__``. ``state.atomic_blocks`` empty means outermost: reset the state and
    yield ``_Begin``; otherwise yield ``_SavepointCreate`` when ``block.savepoint`` and the
    transaction is neither marked nor ``broken``, and append the sid (or ``None``). The block is
    appended to ``atomic_blocks`` once the requests succeeded."""
    raise NotImplementedError
    yield  # pragma: no cover


def exit_core(
    state: AtomicState, exc: BaseException | None, *, broken: bool
) -> ControlCore[ExitResult]:
    """``Atomic.__exit__`` for the innermost open block (ADR-0011 Decisions 6-9).

    ``exc`` is the block's exception (``None`` on a normal exit); ``broken`` is the executor's
    broken flag when the exit began (Django's ``closed_in_transaction``: no request at all).
    Errors the ported clauses re-raise propagate; a nested exit that ends with an exception they
    do not handle marks the transaction first."""
    raise NotImplementedError
    yield  # pragma: no cover
