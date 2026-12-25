"""Models whose QuerySet class, manager class, or both, override Django's writes and declare async versions
(ADR-0023 Decision 2). Every version notes itself in ``CALLS`` and goes on with ``aq_base(self)``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.db import models

from asyncopation import AsyncObjects, aq, aq_base, async_override
from asyncopation._django.fetch_modes import is_raising
from tests.support.afetch_unit import saved
from tests.support.engine.evaluate import CompileEnv
from tests.support.related_managers import cache_content_type, isolated_content_type_cache
from tests.support.relations.fake import said
from tests.support.relations.models import Named, _meta
from tests.support.writes.fake import count, rows

CALLS: list[tuple[str, str, list[str]]] = []
"""``(layer, method, names of the keyword arguments)`` of every version that ran, in order."""
ALIASES: list[str | None] = []
"""The alias each of them was bound to; None: the router is still to be asked."""
NAMES = (
    "create", "bulk_create", "update", "bulk_update", "get_or_create", "update_or_create", "delete",
)  # fmt: skip


def _methods(layer: str, names: tuple[str, ...]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for name in names:
        found[name], found[f"a{name}"] = _synchronous(name), _version(layer, name)
    return found


def _synchronous(name: str) -> Any:
    def method(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"{name}() ran on the event loop")

    method.__name__ = name
    return method


def _version(layer: str, name: str) -> Any:
    async def method(self: Any, *args: Any, **kwargs: Any) -> Any:
        CALLS.append((layer, name, sorted(kwargs)))
        ALIASES.append(self._db)
        return await getattr(aq_base(self), f"a{name}")(*args, **kwargs)

    method.__name__ = f"a{name}"
    return async_override(method)


QuerySetVersions: Any = type(
    "QuerySetVersions", (models.QuerySet,), {"__module__": __name__, **_methods("queryset", NAMES)}
)
_ON_A_MANAGER = _methods("manager", NAMES[:-1])
ManagerVersions: Any = type(
    "ManagerVersions", (models.Manager,), {"__module__": __name__, **_ON_A_MANAGER}
)


class Shelf(Named):
    linked = models.ManyToManyField("Linked", related_name="+")
    noted = GenericRelation("Noted")

    Meta = _meta()


class _Placed(Named):
    aobjects = AsyncObjects()

    Meta = _meta(abstract=True)


class OnQuerySet(_Placed):
    shelf = models.ForeignKey(Shelf, models.CASCADE, null=True, related_name="on_queryset")
    objects = QuerySetVersions.as_manager()

    Meta = _meta()


class OnManager(_Placed):
    shelf = models.ForeignKey(Shelf, models.CASCADE, null=True, related_name="on_manager")
    objects = ManagerVersions()

    Meta = _meta()


class OnBoth(_Placed):
    shelf = models.ForeignKey(Shelf, models.CASCADE, null=True, related_name="on_both")
    objects = ManagerVersions.from_queryset(QuerySetVersions)()

    Meta = _meta()


class Linked(_Placed):
    objects = ManagerVersions.from_queryset(QuerySetVersions)()

    Meta = _meta()


class Noted(_Placed):
    content_type = models.ForeignKey(ContentType, models.CASCADE)
    object_id = models.IntegerField()
    target = GenericForeignKey()
    objects = ManagerVersions.from_queryset(QuerySetVersions)()

    Meta = _meta()


# -- calls ---------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Ran:
    calls: list[tuple[str, str, list[str]]]
    statements: list[str]
    result: Any


async def ran(env: CompileEnv, call: Callable[[], Awaitable[Any]], *queued: Any) -> Ran:
    CALLS.clear()
    env.default.queue(*queued)
    with isolated_content_type_cache():
        cache_content_type(Shelf)
        result = await call()
    return Ran(list(CALLS), said(env), result)


async def aliases_of(env: CompileEnv, entry: str) -> list[str | None]:
    call, answers, _ = ENTRIES[entry]
    ALIASES.clear()
    await ran(env, call, *answers)
    return list(ALIASES)


WRITES: dict[str, Callable[[Any], Awaitable[Any]]] = {
    "update": lambda wrapper: wrapper.aupdate(name="x"),
    "delete": lambda wrapper: wrapper.adelete(),
}


async def read_after_a_version(env: CompileEnv, write: str) -> tuple[bool, list[Any], bool]:
    """Whether an evaluated QuerySet has lost its rows after a version ran, what the wrapper reads then, and
    whether those objects refuse to load a field on the event loop."""
    queryset = OnQuerySet.objects.all()
    queryset._result_cache = [_row(OnQuerySet)]
    wrapper = aq(queryset)
    env.default.queue(count(1))
    await WRITES[write](wrapper)
    dropped = queryset._result_cache is None
    env.default.queue([(7, "new", None)])
    found = await wrapper.alist()
    return dropped, [obj.pk for obj in found], is_raising(found[0]._state.fetch_mode)


def shelf() -> Any:
    return saved(Shelf(pk=1, name="s"))


def _row(model: Any) -> Any:
    return saved(model(pk=1, name="n"))


ENTRIES: dict[str, tuple[Callable[[], Awaitable[Any]], list[Any], list[tuple[str, str, list[str]]]]]
ENTRIES = {
    "queryset": (
        lambda: aq(OnQuerySet.objects.all()).acreate(name="n"),
        [rows((1,))],
        [("queryset", "create", ["name"])],
    ),
    "manager-of-a-queryset-class": (
        lambda: aq(OnQuerySet.objects).acreate(name="n"),
        [rows((1,))],
        [("queryset", "create", ["name"])],
    ),
    "aobjects-of-a-queryset-class": (
        lambda: OnQuerySet.aobjects.acreate(name="n"),
        [rows((1,))],
        [("queryset", "create", ["name"])],
    ),
    "manager-class": (
        lambda: aq(OnManager.objects).acreate(name="n"),
        [rows((1,))],
        [("manager", "create", ["name"])],
    ),
    # what `all()` answers is a QuerySet: the manager's method is not in front of it
    "queryset-of-a-manager-class": (
        lambda: aq(OnManager.objects.all()).acreate(name="n"),
        [rows((1,))],
        [],
    ),
    "both": (
        lambda: aq(OnBoth.objects).acreate(name="n"),
        [rows((1,))],
        [("manager", "create", ["name"]), ("queryset", "create", ["name"])],
    ),
    "aobjects-of-both": (
        lambda: OnBoth.aobjects.acreate(name="n"),
        [rows((1,))],
        [("manager", "create", ["name"]), ("queryset", "create", ["name"])],
    ),
    # the relation is in the arguments before the first version sees them
    "reverse-of-a-queryset-class": (
        lambda: aq(shelf().on_queryset).acreate(name="n"),
        [rows((1,))],
        [("queryset", "create", ["name", "shelf"])],
    ),
    "reverse-of-both": (
        lambda: aq(shelf().on_both).acreate(name="n"),
        [rows((1,))],
        [
            ("manager", "create", ["name", "shelf"]),
            ("queryset", "create", ["name", "shelf"]),
        ],
    ),
    "generic": (
        lambda: aq(shelf().noted).acreate(name="n"),
        [rows((1,))],
        # Django's manager calls `super().using(db).create()`: the manager class has no part in it
        [("queryset", "create", ["content_type", "name", "object_id"])],
    ),
    "generic-behind-the-manager": (
        lambda: aq_base(shelf().noted, behind=Noted.objects.__class__).acreate(name="n"),
        [rows((1,))],
        # `super(ManagerVersions, manager).create()` is behind what adds the relation
        [("queryset", "create", ["name"])],
    ),
    "generic-get-or-create": (
        lambda: aq(shelf().noted).aget_or_create(name="n"),
        [[], rows((1,))],
        [
            ("queryset", "get_or_create", ["content_type", "name", "object_id"]),
            ("queryset", "create", ["content_type", "name", "object_id"]),
        ],
    ),
    "generic-bulk-create": (
        lambda: aq(shelf().noted).abulk_create([Noted(name="n", object_id=1, content_type_id=1)]),
        [rows((1,))],
        [("manager", "bulk_create", []), ("queryset", "bulk_create", [])],
    ),
    "many-to-many": (
        lambda: aq(shelf().linked).acreate(name="n"),
        [rows((1,)), rows((1,))],
        [("manager", "create", ["name"]), ("queryset", "create", ["name"])],
    ),
    "bulk-create": (
        lambda: aq(OnBoth.objects).abulk_create([OnBoth(name="n")], ignore_conflicts=True),
        [count(1)],
        [
            ("manager", "bulk_create", ["ignore_conflicts"]),
            ("queryset", "bulk_create", ["ignore_conflicts"]),
        ],
    ),
    "update": (
        lambda: aq(OnBoth.objects).aupdate(name="n"),
        [count(1)],
        [("manager", "update", ["name"]), ("queryset", "update", ["name"])],
    ),
    "delete": (
        lambda: aq(OnBoth.objects.filter(pk=1)).adelete(),
        [count(1)],
        [("queryset", "delete", [])],
    ),
    # Django's `bulk_update()` calls `update()` of the QuerySet class for each batch
    "bulk-update": (
        lambda: aq(OnBoth.objects).abulk_update([_row(OnBoth)], ["name"]),
        [count(1)],
        [
            ("manager", "bulk_update", []),
            ("queryset", "bulk_update", []),
            ("queryset", "update", ["name"]),
        ],
    ),
    "get-or-create": (
        lambda: aq(OnBoth.objects).aget_or_create(name="n", defaults={"shelf": None}),
        [[], rows((1,))],
        [
            ("manager", "get_or_create", ["defaults", "name"]),
            ("queryset", "get_or_create", ["defaults", "name"]),
            ("queryset", "create", ["name", "shelf"]),
        ],
    ),
    "update-or-create": (
        lambda: aq(OnBoth.objects).aupdate_or_create(name="n"),
        [[], rows((1,))],
        [
            ("manager", "update_or_create", ["name"]),
            ("queryset", "update_or_create", ["name"]),
            ("queryset", "get_or_create", ["name"]),
            ("queryset", "create", ["name"]),
        ],
    ),
}
"""Name: (call, driver answers, the versions that run)."""


# -- classes that skip something -------------------------------------------------------------------------------
class NoVersion(models.QuerySet):
    def create(self, **kwargs: Any) -> Any:
        return super().create(**kwargs)


class Unmarked(NoVersion):
    async def acreate(self, **kwargs: Any) -> Any:
        return await super().acreate(**kwargs)


class Version(NoVersion):
    @async_override
    async def acreate(self, **kwargs: Any) -> Any:
        return await aq_base(self).acreate(**kwargs)


class BelowTheVersion(Version):
    def create(self, **kwargs: Any) -> Any:
        return super().create(**kwargs)


class VersionOfItsOwn(QuerySetVersions):
    """One version stands for its own override; the one of the parent is behind it."""

    def create(self, **kwargs: Any) -> Any:
        return super().create(**kwargs)

    @async_override
    async def acreate(self, **kwargs: Any) -> Any:
        CALLS.append(("own", "create", sorted(kwargs)))
        return await super().acreate(**kwargs)


class _AnotherOverride(models.QuerySet):
    def create(self, **kwargs: Any) -> Any:
        return super().create(**kwargs)


class BesideAnother(_AnotherOverride):
    """Its version stands for its parent's override too, as ``super().create()`` would reach it."""

    @async_override
    async def acreate(self, **kwargs: Any) -> Any:
        CALLS.append(("own", "create", sorted(kwargs)))
        return await aq_base(self).acreate(**kwargs)


class _Mixin(models.QuerySet):
    @async_override
    async def acreate(self, **kwargs: Any) -> Any:
        return await aq_base(self).acreate(**kwargs)


class InFrontOfAnother(_Mixin, _AnotherOverride):
    """The mixin's version does not derive from the class whose override it would skip."""


def query(queryset_class: Any) -> Any:
    return aq(queryset_class(OnManager))
