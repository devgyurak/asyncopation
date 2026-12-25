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
from tests.support.relations.models import (
    Holder,
    Note,
    OwnMethod,
    Plain,
    ProxyWithOwnSave,
    Tagged,
    Twin,
    UpdatingQuerySet,
)
from tests.support.writes.fake import cancelled, count, rows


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
    "add-saves-a-proxy": (
        lambda: aq(holder().plain).aadd(proxy(), bulk=False),
        r"ProxyWithOwnSave.*overrides save\(\)",
    ),
    "clear-own-delete": (lambda: _own_delete("aclear"), r"OwnDelete.*overrides delete\(\)"),
    "remove-own-delete": (lambda: _own_delete("aremove"), r"OwnDelete.*overrides delete\(\)"),
    # clear() drops the prefetched result and deletes through the default manager
    "clear-deletes-behind-a-prefetch": (
        lambda: _with_notes(Note.all_objects.none(), "aclear"),
        r"DeletingQuerySet.*delete\(\)",
    ),
    "set-clear-deletes-behind-a-prefetch": (
        lambda: _with_notes(Note.all_objects.none(), "aset", [], clear=True),
        r"DeletingQuerySet.*delete\(\)",
    ),
    # remove() filters the prefetched QuerySet
    "remove-updates-what-was-prefetched": (
        lambda: aq(_with_plain(UpdatingQuerySet(Plain))).aremove(),
        r"UpdatingQuerySet.*update\(\)",
    ),
    "set-updates-what-was-prefetched": (
        lambda: aq(_with_plain(UpdatingQuerySet(Plain))).aset([]),
        r"UpdatingQuerySet.*update\(\)",
    ),
    "another-manager": (lambda: aq(Tagged.tags).aadd(1), r"OtherRelatedManager"),
}
MISSING: dict[str, Callable[[], Any]] = {
    "manager": lambda: aq(Book.objects).aadd(1),
    "queryset": lambda: aq(Book.objects.all()).aset([1]),
    "chained-relation": lambda: aq(book().tags).filter(name="x").aclear(),
    "remove-from-a-required-key": lambda: aq(author().books).aremove(book()),
    "clear-a-required-key": lambda: aq(author().books).aclear(),
    "clear-a-required-key-synchronously": lambda: aq(author().books).clear(),
}
ACCEPTED: dict[str, Callable[[], Any]] = {
    "clear-with-a-prefetch-of-another-class": lambda: aq(
        _with_plain(UpdatingQuerySet(Plain))
    ).aclear(),
    "remove-with-a-prefetch-of-another-class": lambda: _with_notes(
        Note.all_objects.none(), "aremove"
    ),
    "set-with-a-prefetch-of-another-class": lambda: _with_notes(
        Note.all_objects.none(), "aset", []
    ),
}
"""Django runs the statement of a class that overrides nothing."""
OWN_METHOD: dict[str, Callable[[], Awaitable[Any]]] = {
    "manager": lambda: aq(OwnMethod.objects).aadd(1, 2),
    "queryset": lambda: aq(OwnMethod.objects.all()).aadd(1, 2),
    "remove": lambda: aq(OwnMethod.objects).aremove(1, second=2),
    "clear": lambda: aq(OwnMethod.objects).aclear(1, 2),
    "set": lambda: aq(OwnMethod.objects).aset(1, 2),
    "set-by-name": lambda: aq(OwnMethod.objects.all()).aset(key=1, value=2),
    # Django's manager has none for a key that is not nullable
    "remove-of-a-required-key": lambda: aq(holder().kept).aremove(1, 2),
    "clear-of-a-required-key": lambda: aq(holder().kept).aclear(1, 2),
}


SYNCHRONOUS: dict[str, Callable[[], Any]] = {
    "add": lambda: aq(book().tags).add(1),
    "remove": lambda: aq(book().tags).remove(1),
    "clear": lambda: aq(book().tags).clear(),
    "add-with-a-method-of-the-same-name": lambda: aq(holder().kept).add(1),
    "clear-with-a-method-of-the-same-name": lambda: aq(holder().loose).clear(),
    "set": lambda: aq(author().books).set([]),
}


def _with_plain(prefetched: Any) -> Any:
    """The manager of ``holder.plain`` whose prefetched result is ``prefetched``."""
    return _prefetched(holder(), "plain", prefetched).plain


def _with_notes(prefetched: Any, method: str, *args: Any, **options: Any) -> Any:
    with isolated_content_type_cache():
        cache_content_type(Holder)
        return getattr(aq(_prefetched(holder(), "notes", prefetched).notes), method)(
            *args, **options
        )


def _prefetched(obj: Any, name: str, queryset: Any) -> Any:
    queryset._result_cache = []
    obj._prefetched_objects_cache = {name: queryset}
    return obj


async def clear_the_relation_of_a_class_with_its_own_aclear(env: CompileEnv) -> list[str]:
    """The key is nullable, so Django's ``aclear()`` stands in front of the class's own."""
    env.default.queue(count(1))
    await aq(holder().loose).aclear()
    return said(env)


async def error_of_a_write_whose_owner_lost_its_key(env: CompileEnv) -> BaseException | None:
    owner = holder()
    manager = aq(owner.plain)
    owner.pk = None
    try:
        await manager.aadd()
    except ValueError as error:
        return error
    return None


def proxy() -> Any:
    return saved(ProxyWithOwnSave(pk=1, name="p"))


def _own_delete(method: str) -> Any:
    with isolated_content_type_cache():
        cache_content_type(Holder)
        return getattr(aq(holder().own_delete), method)(bulk=False)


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
    if words[0] not in ("SELECT", "DELETE", "INSERT", "UPDATE"):
        return words[0]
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
    """``aset(objs=aq(qs))``, and whether the QuerySet given was left unevaluated."""
    given = Person.objects.filter(name="x")
    env.default.queue([(2, "x")], [], [], rows((1,)))
    await aq(person().admires).aset(objs=aq(given))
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


async def read_around_a_creation(env: CompileEnv, relation: str) -> Reads:
    """The same around ``acreate()`` through a relation that is a field of the object."""
    owner: Any = author() if relation == "books" else book()
    with isolated_content_type_cache():
        cache_content_type(type(owner))
        manager = getattr(owner, relation)
        prefetched = manager.all()
        prefetched._result_cache, prefetched._prefetch_done = [], True
        owner._prefetched_objects_cache = {relation: prefetched}
        related = aq(getattr(owner, relation))
        before = await related.alist()
        env.default.queue(rows((5,)), [])
        await related.acreate(**CREATED[relation])
        after = await related.alist()
    return Reads(before, [obj.pk for obj in after], relation in owner._prefetched_objects_cache)


DROPS: dict[str, tuple[str, Callable[[Any], Awaitable[Any]], list[Any]]] = {
    "add": ("plain", lambda related: related.aadd(saved(Plain(pk=5, name="n"))), [count(1)]),
    "remove": (
        "plain",
        lambda related: related.aremove(saved(Plain(pk=5, name="n", holder_id=1))),
        [count(1)],
    ),
    "clear": ("plain", lambda related: related.aclear(), [count(1)]),
    "clear-generic": ("notes", lambda related: related.aclear(bulk=False), [[]]),
}
"""A write per way to drop the prefetched objects: the relation, the write, the driver's answers to it."""


async def prefetched_after(env: CompileEnv, name: str) -> tuple[bool, int]:
    """Whether the owner still has its prefetched objects after the write, and the statements the wrapper's
    next read sends."""
    relation, write, answers = DROPS[name]
    with isolated_content_type_cache():
        cache_content_type(Holder)
        queryset = Note.all_objects.none() if relation == "notes" else Plain.objects.none()
        owner = _prefetched(holder(), relation, queryset)
        related = aq(getattr(owner, relation))
        env.default.queue(*answers, [])
        await write(related)
        sent = env.default.statement_calls
        await related.alist()
    return relation in owner._prefetched_objects_cache, env.default.statement_calls - sent


async def read_after_a_failed_write(env: CompileEnv) -> list[Any]:
    """What a wrapper of a prefetched relation reads after an ``aadd()`` that failed."""
    owner = _prefetched(person(), "admires", Person.objects.none())
    related = aq(owner.admires)
    env.default.queue([], [(7, "new")])
    with _failing_receiver("pre_add"), contextlib.suppress(LookupError):
        await related.aadd(2)
    return [found.pk for found in await related.alist()]


CREATED: dict[str, dict[str, Any]] = {
    "books": {"title": "t", "price": 1, "pages": 1},
    "comments": {"body": "b"},
}


async def set_with_a_proxy(env: CompileEnv) -> tuple[str | None, list[str]]:
    """``aset(..., bulk=False)`` checks the objects once it has read them, before its transaction."""
    error = None
    try:
        await aq(holder().plain).aset(iter([proxy()]), bulk=False)
    except NotImplementedError as exc:
        error = str(exc)
    return error, said(env)


async def add_through_the_twin(env: CompileEnv) -> tuple[str, list[str]]:
    """``aadd(bulk=False)`` of a model whose ``save()`` has an async twin: the name it saved."""
    twin: Any = saved(Twin(pk=1, name="twin"))
    env.default.queue(count(1))
    await aq(holder().twins).aadd(twin, bulk=False)
    return twin.name, [statement.kind for statement in env.default.statements]


async def add_objects_routed_by_themselves(env: CompileEnv) -> tuple[list[str], list[str]]:
    """``aadd(bulk=False)``: the owner is routed to ``other``, the object to ``default``."""
    owner: Any = saved(Holder(pk=1, name="other"), alias="other")
    env.default.queue(count(1))
    with override_settings(DATABASE_ROUTERS=[routers.RELATING_PATH]):
        await aq(owner.plain).aadd(saved(Plain(pk=1, name="p")), bulk=False)
    return env.default.kinds(), env.other.kinds()


async def cancelled_while_adding_what_was_created(env: CompileEnv) -> tuple[bool, list[str]]:
    """``acreate()`` through a many-to-many manager, cancelled in the INSERT of the through row."""
    return await cancelled(env, aq(book().tags).acreate(name="n"), rows((5,)), count(1))


async def cancelled_in_a_set(env: CompileEnv) -> tuple[bool, list[str]]:
    """``aset()``, cancelled in its second statement, the DELETE."""
    return await cancelled(env, aq(book().tags).aset([]), [(5,)], count(1))
