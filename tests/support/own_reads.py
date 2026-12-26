"""QuerySet and manager classes that override Django's read methods, with and without a declared async version
(ADR-0023 Decision 11)."""

from __future__ import annotations

import gc
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from unittest import mock

from django.db import IntegrityError, models
from django.db.models import Count

from asyncopation import (
    AsyncObjects,
    afetch,
    aprefetch_related_objects,
    aq,
    aq_base,
    arefresh_from_db,
    asave,
    async_override,
    declare,
)
from asyncopation.engine.cores import get_core
from asyncopation.engine.runner import run_scopeless_core
from tests.support.afetch_unit import peered, saved
from tests.support.engine.evaluate import CompileEnv
from tests.support.relations.models import Named, _meta
from tests.support.writes.fake import rows

LOG: list[str] = []
"""The versions that ran, in order."""


def _own(name: str) -> Any:
    """``<name>()`` as a project writes it: something of its own around ``super().<name>()``."""

    def method(self: Any, *args: Any, **kwargs: Any) -> Any:
        return "own", getattr(models.QuerySet, name)(self, *args, **kwargs)

    method.__name__ = name
    return method


def _version(name: str, layer: str = "queryset") -> Any:
    async def method(self: Any, *args: Any, **kwargs: Any) -> Any:
        LOG.append(f"{layer} a{name}")
        return "own", await getattr(aq_base(self), f"a{name}")(*args, **kwargs)

    method.__name__ = f"a{name}"
    return async_override(method)


def _class(title: str, *bases: type, **attributes: Any) -> Any:
    return type(title, bases, {"__module__": __name__, **attributes})


NAMES = (
    "get", "first", "last", "earliest", "latest", "count", "exists", "contains", "aggregate", "in_bulk", "explain",
)  # fmt: skip
OVERRIDES = {name: _own(name) for name in NAMES}
VERSIONS = {f"a{name}": _version(name) for name in NAMES}

WITHOUT = {
    name: _class(f"Own_{name}", models.QuerySet, **{name: OVERRIDES[name]}) for name in NAMES
}
"""Per read: a class that overrides it and nothing else."""
WithVersions = _class("WithVersions", models.QuerySet, **OVERRIDES, **VERSIONS)
"""Every read with its version."""


class Unmarked(models.QuerySet):
    async def acount(self) -> Any:
        return "own"


class BelowTheVersion(WithVersions):
    def count(self) -> Any:
        return "below"


class OwnStep(models.QuerySet):
    def _earliest(self, *fields: Any) -> Any:
        return "own"


# -- managers -------------------------------------------------------------------------------------------------
class SynchronousManager(models.Manager):
    """Django's ``Manager.acount()`` is the QuerySet's: it does not call this."""

    def count(self) -> Any:
        return "own"


VersionManager = _class(
    "VersionManager",
    models.Manager,
    count=lambda self: "own",
    acount=_version("count", "manager"),
)
UnmarkedManager = _class("UnmarkedManager", models.Manager, acount=Unmarked.acount)


class Room(Named):
    Meta = _meta()


class Seat(Named):
    room = models.ForeignKey(Room, models.CASCADE, null=True, related_name="seats")
    objects = VersionManager.from_queryset(WithVersions)()
    aobjects = AsyncObjects()

    Meta = _meta()


class Bench(Named):
    """The same with an override that has no version."""

    next = models.ForeignKey("self", models.CASCADE, null=True, related_name="+")
    objects = WITHOUT["get"].as_manager()

    Meta = _meta(base_manager_name="objects")


def bench(**values: Any) -> Any:
    return saved(Bench(pk=1, name="a", **values))


def managed(manager_class: Any, queryset_class: Any = models.QuerySet) -> Any:
    manager = manager_class.from_queryset(queryset_class)()
    manager.model = Room
    return manager


# -- calls ----------------------------------------------------------------------------------------------------
ROOM = (1, "a")
CALLS: dict[str, tuple[Callable[[Any], Awaitable[Any]], Any]] = {
    "get": (lambda wrapper: wrapper.aget(pk=1), [ROOM]),
    "first": (lambda wrapper: wrapper.afirst(), [ROOM]),
    "last": (lambda wrapper: wrapper.alast(), [ROOM]),
    "earliest": (lambda wrapper: wrapper.aearliest("pk"), [ROOM]),
    "latest": (lambda wrapper: wrapper.alatest("pk"), [ROOM]),
    "count": (lambda wrapper: wrapper.acount(), rows((3,))),
    "exists": (lambda wrapper: wrapper.aexists(), rows((1,))),
    "contains": (lambda wrapper: wrapper.acontains(saved(Room(pk=1, name="a"))), rows((1,))),
    "aggregate": (lambda wrapper: wrapper.aaggregate(n=Count("pk")), rows((3,))),
    "in_bulk": (lambda wrapper: wrapper.ain_bulk([1]), [ROOM]),
    "explain": (lambda wrapper: wrapper.aexplain(), [("plan",)]),
}
"""Per read: the call, and what the driver answers."""

INNER = {"earliest": "aget", "latest": "aget", "contains": "aexists"}
"""What Django's method calls on the QuerySet, by its async name."""


ANSWERS: dict[str, Any] = {
    "get": ("own", 1),
    "first": ("own", 1),
    "last": ("own", 1),
    "earliest": ("own", ("own", 1)),
    "latest": ("own", ("own", 1)),
    "count": ("own", 3),
    "exists": ("own", True),
    "contains": ("own", ("own", True)),
    "aggregate": ("own", {"n": 3}),
    "in_bulk": ("own", {1: 1}),
    "explain": ("own", "plan"),
}
"""Per read: what the class with every version answers, once for each version (objects as their keys)."""


def described_answer(answer: Any) -> Any:
    if isinstance(answer, tuple):
        return tuple(described_answer(one) for one in answer)
    if isinstance(answer, dict):
        return {key: described_answer(one) for key, one in answer.items()}
    return answer.pk if isinstance(answer, models.Model) else answer


def expected_versions(name: str) -> list[str]:
    inner = [f"queryset {INNER[name]}"] if name in INNER else []
    return [f"queryset a{name}", *inner]


async def ran(env: CompileEnv, call: Callable[[], Awaitable[Any]], *answers: Any) -> Any:
    """The result of ``call()``; ``LOG`` has the versions that ran."""
    LOG.clear()
    env.default.queue(*answers)
    return await call()


async def read(env: CompileEnv, source: Any, name: str) -> Any:
    call, answer = CALLS[name]
    return await ran(env, lambda: call(aq(source)), answer)


async def patched_later(env: CompileEnv) -> tuple[Any, Any]:
    """The answer of a class before and after it gets a version (a library that patches it at start-up)."""
    queryset_class = _class("Patched", models.QuerySet)
    before = await read(env, queryset_class(Room), "count")
    queryset_class.count, queryset_class.acount = OVERRIDES["count"], VERSIONS["acount"]
    return before, await read(env, queryset_class(Room), "count")


async def created_or_found(env: CompileEnv, *answers: Any) -> Any:
    return await ran(env, lambda: aq(WithVersions(Room)).aget_or_create(name="a"), *answers)


DECLARED: dict[str, Callable[[Any], Awaitable[Any]]] = {
    "aget": lambda query: query.aget(),
    "afirst": lambda query: query.afirst(),
}


async def of_a_declared_query(queryset_class: Any, method: str) -> Any:
    return await DECLARED[method](declare(queryset_class(Room)))


OF_AN_INSTANCE: dict[str, tuple[Callable[[Any], Awaitable[Any]], str]] = {
    "arefresh_from_db": (arefresh_from_db, "arefresh_from_db() runs aget()"),
    "afetch": (
        lambda obj: afetch(obj, "next"),
        "loading a relation or a deferred field runs aget()",
    ),
}
"""What reads an instance through the base manager: the call, and how its refusal begins."""


class _Loaded(models.QuerySet):
    """A version that needs no driver: it answers an object of its own."""

    def get(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("get() ran on the event loop")

    @async_override
    async def aget(self, *args: Any, **kwargs: Any) -> Any:
        LOG.append("queryset aget")
        return saved(self.model(pk=2, name="loaded"))

    def in_bulk(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("in_bulk() ran on the event loop")

    @async_override
    async def ain_bulk(self, id_list: Any = None, *, field_name: str = "pk") -> Any:
        LOG.append("queryset ain_bulk")
        return {pk: f"loaded {pk}" for pk in id_list}


class Stool(Named):
    next = models.ForeignKey("self", models.CASCADE, null=True, related_name="+")
    objects = _Loaded.as_manager()

    Meta = _meta(base_manager_name="objects")


async def refreshed_name(env: CompileEnv) -> str:
    obj = saved(Stool(pk=2, name="old"))
    await ran(env, lambda: arefresh_from_db(obj))
    return obj.name


async def fetched_name(env: CompileEnv) -> str:
    obj = saved(Stool(pk=1, name="old", next_id=2))
    return (await ran(env, lambda: afetch(obj, "next"))).name


async def fetched_without_a_row(env: CompileEnv) -> tuple[str, str]:
    """The error of ``afetch()`` when the version finds nothing."""

    async def nothing(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise self.model.DoesNotExist("said by the project")

    obj = saved(Stool(pk=1, name="old", next_id=2))
    with mock.patch.object(_Loaded, "aget", async_override(_named(nothing, "aget"))):
        try:
            await ran(env, lambda: afetch(obj, "next"))
        except Stool.DoesNotExist as error:
            return type(error).__name__, str(error)
    raise AssertionError("no error")


def _named(function: Any, name: str) -> Any:
    function.__name__ = name
    return function


class Couch(Named):
    objects = WITHOUT["in_bulk"].as_manager()

    Meta = _meta(base_manager_name="objects")


async def deferred_names(env: CompileEnv, model: Any) -> list[str]:
    """``afetch(first, "name")`` of two peers loaded without their name: the names of both."""
    env.default.queue([(1,), (2,)])
    objs = await aq(model.objects.only("pk")).alist()
    await ran(env, lambda: afetch(objs[0], "name"))
    return [obj.name for obj in objs]


# -- versions that go on with the port and answer what it does ------------------------------------------------
ARGUMENTS: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
"""What each call of :class:`Recording`'s ``aget()`` was given."""


class Recording(models.QuerySet):
    def get(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("get() ran on the event loop")

    @async_override
    async def aget(self, *args: Any, **kwargs: Any) -> Any:
        ARGUMENTS.append((args, kwargs))
        return await aq_base(self).aget(*args, **kwargs)


class Sofa(Named):
    next = models.ForeignKey("self", models.CASCADE, null=True, related_name="+")
    objects = Recording.as_manager()

    Meta = _meta(base_manager_name="objects")


class Desk(Named):
    room = models.OneToOneField(Room, models.CASCADE, related_name="desk")
    objects = Recording.as_manager()

    Meta = _meta(base_manager_name="objects")


@dataclass(frozen=True)
class Seen:
    result: Any
    arguments: list[tuple[tuple[Any, ...], dict[str, Any]]]
    statements: list[tuple[str, tuple[Any, ...]]]


async def recorded(env: CompileEnv, call: Callable[[], Awaitable[Any]], *answers: Any) -> Seen:
    ARGUMENTS.clear()
    result = await ran(env, call, *answers)
    said = [(one.sql or one.kind, tuple(one.params or ())) for one in env.default.statements]
    return Seen(result, list(ARGUMENTS), said)


async def forward_through_a_version(env: CompileEnv) -> Seen:
    obj = saved(Sofa(pk=1, name="old", next_id=2))
    return await recorded(env, lambda: afetch(obj, "next"), [(2, "n", None)])


async def reverse_through_a_version(env: CompileEnv) -> Seen:
    return await recorded(env, lambda: afetch(saved(Room(pk=5, name="r")), "desk"), [(2, "n", 5)])


def row_missing() -> Awaitable[Any]:
    """``get()`` as a core, as the target of a generic foreign key is read: no row is an error there."""
    return run_scopeless_core(get_core(Recording(Room), (), {"pk": 1}))


FOUND = {
    "aget_or_create": lambda: aq(Recording(Room)).aget_or_create(name="a"),
    "aupdate_or_create": lambda: aq(Recording(Room)).aupdate_or_create(
        name="a", defaults={"name": "b"}
    ),
}
DUPLICATE = IntegrityError("duplicate")

FROM = {
    "queryset": lambda: Stand.objects.all(),
    "aq": lambda: aq(Stand.objects.all()),
    "aobjects": lambda: Stand.aobjects,
}


class Stand(Named):
    objects = Recording.as_manager()
    aobjects = AsyncObjects()

    Meta = _meta()


async def refreshed_from(env: CompileEnv, source: str) -> tuple[str, int]:
    """The name of an object after ``arefresh_from_db(from_queryset=...)``, and the calls of the version."""
    obj = saved(Stand(pk=1, name="old"))
    seen = await recorded(
        env, lambda: arefresh_from_db(obj, from_queryset=FROM[source]()), [(1, "new")]
    )
    return obj.name, len(seen.arguments)


def _echo(name: str) -> Any:
    async def method(self: Any, *args: Any, **kwargs: Any) -> Any:
        return args, kwargs

    return async_override(_named(method, name))


ECHOED = ("aget", "aaggregate", "ain_bulk", "aexplain", "aearliest", "alatest")
Echo = _class("Echo", models.QuerySet, **{name: _echo(name) for name in ECHOED})
"""Its versions answer the arguments they were given."""


class TwoManagers(VersionManager):
    @async_override
    async def acount(self) -> Any:
        LOG.append("second manager acount")
        return await aq_base(self).acount()


class _OwnExists(models.Manager):
    def exists(self) -> Any:
        return "own"


class ExistsInACount(_OwnExists):
    @async_override
    async def acount(self) -> Any:
        return await aq_base(self).aexists()


def filled(queryset_class: Any) -> Any:
    queryset = queryset_class(Room)
    queryset._result_cache = [saved(Room(pk=1, name="a"))]
    return queryset


async def prefetched_by_a_deferred_key(env: CompileEnv, model: Any) -> Any:
    """A prefetch that has to load the deferred key of an object of ``model``."""
    obj = saved(model(pk=1, name="a"))
    del obj.__dict__["next_id"]
    return await ran(env, lambda: aprefetch_related_objects([obj], "next"))


def seats_of_a_room() -> Awaitable[int]:
    room: Any = Room(pk=1)
    return aq(room.seats).acount()


# -- an `a<name>()` that is not marked, where Django calls `<name>()` ------------------------------------------
class NativeAsync(models.QuerySet):
    async def aget(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Django does not call aget() here")

    async def aexists(self) -> Any:
        raise AssertionError("Django does not call aexists() here")

    async def ain_bulk(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Django does not call ain_bulk() here")


class Lamp(Named):
    next = models.ForeignKey("self", models.CASCADE, null=True, related_name="+")
    objects = NativeAsync.as_manager()

    Meta = _meta(base_manager_name="objects")


async def _fetched_lamp() -> Any:
    return await afetch(saved(Lamp(pk=5, name="old", next_id=1)), "next")


async def _refreshed_lamp() -> Any:
    lamp = saved(Lamp(pk=1, name="old", next_id=None))
    await arefresh_from_db(lamp)
    return lamp


async def _lamp_with_a_loaded_name() -> Any:
    lamps = [saved(Lamp(pk=1)), saved(Lamp(pk=2))]
    for lamp in lamps:
        del lamp.__dict__["name"]
    peered(lamps)
    await afetch(lamps[0], "name")
    return lamps[0]


async def _prefetched_by_a_deferred_key() -> Any:
    lamp = saved(Lamp(pk=1, name="a"))
    del lamp.__dict__["next_id"]
    await aprefetch_related_objects([lamp], "next")
    return lamp


NATIVE: dict[str, tuple[Callable[[], Awaitable[Any]], Any]] = {
    "aget_or_create": (lambda: aq(NativeAsync(Room)).aget_or_create(name="a"), [(1, "a")]),
    "aearliest": (lambda: aq(NativeAsync(Room)).aearliest("pk"), [(1, "a")]),
    "alatest": (lambda: aq(NativeAsync(Room)).alatest("pk"), [(1, "a")]),
    "acontains": (lambda: aq(NativeAsync(Room)).acontains(Room(pk=1)), rows((1,))),
    "afetch": (_fetched_lamp, [(1, "a", None)]),
    "arefresh_from_db": (_refreshed_lamp, [(1, "a", None)]),
    "deferred-peers": (_lamp_with_a_loaded_name, [(1, "a"), (2, "b")]),
    "deferred-key": (_prefetched_by_a_deferred_key, [(1, None)]),
}


async def past_an_unmarked_version(env: CompileEnv, name: str) -> Any:
    """What the call gives for a class whose own ``aget()`` Django would not call."""
    call, answer = NATIVE[name]
    return described_answer(await ran(env, call, answer))


class QuietAsync(models.QuerySet):
    async def aget(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("refused")


class ManagerWithAGet(models.Manager):
    @async_override
    async def aget(self, *args: Any, **kwargs: Any) -> Any:
        return "own"


async def declared_through_a_manager() -> Any:
    return await declare(managed(ManagerWithAGet)).aget()


# -- an unmarked `aget()` in front of a marked one --------------------------------------------------------------
class OnlyAVersion(models.QuerySet):
    @async_override
    async def aget(self, *args: Any, **kwargs: Any) -> Any:
        return await aq_base(self).aget(*args, **kwargs)


class HidesAVersion(OnlyAVersion):
    async def aget(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("not marked")


class Hammock(Named):
    next = models.ForeignKey("self", models.CASCADE, null=True, related_name="+")
    objects = HidesAVersion.as_manager()

    Meta = _meta(base_manager_name="objects")


HIDDEN: dict[str, Callable[[], Awaitable[Any]]] = {
    "aearliest": lambda: aq(HidesAVersion(Room)).aearliest("pk"),
    "aget_or_create": lambda: aq(HidesAVersion(Room)).aget_or_create(name="a"),
    "afetch": lambda: afetch(saved(Hammock(pk=1, name="a", next_id=2)), "next"),
    "arefresh_from_db": lambda: arefresh_from_db(saved(Hammock(pk=1, name="a"))),
}


# -- the error of a version ----------------------------------------------------------------------------------
def _raises(then: Callable[[], None]) -> Any:
    async def aget(self: Any, *args: Any, **kwargs: Any) -> Any:
        LOG.append("queryset aget")
        if LOG.count("queryset aget") > 1:
            return saved(Stool(pk=3, name="of the new key"))
        then()
        raise self.model.DoesNotExist("said by the project")

    return mock.patch.object(_Loaded, "aget", async_override(_named(aget, "aget")))


async def fetched_after_the_key_changed(env: CompileEnv) -> tuple[str, int]:
    """``afetch()`` of a relation whose key changes while the version finds no row for the old one: the name of
    what was loaded, and the calls of the version."""
    obj: Any = saved(Stool(pk=1, name="old", next_id=2))
    with _raises(lambda: setattr(obj, "next_id", 3)):
        found: Any = await ran(env, lambda: afetch(obj, "next"))
    return found.name, len(LOG)


async def error_of_a_deferred_field(env: CompileEnv) -> str:
    """What ``afetch()`` of the deferred name of one object raises when the version finds no row."""
    obj = saved(Stool(pk=1))
    del obj.__dict__["name"]
    with _raises(lambda: None):
        try:
            await ran(env, lambda: afetch(obj, "name"))
        except Stool.DoesNotExist as error:
            return str(error)
    raise AssertionError("no error")


async def error_outlives_the_call(env: CompileEnv, name: str) -> bool:
    """Whether the error of a version is still there without the garbage collector, once ``afetch(obj, name)``
    raised it and it was handled."""
    obj = saved(Stool(pk=1, name="old", next_id=2))
    del obj.__dict__["name"]
    kept: Any = None
    gc.collect()
    gc.disable()
    try:
        with _raises(lambda: None):
            try:
                await ran(env, lambda: afetch(obj, name))
            except Stool.DoesNotExist as error:
                kept = weakref.ref(error)
        return kept() is not None
    finally:
        gc.enable()


# -- a save, whose `exists()` and `aggregate()` are ported ----------------------------------------------------
class DeclaresExists(models.QuerySet):
    @async_override
    async def aexists(self) -> Any:
        return await aq_base(self).aexists()


class Cradle(Named):
    objects = DeclaresExists.as_manager()

    Meta = _meta(base_manager_name="objects", select_on_save=True)


def saved_cradle() -> Awaitable[None]:
    return asave(saved(Cradle(pk=1, name="a")))
