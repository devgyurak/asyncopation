"""The same transaction scenario through Django's sync ``transaction.atomic`` and through
``async_atomic`` on a scratch table (ADR-0011 Validation, integration differential).

A scenario is data: an outermost ``Atomic`` whose steps insert a row, register a commit hook,
raise ``ScenarioError`` or open a nested ``Atomic``. Both interpreters run it with the same
semantics; each side records the committed rows, the hooks that ran (in order), the
transaction-control statements (normalized savepoint ids), the number of queries it ran per alias
(#9: ``SyncCounter`` / ``AsyncCounter``, as every differential outcome) and the error that left
the outermost block. The sync side runs in a worker thread on Django's own connection (tests only).
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial
from typing import Any

from django.db import DatabaseError, connections, transaction
from django.db.transaction import TransactionManagementError
from django.test.utils import CaptureQueriesContext

from asyncopation.testing import rolled_back
from tests.support.capture.counts import AsyncCounter, Counts, SyncCounter
from tests.support.hooks.events import Recorder
from tests.support.seeded import in_sync
from tests.support.transaction.live_sql import (
    ALIAS,
    ScenarioError,
    clear_table,
    committed_names,
    django_controls,
    error_name,
    insert,
    insert_sql,
    observed_controls,
    visible_names,
)


# --------------------------------------------------------------------------- vocabulary
@dataclass(frozen=True)
class Insert:
    name: str


@dataclass(frozen=True)
class Hook:
    label: str


@dataclass(frozen=True)
class Fail:
    """Raise ``ScenarioError`` here."""


@dataclass(frozen=True)
class Atomic:
    steps: tuple[Any, ...] = ()
    savepoint: bool = True
    durable: bool = False
    caught: bool = False
    """The enclosing code catches a ``ScenarioError`` or a ``DatabaseError`` that leaves this
    block."""


SCENARIOS: dict[str, Atomic] = {
    "empty-block": Atomic(),
    "write-commit": Atomic((Insert("a"), Hook("h1"))),
    "outer-failure": Atomic((Insert("a"), Hook("h1"), Fail())),
    "nested-commit": Atomic(
        (Insert("a"), Hook("h1"), Atomic((Insert("b"), Hook("h2"))), Insert("c"), Hook("h3"))
    ),
    "three-levels-commit": Atomic(
        (Insert("a"), Atomic((Insert("b"), Atomic((Insert("c"), Hook("h1"))))), Hook("h2"))
    ),
    "nested-failure-caught": Atomic(
        (
            Insert("a"),
            Hook("h1"),
            Atomic((Insert("b"), Hook("h2"), Fail()), caught=True),
            Insert("c"),
            Hook("h3"),
        )
    ),
    "nested-failure-propagates": Atomic(
        (Insert("a"), Hook("h1"), Atomic((Insert("b"), Hook("h2"), Fail())))
    ),
    "savepoint-false-commit": Atomic(
        (Insert("a"), Atomic((Insert("b"), Hook("h1")), savepoint=False), Hook("h2"))
    ),
    "savepoint-false-failure-caught": Atomic(
        (Insert("a"), Hook("h1"), Atomic((Insert("b"), Fail()), savepoint=False, caught=True))
    ),
    "hooks-in-rolled-back-savepoint": Atomic(
        (
            Hook("h1"),
            Atomic((Hook("h2"), Atomic((Hook("h3"),)), Fail()), caught=True),
            Atomic((Hook("h4"),)),
            Hook("h5"),
        )
    ),
    "hooks-inner-savepoint-rolled-back-outer-released": Atomic(
        (
            Atomic(
                (
                    Insert("a"),
                    Hook("h1"),
                    Atomic((Insert("b"), Hook("h2"), Fail()), caught=True),
                    Hook("h3"),
                )
            ),
        )
    ),
    "nested-duplicate-key-caught": Atomic(
        (
            Insert("a"),
            Hook("h1"),
            Atomic((Hook("h2"), Insert("a")), caught=True),
            Insert("b"),
            Hook("h3"),
        )
    ),
    "durable-outermost": Atomic((Insert("a"), Hook("h1")), durable=True),
    "durable-nested": Atomic((Insert("a"), Atomic((Insert("b"),), durable=True))),
}
"""Scenario name -> outermost block (cases modeled on Django's tests/transactions and
tests/transaction_hooks)."""

D3_SCENARIOS = ["savepoint-false-failure-caught"]
"""Scenarios where Django rolls back silently and ``async_atomic`` raises (ADR-0011 D3)."""

SAME_ERROR_SCENARIOS = sorted(set(SCENARIOS) - set(D3_SCENARIOS))


@dataclass(frozen=True)
class Run:
    rows: list[str]
    hooks: list[str]
    controls: list[str]
    queries: Counts
    error: str | None


@dataclass(frozen=True)
class AtomicDifferential:
    sync: Run
    async_: Run


# --------------------------------------------------------------------------- sync side
def _sync_steps(steps: tuple[Any, ...], table: str, ran: list[str]) -> None:
    for step in steps:
        match step:
            case Insert(name):
                with connections[ALIAS].cursor() as cursor:
                    cursor.execute(insert_sql(table), [name])
            case Hook(label):
                transaction.on_commit(partial(ran.append, label), using=ALIAS)
            case Fail():
                raise ScenarioError("scenario failure")
            case Atomic():
                _sync_block(step, table, ran)


def _sync_block(block: Atomic, table: str, ran: list[str]) -> None:
    try:
        with transaction.atomic(using=ALIAS, savepoint=block.savepoint, durable=block.durable):
            _sync_steps(block.steps, table, ran)
    except (ScenarioError, DatabaseError):
        if not block.caught:
            raise


def _sync_run(block: Atomic, table: str) -> tuple[list[str], list[str], Counts, str | None]:
    ran: list[str] = []
    error: BaseException | None = None
    # The counter empties the query log first; the inner capture reads the statements after it.
    with SyncCounter() as counter, CaptureQueriesContext(connections[ALIAS]) as captured:
        try:
            _sync_block(block, table, ran)
        except Exception as exc:
            error = exc
    return ran, django_controls(captured.captured_queries), counter.counts, error_name(error)


# --------------------------------------------------------------------------- async side
async def _async_steps(steps: tuple[Any, ...], table: str, ran: list[str]) -> None:
    from asyncopation import on_commit

    for step in steps:
        match step:
            case Insert(name):
                await insert(name, table)
            case Hook(label):
                await on_commit(partial(ran.append, label), using=ALIAS)
            case Fail():
                raise ScenarioError("scenario failure")
            case Atomic():
                await _async_block(step, table, ran)


async def _async_block(block: Atomic, table: str, ran: list[str]) -> None:
    from asyncopation import async_atomic

    try:
        async with async_atomic(using=ALIAS, savepoint=block.savepoint, durable=block.durable):
            await _async_steps(block.steps, table, ran)
    except (ScenarioError, DatabaseError):
        if not block.caught:
            raise


async def _async_run(block: Atomic, table: str) -> tuple[list[str], list[str], Counts, str | None]:
    from asyncopation import observe

    ran: list[str] = []
    error: BaseException | None = None
    recorder = Recorder()
    with observe(recorder), AsyncCounter() as counter:
        try:
            await _async_block(block, table, ran)
        # Only what a scenario can raise: anything else (a configuration error such as
        # `ImproperlyConfigured`) must fail the test, not become an outcome equal on both sides.
        except (ScenarioError, RuntimeError, TransactionManagementError) as exc:
            error = exc
    return ran, observed_controls(recorder), counter.counts, error_name(error)


# --------------------------------------------------------------------------- both
async def atomic_differential(
    name: str, table: str, *, in_a_test: bool = False
) -> AtomicDifferential:
    """Run scenario ``name`` through sync ``atomic`` then through ``async_atomic`` (the table is
    emptied before each side). With ``in_a_test`` the second runs inside ``rolled_back()`` (ADR-0025), where its rows
    are read before the rollback."""
    block = SCENARIOS[name]
    await clear_table(table)
    sync_hooks, sync_controls, sync_queries, sync_error = await in_sync(
        partial(_sync_run, block, table)
    )
    sync = Run(await committed_names(table), sync_hooks, sync_controls, sync_queries, sync_error)
    await clear_table(table)
    async with rolled_back() if in_a_test else nullcontext():
        async_hooks, async_controls, async_queries, async_error = await _async_run(block, table)
        rows = await (visible_names if in_a_test else committed_names)(table)
    async_ = Run(rows, async_hooks, async_controls, async_queries, async_error)
    return AtomicDifferential(sync, async_)
