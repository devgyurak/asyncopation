"""The rollback gate on a live database (ADR-0011 Decisions 7 and 8): after a caught failure of a
``savepoint=False`` block, reads and raw SQL are refused with Django's
``TransactionManagementError`` raised from the inner exception, before any event; a ``gather``
child gets ``ConcurrentQueryError``; the exit still sends ROLLBACK and then raises the D3 error.
A broken executor (a statement cancelled by ``asyncio.timeout`` inside the block) also ends in D3.

Every function only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

import pytest

from asyncopation import async_atomic
from asyncopation.connection.executor import pin
from harness.catalog.models import Book
from tests.support.aio import collect
from tests.support.executors.ops import in_gather_child, raised_by
from tests.support.hooks.events import STARTED, Recorder
from tests.support.hooks.scenarios import registered
from tests.support.transaction.live_sql import (
    ALIAS,
    PoolSnapshot,
    ScenarioError,
    baseline_snapshot,
    committed_names,
    current,
    insert,
    observed_controls,
    settled_snapshot,
    sleep_statement,
)
from tests.support.transaction.unit_script import raised_by as raised_unless_unimplemented

GATED_READS: list[Any] = [
    "acount",
    "alist",
    "async-for",
    "fetch_all",
    "execute",
    "stream",
    pytest.param(
        "aiterator",
        marks=pytest.mark.xfail(
            raises=NotImplementedError,
            strict=True,
            reason="aiterator() arrives with #15",
        ),
        id="aiterator",
    ),
]
"""Ways to reach the database inside a marked block: ``aobjects`` reads (count, list, ``async
for`` - which evaluates through ``alist`` - and ``aiterator``, a strict xfail until #15 implements
it: ``AsyncQuerySet.aiterator`` raises ``NotImplementedError``, which the scenario lets propagate)
and raw SQL on the pinned executor (statements and a stream). Each is its own case: ``async for``
and the stream are not stand-ins for ``aiterator``."""


async def _aiterator() -> Any:
    return await collect(Book.aobjects.all().aiterator())


async def _stream_one_chunk() -> Any:
    async with current().stream("SELECT 1", None, 10) as chunks:
        return await anext(chunks)


def _read(kind: str) -> Callable[[], Coroutine[Any, Any, Any]]:
    return {
        "acount": lambda: Book.aobjects.acount(),
        "alist": lambda: Book.aobjects.all().alist(),
        "async-for": lambda: collect(Book.aobjects.all()),
        "fetch_all": lambda: current().fetch_all("SELECT 1", None),
        "execute": lambda: current().execute("SELECT 1", None),
        "stream": _stream_one_chunk,
        "aiterator": _aiterator,
    }[kind]


@dataclass(frozen=True)
class Gated:
    inner: BaseException | None
    """The exception the ``savepoint=False`` block raised (and the outer block caught)."""
    refused: BaseException | None
    """What the read inside the marked block raised."""
    refused_events: int
    """Events emitted while the read was refused."""
    child: BaseException | None
    """What a ``gather`` child's read raised inside the marked block."""
    exit_error: BaseException | None
    """What left the outer block (the D3 error)."""
    controls: list[str]
    rows: list[str]
    needs_rollback: bool | None
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def read_after_caught_merged_failure(kind: str, table: str) -> Gated:
    """``async with async_atomic(): insert; try: async with async_atomic(savepoint=False): raise
    ...; except: pass; <read kind>; <the same read in a gather child>`` - then the outer exit."""
    from asyncopation import observe

    baseline = await baseline_snapshot()
    whole = Recorder()
    seen: dict[str, Any] = {
        "inner": None,
        "needs_rollback": None,
        "refused": None,
        "refused_events": -1,
        "child": None,
    }

    async def run() -> None:
        async with async_atomic():
            await insert("a", table)
            try:
                async with async_atomic(savepoint=False):
                    await insert("b", table)
                    raise ScenarioError("inner failure")
            except ScenarioError as exc:
                seen["inner"] = exc
            transaction = getattr(current(), "transaction", None)
            seen["needs_rollback"] = getattr(transaction, "needs_rollback", None)
            during = Recorder()
            with observe(during):
                seen["refused"] = await raised_unless_unimplemented(_read(kind)())
            seen["refused_events"] = len(during.events)
            seen["child"] = await raised_unless_unimplemented(in_gather_child(_read(kind)()))

    with observe(whole):
        # An unimplemented read (``NotImplementedError``) fails the test instead of being observed.
        exit_error = await raised_unless_unimplemented(run())
    return Gated(
        seen["inner"],
        seen["refused"],
        seen["refused_events"],
        seen["child"],
        exit_error,
        observed_controls(whole),
        await committed_names(table),
        seen["needs_rollback"],
        baseline,
        await settled_snapshot(baseline),
    )


@dataclass(frozen=True)
class AfterSavepointRollback:
    marked: bool | None
    """``needs_rollback`` inside the savepoint block, after its caught merged failure."""
    savepoint_error: BaseException | None
    """What the savepoint block raised on its exit (the D3 error, caught by the outer block)."""
    query_error: BaseException | None
    needs_rollback: bool | None
    rollback_exc: BaseException | None
    exit_error: BaseException | None
    rows: list[str]


async def read_after_caught_savepoint_failure(table: str) -> AfterSavepointRollback:
    """A transaction really marked and then cleared: inside the outer block, a block *with* a
    savepoint contains a ``savepoint=False`` block that fails (caught inside the savepoint block),
    so the savepoint block exits marked - it rolls back to its savepoint and raises the D3 error,
    which the outer block catches. The savepoint rollback clears the mark, so the next statement
    runs and the outer block commits."""
    seen: dict[str, Any] = {
        "marked": None,
        "savepoint_error": None,
        "error": None,
        "needs_rollback": None,
        "rollback_exc": None,
    }

    async def merged_failure() -> None:
        async with async_atomic(savepoint=False):
            await insert("c", table)
            raise ScenarioError("inner failure")

    async def savepoint_block() -> None:
        async with async_atomic():
            await insert("b", table)
            await raised_by(merged_failure())
            seen["marked"] = getattr(current().transaction, "needs_rollback", None)

    async def run() -> None:
        async with async_atomic():
            await insert("a", table)
            seen["savepoint_error"] = await raised_by(savepoint_block())
            transaction = getattr(current(), "transaction", None)
            seen["needs_rollback"] = getattr(transaction, "needs_rollback", None)
            seen["rollback_exc"] = getattr(transaction, "rollback_exc", None)
            seen["error"] = await raised_by(insert("d", table))

    exit_error = await raised_by(run())
    return AfterSavepointRollback(
        seen["marked"],
        seen["savepoint_error"],
        seen["error"],
        seen["needs_rollback"],
        seen["rollback_exc"],
        exit_error,
        await committed_names(table),
    )


@dataclass(frozen=True)
class MarkedExit:
    exit_error: BaseException | None
    inner: BaseException | None
    controls: list[str]
    rows: list[str]
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def merged_failure_then_normal_exit(table: str, *, nested: bool) -> MarkedExit:
    """D3 with ``needs_rollback``: the caught ``savepoint=False`` failure, then the marked block
    exits without an exception - the outermost block (``nested=False``) or a block with a savepoint
    around it, whose error the outermost block lets propagate (``nested=True``)."""
    from asyncopation import observe

    baseline = await baseline_snapshot()
    recorder = Recorder()
    seen: dict[str, Any] = {"inner": None}

    async def marked() -> None:
        await insert("a", table)
        try:
            async with async_atomic(savepoint=False):
                await insert("b", table)
                raise ScenarioError("inner failure")
        except ScenarioError as exc:
            seen["inner"] = exc

    async def run() -> None:
        async with async_atomic():
            if nested:
                async with async_atomic():
                    await marked()
            else:
                await marked()

    with observe(recorder):
        exit_error = await raised_by(run())
    return MarkedExit(
        exit_error,
        seen["inner"],
        observed_controls(recorder),
        await committed_names(table),
        baseline,
        await settled_snapshot(baseline),
    )


async def timeout_caught_inside_block(table: str) -> MarkedExit:
    """D3 with a broken executor: ``asyncio.timeout`` around a sleeping statement inside the block,
    the ``TimeoutError`` caught inside the block, the block exits normally."""
    from asyncopation import observe

    baseline = await baseline_snapshot()
    recorder = Recorder()
    seen: dict[str, Any] = {"inner": None}

    async def run() -> None:
        async with async_atomic():
            await insert("a", table)
            try:
                async with asyncio.timeout(0.3):
                    await sleep_statement()
            except TimeoutError as exc:
                seen["inner"] = exc

    with observe(recorder):
        exit_error = await raised_by(run())
    return MarkedExit(
        exit_error,
        seen["inner"],
        observed_controls(recorder),
        await committed_names(table),
        baseline,
        await settled_snapshot(baseline),
    )


# --------------------------------------------------------------------------- a kept state
@dataclass(frozen=True)
class SecondBlock:
    """A block entered inside a raw ``pin()`` after the first one's COMMIT never reached the
    server."""

    first_error: BaseException | None
    error: BaseException | None
    """What entering the second block raised."""
    controls: list[str]
    """The control statements the second block started."""
    committed: list[str]
    """What another session sees after the pin exit."""
    baseline: PoolSnapshot
    pool: PoolSnapshot


class _StopCommit(BaseException):
    """What the observer raises: not an ``Exception``, so it stops the COMMIT."""


def _stop_commit(event: Any) -> None:
    if event.name == STARTED and event.sql == "COMMIT":
        raise _StopCommit


async def _write(name: str, table: str) -> None:
    async with async_atomic():
        await insert(name, table)


async def second_block_after_a_stopped_commit(table: str) -> SecondBlock:
    baseline = await baseline_snapshot()
    recorder = Recorder()
    async with pin(ALIAS):
        with registered(_stop_commit):
            first_error = await raised_by(_write("first", table))
        with registered(recorder):
            error = await raised_by(_write("second", table))
    return SecondBlock(
        first_error,
        error,
        observed_controls(recorder),
        await committed_names(table),
        baseline,
        await settled_snapshot(baseline),
    )
