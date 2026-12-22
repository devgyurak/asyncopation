"""Sans-I/O cores of ``async_atomic`` (ADR-0011 Decisions 2, 4-9; ADR-0007 Decision 1 amendment).

``enter_core`` / ``exit_core`` are Django's ``Atomic.__enter__`` / ``Atomic.__exit__`` with every
connection call turned into a private control request; ``AtomicState`` holds what Django keeps on
the connection (``atomic_blocks``, ``savepoint_ids``, ``needs_rollback``, ``run_on_commit``,
``savepoint_state``), one per transaction, attached to the pinned executor (``transaction`` slot).
The cores contain no ``await`` and no I/O; ``asyncopation.transaction.atomic`` drives them.
"""

# Ported from django/db/transaction.py::Atomic.__enter__, Atomic.__exit__ @ 6.1.3
# Ported from django/db/backends/base/base.py::BaseDatabaseWrapper.on_commit, savepoint, savepoint_commit, savepoint_rollback, rollback, close @ 6.1.3
# Changes: every connection call is a request (`_Begin`, `_Commit`, `_Rollback`, `_SavepointCreate`,
# `_SavepointRelease`, `_SavepointRollback`); the state lives on `AtomicState`, not the connection;
# dropped: `_from_testcase`, the non-autocommit entry branch (`commit_on_exit = False`), Django's
# `connection.close()` after a failed ROLLBACK (the driver resets the connection on return); a broken
# executor takes the `closed_in_transaction` branch; savepoint ids come from a per-transaction
# counter (`s_x{n}`); `rollback_exc` is set with every `needs_rollback = True`; a nested exit that
# fails with an exception the ported clauses do not handle marks the transaction (ADR-0011).

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from django.db import DatabaseError, Error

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

MISORDERED_EXIT_MESSAGE = (
    "async_atomic: this block is being left while a block it encloses is still open (an async "
    "generator that holds an async_atomic block was left suspended, e.g. by `async for ... break`); "
    "its transaction is rolled back or marked for rollback. Close such a generator before leaving "
    "the enclosing block: `async with contextlib.aclosing(gen()) as rows:`"
)
"""The error of an exit out of nesting order (ADR-0011 Decision 6, amended 2026-11-30)."""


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

    It satisfies ``connection.executor.TransactionState`` (``needs_rollback``, ``rollback_exc``,
    ``forget_rollback_exc()``): the pinned executor reads it to refuse statements while the
    transaction is marked, and its pin exit drops the error of a state left in its slot.
    """

    atomic_blocks: list[Block] = field(default_factory=list)
    savepoint_ids: list[str | None] = field(default_factory=list)
    needs_rollback: bool = False
    rollback_exc: BaseException | None = None
    run_on_commit: list[Hook] = field(default_factory=list)
    savepoint_state: int = 0
    committed: bool = False
    ended: bool = False
    """The transaction was committed or rolled back (an outermost exit that did not end it, e.g.
    a request refused in another task, keeps the state attached and marked)."""

    def new_savepoint_id(self) -> str:
        """``s_x{n}`` from the per-transaction counter (Django's ``s{thread}_x{n}`` minus the
        thread id)."""
        self.savepoint_state += 1
        return f"s_x{self.savepoint_state}"

    def mark_for_rollback(self, exc: BaseException | None) -> None:
        """``needs_rollback = True`` and ``rollback_exc = exc`` (ADR-0011 Decision 8)."""
        self.needs_rollback = True
        self.rollback_exc = exc

    def forget_rollback_exc(self) -> None:
        """Drop ``rollback_exc`` and keep the mark: the pin exit calls it on a state left in the
        executor's slot (``connection.executor.TransactionState``)."""
        self.rollback_exc = None

    def clear_rollback(self) -> None:
        """The transaction is healthy again: ``needs_rollback = False``, ``rollback_exc = None``."""
        self.needs_rollback = False
        self.rollback_exc = None

    def add_hook(self, func: Callable[[], Any], robust: bool) -> None:
        """``BaseDatabaseWrapper.on_commit`` inside a block: ``(set(savepoint_ids), func, robust)``."""
        self.run_on_commit.append((set(self.savepoint_ids), func, robust))

    def drop_hooks_of(self, sid: str) -> None:
        """``BaseDatabaseWrapper.savepoint_rollback``: drop every hook registered under ``sid``."""
        self.run_on_commit = [
            (sids, func, robust) for (sids, func, robust) in self.run_on_commit if sid not in sids
        ]

    def take_hooks(self) -> list[Hook]:
        """Swap the hook list out (``run_and_clear_commit_hooks``) and return it."""
        hooks, self.run_on_commit = self.run_on_commit, []
        return hooks

    def rolled_back(self) -> None:
        """``BaseDatabaseWrapper.rollback`` (and ``close``): the transaction ended, so the hooks
        and the rollback mark go with it."""
        self.run_on_commit = []
        self.clear_rollback()
        self.ended = True


@dataclass(frozen=True, slots=True)
class ExitResult:
    """What ``exit_core`` decided; the caller raises after the pin has exited (Decision 7)."""

    outermost: bool
    marked_exit: bool
    """The block exited without an exception while marked for rollback or broken (D3)."""
    cause: BaseException | None = None
    """``rollback_exc`` at the time of a marked exit (the D3 error is raised ``from`` it)."""
    misordered: RuntimeError | None = None
    """The block was not the innermost open one: the error to raise (or to note) once the pin has
    exited (Decision 6, amended)."""


# -- cores -------------------------------------------------------------------------------
def check_durable(state: AtomicState | None, durable: bool) -> None:
    """The durable check of ``Atomic.__enter__``: ``RuntimeError(DURABLE_MESSAGE)`` when a
    durable block is entered inside another block of the same transaction."""
    if durable and state is not None and state.atomic_blocks:
        raise RuntimeError(DURABLE_MESSAGE)


def enter_core(state: AtomicState, block: Block, *, broken: bool) -> ControlCore[None]:
    """``Atomic.__enter__``. ``state.atomic_blocks`` empty means outermost: reset the state and
    yield ``_Begin``; otherwise yield ``_SavepointCreate`` when ``block.savepoint`` and the
    transaction is neither marked nor ``broken``, and append the sid (or ``None``). The block is
    appended to ``atomic_blocks`` once the requests succeeded."""
    if not state.atomic_blocks:
        # Reset state when entering an outermost atomic block (a new transaction).
        state.clear_rollback()
        state.savepoint_ids = []
        state.run_on_commit = []
        state.committed = False
        state.ended = False
    if state.atomic_blocks:
        # We're already in a transaction; create a savepoint, unless we were told not to or
        # we're already in a transaction that's marked for rollback (or broken: Django's
        # `close()` marks it, ADR-0011 Decision 5).
        if block.savepoint and not state.needs_rollback and not broken:
            sid = state.new_savepoint_id()
            yield _SavepointCreate(sid)
            state.savepoint_ids.append(sid)
        else:
            state.savepoint_ids.append(None)
    else:
        yield _Begin()
    state.atomic_blocks.append(block)


def exit_core(
    state: AtomicState, block: Block, exc: BaseException | None, *, broken: bool
) -> ControlCore[ExitResult]:
    """``Atomic.__exit__`` for ``block`` (ADR-0011 Decisions 6-9).

    ``exc`` is the block's exception (``None`` on a normal exit); ``broken`` is the executor's
    broken flag when the exit began (Django's ``closed_in_transaction``: no request at all).
    Errors the ported clauses re-raise propagate; a nested exit that ends with an exception they
    do not handle marks the transaction first. A block that is not the innermost open one takes
    ``_exit_out_of_order`` instead."""
    if not state.atomic_blocks or state.atomic_blocks[-1] is not block:
        return (yield from _exit_out_of_order(state, block, broken=broken))
    state.atomic_blocks.pop()
    outermost = not state.savepoint_ids
    sid = None if outermost else state.savepoint_ids.pop()
    marked_exit = exc is None and (broken or state.needs_rollback)
    cause = None if broken else state.rollback_exc
    handled = False  # the exception propagating is one a ported clause re-raises on purpose
    try:
        if broken:
            # Django's `closed_in_transaction`: the database (here: the driver, which closed the
            # connection) performs the rollback by itself; nothing is sent at any level.
            pass
        elif exc is None and not state.needs_rollback:
            if not outermost:
                # Release savepoint if there is one
                if sid is not None:
                    try:
                        yield _SavepointRelease(sid)
                    except DatabaseError:
                        try:
                            yield _SavepointRollback(sid)
                            state.drop_hooks_of(sid)
                            # The savepoint won't be reused. Release it to minimize overhead
                            # for the database server.
                            yield _SavepointRelease(sid)
                        except Error as error:
                            # If rolling back to a savepoint fails, mark for rollback at a
                            # higher level and avoid shadowing the original exception.
                            state.mark_for_rollback(error)
                        handled = True
                        raise
            else:
                # Commit transaction
                try:
                    yield _Commit()
                except DatabaseError:
                    # Django drops the connection when this ROLLBACK fails; the driver resets (or
                    # discards) it when the pin returns it (ADR-0011 Decision 9, ADR-0003 D7).
                    with suppress(Error):
                        yield _Rollback()
                    state.rolled_back()
                    handled = True
                    raise
                state.committed = True
                state.ended = True
        else:
            # This flag will be set to True again if there isn't a savepoint allowing to perform
            # the rollback at this level.
            state.needs_rollback = False
            if not outermost:
                # Roll back to savepoint if there is one, mark for rollback otherwise.
                if sid is None:
                    state.mark_for_rollback(exc if exc is not None else state.rollback_exc)
                else:
                    try:
                        yield _SavepointRollback(sid)
                        state.drop_hooks_of(sid)
                        state.clear_rollback()
                        # The savepoint won't be reused. Release it to minimize overhead for
                        # the database server.
                        yield _SavepointRelease(sid)
                    except Error as error:
                        # If rolling back to a savepoint fails, mark for rollback at a higher
                        # level and avoid shadowing the original exception.
                        state.mark_for_rollback(error)
            else:
                # Roll back transaction
                # An error during rollback means that something went wrong with the connection;
                # Django drops it, the driver resets or discards it on return (Decision 9).
                with suppress(Error):
                    yield _Rollback()
                state.rolled_back()
    except BaseException as failure:
        # A nested exit that fails in a way the clauses above do not handle leaves its savepoint
        # neither rolled back nor released: no enclosing block may COMMIT it (Decision 9).
        if not outermost and not handled:
            state.mark_for_rollback(failure)
        raise
    return ExitResult(outermost, marked_exit, cause if marked_exit else None)


def _exit_out_of_order(
    state: AtomicState, block: Block, *, broken: bool
) -> ControlCore[ExitResult]:
    """Blocks exit in the reverse order of entry (ADR-0011 Decision 6, amended 2026-11-30): a block
    left while a block it encloses is still open (an async generator suspended inside its own
    block) sends no other request. The outermost one rolls the transaction back and clears the
    state; a nested one leaves the lists, takes the savepoints of the blocks above it away (a
    later ROLLBACK TO one of them must not clear the mark: the writes of this block lie below
    them) and marks the transaction. A block whose transaction already ended sends nothing."""
    error = RuntimeError(MISORDERED_EXIT_MESSAGE)
    position = next((i for i, open_ in enumerate(state.atomic_blocks) if open_ is block), None)
    if position is None:
        # Its transaction already ended: an enclosing block was left first.
        return ExitResult(outermost=False, marked_exit=False, misordered=error)
    if position == 0:
        if not broken:
            with suppress(Error):
                yield _Rollback()
        state.rolled_back()
        state.atomic_blocks.clear()
        state.savepoint_ids.clear()
        return ExitResult(outermost=True, marked_exit=False, misordered=error)
    del state.atomic_blocks[position]
    del state.savepoint_ids[position - 1]
    above = len(state.savepoint_ids) - (position - 1)
    state.savepoint_ids[position - 1 :] = [None] * above
    state.mark_for_rollback(error)
    return ExitResult(outermost=False, marked_exit=False, misordered=error)
