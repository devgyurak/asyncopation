"""Deletions that run code of the project beside Django's, on the live database (ADR-0023 Validation). Each case
builds one call with the sync ORM; ``tests.support.writes.live`` runs it on both sides, and compares the error,
the result, the objects, the rows, the signals and the statements."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from asyncopation import adelete, aq, async_atomic
from harness.catalog.models import Account, Post, Reply, SoftNote, Touched, Vote
from tests.support.seeded import in_sync
from tests.support.writes.live import PK, Method, Pair, compare_build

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
