"""Deletions that run code of the project beside Django's, on the live database (ADR-0023 Validation). Each case
builds one call with the sync ORM; ``tests.support.writes.live`` runs it on both sides, and compares the error,
the result, the objects, the rows, the signals and the statements."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from asyncopation import adelete, aq, async_atomic, intercept
from harness.catalog.models import Account, Post, Reply, SoftNote, Touched, Vote
from tests.support.seeded import in_sync
from tests.support.transaction.live_sql import baseline_snapshot, pool_snapshot, settled_snapshot
from tests.support.writes.live import PK, Method, Pair, _raw_rows, compare_build

TABLES: tuple[Any, ...] = (Account, Post, Reply, Vote, Touched, SoftNote)


@dataclass
class Delete:
    """``obj.delete()`` and ``adelete(obj)``."""

    obj: Any
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def instances(self) -> list[Any]:
        return [self.obj]

    def django(self) -> Any:
        return self.obj.delete(**self.options)

    async def ours(self) -> Any:
        return await adelete(self.obj, **self.options)


def _account(name: str = "a") -> Any:
    """Account ``a`` has the same key on both sides: a generic foreign key keeps it as a plain number."""
    keys = {"pk": PK} if name == "a" else {}
    return Account.objects.get_or_create(name=name, defaults=keys)[0]


def _posts(*, sentinel: bool = True, default: bool = True) -> Any:
    """Account ``a`` wrote two posts and edited one of ``b``'s."""
    a, b = _account(), _account("b")
    if sentinel:
        _account("deleted")
    if default:
        _account("default")
    Post.objects.create(author=a, editor=b, title="one")
    Post.objects.create(author=a, editor=a, title="two")
    Post.objects.create(author=b, editor=a, title="three")
    return a


def _replies(*published: bool) -> Any:
    a = _account()
    for flag in published:
        Reply.objects.create(account=a, published=flag)
    return a


def _votes(*published: bool) -> Any:
    a = _account()
    for n, flag in enumerate(published, 1):
        Vote.objects.create(pk=n * PK, account=a, published=flag)
    return a


def _touched() -> Any:
    a = _account()
    Touched.objects.create(account=a)
    Touched.objects.create(account=_account("b"))
    return a


def _noted(*, removed: bool = False) -> Any:
    a = _account()
    for _ in range(2):
        SoftNote.objects.create(target=a, removed=removed)
    return a


def _query(name: str = "a") -> Any:
    return Account.objects.filter(name=name)


def _of_query(_: Any, *names: str) -> Method:
    return Method(Account.objects.filter(name__in=names or ("a",)), "delete")


CASES: dict[str, Callable[[], Any]] = {
    "set-function": lambda: Delete(_posts()),
    "set-function-that-creates": lambda: Delete(_posts(sentinel=False)),
    "set-function-of-a-queryset": lambda: _of_query(_posts()),
    "set-function-for-two-accounts": lambda: _of_query(_posts(), "a", "b"),
    "default-function-that-fails": lambda: Delete(_posts(default=False)),
    "function-without-rows": lambda: Delete(_account()),
    "handler": lambda: Delete(_replies(True, False, True)),
    "handler-with-drafts-only": lambda: _of_query(_replies(False, False)),
    "handler-with-nothing-to-delete": lambda: Delete(_replies(True)),
    "handler-that-cascades": lambda: Delete(_votes(False, False)),
    "handler-that-protects": lambda: Delete(_votes(True, False)),
    "update-of-the-queryset-class": lambda: Delete(_touched()),
    "cascade-to-soft-notes": lambda: Delete(_noted()),
    "soft-queryset": lambda: Method((_noted(), SoftNote.objects.all())[1], "delete"),
    "soft-object": lambda: Delete((_noted(), SoftNote.objects.first())[1]),
    "soft-object-that-is-marked": lambda: Delete(
        (_noted(removed=True), SoftNote.objects.first())[1], {"keep_parents": True}
    ),
    "relation-clear-soft": lambda: Method(_noted().notes, "clear"),
    "relation-remove-soft": lambda: Method((a := _noted()).notes, "remove", (a.notes.first(),)),
    "relation-remove-soft-one-by-one": lambda: Method(
        (a := _noted()).notes, "remove", (a.notes.first(),), {"bulk": False}
    ),
}
ERRORS = ["default-function-that-fails", "handler-that-protects"]


async def compare(name: str, *, receivers: bool = False, mode: str = "autocommit") -> Pair:
    return await compare_build(CASES[name], receivers=receivers, mode=mode, tables=TABLES)


# -- one side only -------------------------------------------------------------------------------------------
async def error_of(call: Callable[[], Awaitable[Any]]) -> BaseException | None:
    try:
        await call()
    except Exception as error:
        return error
    return None


async def failed_after_the_sentinel(*, block: bool) -> tuple[str, list[str]]:
    """A deletion that fails once the async version created its sentinel: the error and the accounts left."""
    account = await in_sync(lambda: _posts(sentinel=False, default=False))

    async def delete() -> None:
        if not block:
            await adelete(account)
            return
        async with async_atomic():
            await adelete(account)

    error = await error_of(delete)
    names = await aq(Account.objects.order_by("name").values_list("name", flat=True)).alist()
    return type(error).__name__, names


async def most_connections_at_once() -> int:
    """The most connections in use while a statement of a deletion runs, the queries of an async version included."""
    account = await in_sync(lambda: _posts(sentinel=False))
    await baseline_snapshot()
    in_use: list[int] = []

    async def counting(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        in_use.append(pool_snapshot().in_use)
        return await execute(sql, params, many, context)

    with intercept(counting):
        await adelete(account)
    return max(in_use)


class UpdateFailed(Exception):
    pass


async def stopped_in_a_declared_update(how: str) -> tuple[str, bool, bool, bool]:
    """A deletion whose ``aupdate()`` version of a related QuerySet class is stopped at its statement, by an error
    or a cancellation: the error, whether the version was reached, whether the rows are as before, and whether every connection came
    back."""
    account = await in_sync(_touched)
    before = await in_sync(lambda: _raw_rows(TABLES))
    pool_before = await baseline_snapshot()
    reached = asyncio.Event()

    async def stopping(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if sql.startswith("UPDATE") and "touched" in sql.lower():
            reached.set()
            if how == "error":
                raise UpdateFailed
            await asyncio.Event().wait()
        return await execute(sql, params, many, context)

    async def delete() -> None:
        with intercept(stopping):  # entered in the task: leaving it removes the registration
            await adelete(account)

    task = asyncio.create_task(delete())
    await asyncio.wait(
        [task, asyncio.create_task(reached.wait())], timeout=10, return_when=asyncio.FIRST_COMPLETED
    )
    if how == "cancellation":
        task.cancel()
    (outcome,) = await asyncio.gather(task, return_exceptions=True)
    after = await in_sync(lambda: _raw_rows(TABLES))
    settled = await settled_snapshot(pool_before)
    return type(outcome).__name__, reached.is_set(), after == before, settled == pool_before
