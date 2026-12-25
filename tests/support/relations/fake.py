"""Relation writes on the gated recording driver of ``compile_env`` (no database). Every function observes
and returns; the tests assert."""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass
from typing import Any

from django.db.models import signals
from django.test import override_settings

from asyncopation import aq
from harness.catalog.models import Admiration, Author, Book, Club, Person
from tests.support.afetch_unit import saved
from tests.support.engine import routers
from tests.support.engine.evaluate import CompileEnv
from tests.support.related_managers import cache_content_type, isolated_content_type_cache
from tests.support.relations.models import Holder, OwnMethod, Tagged
from tests.support.writes.fake import count, rows


def holder() -> Any:
    return saved(Holder(pk=1, name="h"))


REFUSED: dict[str, tuple[Callable[[], Any], str]] = {
    "add-inserts": (lambda: aq(holder().inserted).aadd(1), r"InsertingQuerySet.*bulk_create\(\)"),
    "set-inserts": (lambda: aq(holder().inserted).aset([1]), r"InsertingQuerySet.*bulk_create\(\)"),
    "create-inserts": (
        lambda: aq(holder().inserted).acreate(name="g"),
        r"InsertingQuerySet.*bulk_create\(\)",
    ),
    "get-or-create-inserts": (
        lambda: aq(holder().inserted).aget_or_create(name="g"),
        r"InsertingQuerySet.*bulk_create\(\)",
    ),
    "update-or-create-inserts": (
        lambda: aq(holder().inserted).aupdate_or_create(name="g"),
        r"InsertingQuerySet.*bulk_create\(\)",
    ),
    "remove-deletes": (lambda: aq(holder().deleted).aremove(1), r"DeletingQuerySet.*delete\(\)"),
    "clear-deletes": (lambda: aq(holder().deleted).aclear(), r"DeletingQuerySet.*delete\(\)"),
    "set-deletes": (lambda: aq(holder().deleted).aset([1]), r"DeletingQuerySet.*delete\(\)"),
    "add-updates": (lambda: aq(holder().updated).aadd(), r"UpdatingQuerySet.*update\(\)"),
    "remove-updates": (lambda: aq(holder().updated).aremove(), r"UpdatingQuerySet.*update\(\)"),
    "clear-updates": (lambda: aq(holder().updated).aclear(), r"UpdatingQuerySet.*update\(\)"),
    "add-saves": (lambda: aq(holder().own_save).aadd(bulk=False), r"overrides save\(\)"),
    "remove-saves": (lambda: aq(holder().own_save).aremove(bulk=False), r"overrides save\(\)"),
    "clear-saves": (lambda: aq(holder().own_save).aclear(bulk=False), r"overrides save\(\)"),
    "set-saves": (lambda: aq(holder().own_save).aset([], bulk=False), r"overrides save\(\)"),
    "another-manager": (lambda: aq(Tagged.tags).aadd(1), r"OtherRelatedManager"),
}
MISSING: dict[str, Callable[[], Any]] = {
    "manager": lambda: aq(Book.objects).aadd(1),
    "queryset": lambda: aq(Book.objects.all()).aset([1]),
    "chained-relation": lambda: aq(book().tags).filter(name="x").aclear(),
    "remove-from-a-required-key": lambda: aq(author().books).aremove(book()),
    "clear-a-required-key": lambda: aq(author().books).aclear(),
}
OWN_METHOD: dict[str, Callable[[], Awaitable[Any]]] = {
    "manager": lambda: aq(OwnMethod.objects).aadd(1, 2),
    "queryset": lambda: aq(OwnMethod.objects.all()).aadd(1, 2),
}


def book(pk: int = 1) -> Any:
    return saved(Book(pk=pk, title="t"))


def author(pk: int = 1) -> Any:
    return saved(Author(pk=pk, name="a"))


def person(pk: int = 1, name: str = "p", alias: str = "default") -> Any:
    return saved(Person(pk=pk, name=name), alias=alias)


def clubs_without_a_code() -> list[Any]:
    """The through table refers to them by ``code``."""
    found = [saved(Club(pk=pk, name="c", closed=False)) for pk in (1, 2)]
    for club in found:
        del club.__dict__["code"]
    return found


def said(env: CompileEnv, alias: str = "default") -> list[str]:
    """The driver's calls: a statement by its verb and its table."""
    return [
        _shape(statement.sql) if statement.sql else statement.kind
        for statement in env.drivers[alias].statements
    ]


def _shape(sql: str) -> str:
    words = sql.replace("(", " ").split()
    table = words[
        words.index({"SELECT": "FROM", "DELETE": "FROM", "INSERT": "INTO"}.get(words[0], "UPDATE"))
        + 1
    ]
    return f"{words[0]} {table.strip(chr(34)).removeprefix('catalog_')}"


async def unstarted(env: CompileEnv) -> list[str]:
    """The statements of a call that was made and never awaited."""
    aq(book().tags).aadd(1).close()
    return said(env)


@dataclass(frozen=True)
class Reads:
    before: list[Any]
    after: list[Any]
    cache_kept: bool


async def read_around_a_write(env: CompileEnv) -> Reads:
    """What a wrapper of a prefetched relation reads before and after its own ``aadd()``."""
    owner = book()
    prefetched = owner.tags.all()
    prefetched._result_cache, prefetched._prefetch_done = [], True
    owner._prefetched_objects_cache = {"tags": prefetched}
    tags = aq(owner.tags)
    before = await tags.alist()
    env.default.queue(count(1), [(5, "new")])
    await tags.aadd(5)
    after = await tags.alist()
    return Reads(before, [tag.pk for tag in after], "tags" in owner._prefetched_objects_cache)


@contextlib.contextmanager
def _failing_receiver(action: str) -> Generator[None]:
    async def fail(**named: Any) -> None:
        if named["action"] == action:
            raise LookupError(action)

    signals.m2m_changed.connect(fail, sender=Admiration)
    try:
        yield
    finally:
        signals.m2m_changed.disconnect(fail, sender=Admiration)


async def add_with_a_failing_receiver(env: CompileEnv, action: str) -> tuple[str | None, list[str]]:
    env.default.queue([], rows((1,)))
    error = None
    with _failing_receiver(action):
        try:
            await aq(person().admires).aadd(2)
        except LookupError as exc:
            error = str(exc)
    return error, said(env)


async def add_clubs_without_a_code(env: CompileEnv) -> list[str]:
    env.default.queue([(1, "one"), (2, "two")], [], rows((1,), (2,)))
    await aq(person().clubs).aadd(*clubs_without_a_code(), through_defaults={"role": "r"})
    return said(env)


async def set_from_a_wrapper(env: CompileEnv) -> tuple[list[str], bool]:
    """``aset(aq(qs))``, and whether the QuerySet given was left unevaluated."""
    given = Person.objects.filter(name="x")
    env.default.queue([(2, "x")], [], [], rows((1,)))
    await aq(person().admires).aset(aq(given))
    return said(env), given._result_cache is None


async def add_routed_by_the_instance(env: CompileEnv, name: str) -> tuple[list[str], list[str]]:
    """The statements on ``default`` and on ``other``."""
    owner = person(name=name, alias=name if name == "other" else "default")
    for alias in ("default", "other"):
        env.drivers[alias].queue([], rows((1,)))
    with override_settings(DATABASE_ROUTERS=[routers.WRITE_BY_INSTANCE_PATH]):
        await aq(owner.admires).aadd(2)
    return said(env), said(env, "other")


async def remove_comments_one_by_one(env: CompileEnv) -> list[str]:
    """``aclear(bulk=False)`` of a generic relation deletes each object."""
    with isolated_content_type_cache():
        cache_content_type(Book)
        comments = book().comments
        env.default.queue([])
        await aq(comments).aclear(bulk=False)
    return said(env)
