"""``adelete(obj)`` below its public function (ADR-0013 Decisions 1 and 9; no database): the collect of
one instance beside Django's, the parents of multi-table children, and the checks before any I/O."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast
from unittest.mock import patch

from django.contrib.contenttypes.fields import GenericRelation
from django.db import models
from django.test import override_settings

from asyncopation import adelete
from asyncopation._django import deletion as dd
from asyncopation._django.contenttypes import LoadContentType
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation.engine.runner import Evaluate
from harness.catalog.models import Book, Comment
from tests.support.deletion.models import (
    LABEL,
    Barge,
    Canoe,
    Ferry,
    Harbor,
    Hovercraft,
    Hull,
    Notice,
    Owner,
    OwnerProxy,
    Raft,
    Topic,
    Vessel,
    registry,
)
from tests.support.deletion.scripted import (
    CollectRun,
    collector_view,
    django_instance_collect,
    evaluated_aliases,
    our_collect,
    our_instance_collect,
    plan_view,
)
from tests.support.deletion.store import racer, seeded_store
from tests.support.related_managers import isolated_content_type_cache


class _OwnDelete(models.Model):
    class Meta:
        app_label = LABEL
        apps = registry
        abstract = True

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the model's own delete() ran")


class Archived(_OwnDelete):
    """Inherits a ``delete()`` of its own from an abstract base."""

    class Meta:
        app_label = LABEL
        apps = registry

    def __str__(self) -> str:
        return "archived"


class AsyncArchived(models.Model):
    class Meta:
        app_label = LABEL
        apps = registry

    def __str__(self) -> str:
        return "async archived"

    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the model's own adelete() ran")


def _loaded(obj: Any, alias: str, *deferred: str) -> Any:
    obj._state.adding = False
    obj._state.db = alias
    for attname in deferred:
        del obj.__dict__[attname]
    return obj


INSTANCES: dict[str, tuple[Callable[[str], Any], bool]] = {
    "ferry": (lambda alias: _loaded(_ferry(), alias), False),
    "ferry-deferring-its-parent": (lambda alias: _loaded(_ferry(), alias, "name"), False),
    "ferry-keep-parents": (lambda alias: _loaded(_ferry(), alias), True),
    "vessel-of-a-ferry": (lambda alias: _loaded(Vessel(pk=1, name="vessel-1"), alias), False),
    "barge": (lambda alias: _loaded(_barge(), alias), False),
    "barge-deferring-its-link": (lambda alias: _loaded(_barge(), alias, "vessel_id"), False),
    "barge-keep-parents": (lambda alias: _loaded(_barge(), alias), True),
    "hovercraft": (lambda alias: _loaded(_hovercraft(), alias), False),
    "hovercraft-deferring-its-parents": (
        lambda alias: _loaded(_hovercraft(), alias, "name", "power"),
        False,
    ),
    "hovercraft-keep-parents": (lambda alias: _loaded(_hovercraft(), alias), True),
    "racer": (lambda alias: _loaded(racer(), alias), False),
    "racer-keep-parents": (lambda alias: _loaded(racer(), alias), True),
    "canoe-deferring-its-parent": (
        lambda alias: _loaded(Canoe(id=7, code="hull-7", hull_id="hull-7"), alias, "id"),
        False,
    ),
    "topic": (lambda alias: _loaded(Topic(pk=1), alias), False),
    "owner": (lambda alias: _loaded(Owner(pk=1, code="a"), alias), False),
    # its tickets refer to `code`
    "owner-deferring-a-target": (
        lambda alias: _loaded(Owner(pk=1, code="a"), alias, "code"),
        False,
    ),
}
"""``(the instance, keep_parents)``: collected by both sides from the same rows."""
INSTANCE_NAMES = sorted(INSTANCES)


def _ferry() -> Ferry:
    return Ferry(id=1, vessel_ptr_id=1, name="vessel-1", harbor_id=1)


def _hovercraft() -> Hovercraft:
    return Hovercraft(id=5, vessel_ptr_id=5, name="vessel-5", number=50, engine_ptr_id=50, power=50)


def _barge() -> Barge:
    return Barge(number=11, vessel_id=3, id=3, name="vessel-3", harbor_id=1)


def instance_views(name: str, alias: str) -> tuple[Any, Any]:
    """(what Django's collector holds, our plan) for ``INSTANCES[name]``."""
    build, keep_parents = INSTANCES[name]
    django = django_instance_collect(build(alias), alias, keep_parents=keep_parents)
    ours = our_instance_collect(build(alias), alias, keep_parents=keep_parents)
    assert (django.error, ours.error) == (None, None)
    return collector_view(django.collector), plan_view(ours.plan)


def collected_labels(name: str, alias: str) -> list[str]:
    """The models whose instances the plan of ``INSTANCES[name]`` deletes."""
    build, keep_parents = INSTANCES[name]
    run = our_instance_collect(build(alias), alias, keep_parents=keep_parents)
    return [deletion.model.__name__ for deletion in run.plan.data]


def fast_deleted_labels(name: str, alias: str) -> list[str]:
    """The models the plan of ``INSTANCES[name]`` deletes with one statement, not loaded."""
    build, keep_parents = INSTANCES[name]
    plan = our_instance_collect(build(alias), alias, keep_parents=keep_parents).plan
    return sorted(queryset.model.__name__ for queryset in plan.fast_deletes)


def requests_of_an_instance(name: str, alias: str) -> list[tuple[Any, ...]]:
    build, keep_parents = INSTANCES[name]
    return our_instance_collect(build(alias), alias, keep_parents=keep_parents).brief


def ferry_with_a_cached_parent(alias: str) -> tuple[bool, list[tuple[Any, ...]]]:
    """Collect a ferry whose parent is cached and has other values: whether that very parent is in the
    plan, and the requests."""
    ferry, parent = _loaded(_ferry(), alias, "name"), _loaded(Vessel(pk=1, name="renamed"), alias)
    link: Any = Ferry._meta.get_field("vessel_ptr")
    link.set_cached_value(ferry, parent)
    run = our_instance_collect(ferry, alias)
    vessels = [obj for item in run.plan.data if item.model is Vessel for obj in item.instances]
    return [id(obj) for obj in vessels] == [id(parent)], run.brief


def parents_the_children_hold(case: str, alias: str) -> tuple[bool, set[Any]]:
    """Collect ``case``: whether every multi-table child of the plan has its own link cached with the
    very parent the plan deletes, and the fetch modes of the QuerySets of vessels (the store
    builds the rows without one)."""
    run = our_collect(case, alias)
    plan = run.plan
    planned = {id(obj) for item in plan.data for obj in item.instances}
    children = [obj for item in plan.data for obj in item.instances if type(obj)._meta.parents]
    parents = [
        link.get_cached_value(child, default=None)
        for child in children
        for link in type(child)._meta.parents.values()
    ]
    assert parents
    return (
        all(id(parent) in planned for parent in parents),
        {
            request.queryset._fetch_mode
            for request in run.requests
            if isinstance(request, Evaluate) and request.queryset.model is Vessel
        },
    )


def aliases_of(case: str, alias: str) -> set[Any]:
    return evaluated_aliases(our_collect(case, alias))


def origin_is_the_instance(alias: str) -> bool:
    owner = _loaded(Owner(pk=1, code="a"), alias)
    return our_instance_collect(owner, alias).plan.origin is owner


def kept_parent_requests(alias: str) -> list[tuple[Any, ...]]:
    """The requests for a raft that defers what only its kept parent's relations read."""
    raft = _loaded(Raft(id=1, hull_ptr_id=1, code="a"), alias, "code")
    return our_instance_collect(raft, alias, keep_parents=True).brief


def parent_keys_by_code() -> list[Any]:
    """The keys of parents their children link to by a field that is not the primary key."""
    code = Hull._meta.get_field("code")
    return list(dd.parents_by_key([Hull(pk=1, code="a"), Hull(pk=2, code="b")], code))


def fields_read(model: Any, keep_parents: bool) -> set[str]:
    """The fields ``collect`` reads on an instance of ``model``."""
    return {field.name for field in dd.read_fields(model, keep_parents)}


def book_without_a_content_type_row(alias: str) -> CollectRun:
    """Collect a book on a cold ContentType cache when its row is missing."""
    store = seeded_store()
    store.rows[cast(Any, Comment._meta.get_field("content_type").remote_field).model] = []
    return our_instance_collect(_loaded(Book(pk=1, title="t", pages=1), alias), alias, store=store)


# -- generic relations --------------------------------------------------------------------------------


class _Reworked(GenericRelation):
    """A subclass of Django's ``GenericRelation`` with its own ``bulk_related_objects``."""

    def bulk_related_objects(self, objs: Any, using: Any = None) -> Any:
        raise AssertionError("the user's bulk_related_objects ran")


class _Renamed(GenericRelation):
    """A subclass that keeps Django's."""


GENERIC_FIELDS: dict[str, Any] = {
    "django": lambda: Book._meta.get_field("comments"),
    "subclass": lambda: _Renamed(Comment),
    "subclass-with-its-own": lambda: _Reworked(Comment),
    "unrelated": lambda: Notice._meta.get_field("readers"),
}


def is_ported(kind: str) -> bool:
    return dd.is_django_generic_relation(GENERIC_FIELDS[kind]())


def content_type_key(for_concrete_model: bool) -> Any:
    """The natural key looked up for a proxy with a generic relation, on a cold cache."""
    field = GenericRelation(Comment, for_concrete_model=for_concrete_model)
    field.model = OwnerProxy
    with isolated_content_type_cache():
        load = dd.content_type_of(field, "default")
    assert isinstance(load, LoadContentType)
    return load.key


def generic_targets_view(alias: str) -> tuple[Any, Any, bool]:
    """(the alias, the prefetch lookups, whether the QuerySet raises on lazy access)."""
    field: Any = Book._meta.get_field("comments")
    queryset = dd.generic_targets(field, [Book(pk=1)], alias, Book(pk=5))
    return (
        queryset._db,
        queryset._prefetch_related_lookups,
        queryset._fetch_mode is FETCH_RAISE_PEERS,
    )


def ferries_without_a_parent_row(alias: str) -> tuple[CollectRun, CollectRun]:
    """Collect a harbor when the row of its second ferry's parent is gone (as deleted by another
    transaction): (the run, the same one when the row is there)."""
    store = seeded_store()
    store.rows[Vessel] = [row for row in store.rows[Vessel] if row.pk != 2]
    return our_collect("harbor", alias, store=store), our_collect("harbor", alias)


# -- the checks before any I/O ------------------------------------------------------------------------


def refusal(kind: str) -> tuple[str, str]:
    """(error type, message) of ``adelete()``'s checks."""
    target = {
        "queryset": lambda: Harbor.objects.all(),
        "class": lambda: Harbor,
        "own-delete": lambda: Archived(pk=1),
        "own-adelete": lambda: AsyncArchived(pk=1),
        "unsaved": Harbor,
    }[kind]()
    return _raised(lambda: adelete(target))


async def aliases_used(using: str) -> tuple[str, str]:
    """``adelete(owner, using=using)`` up to its first request: (the alias the delete runs on, the alias
    the collect asks)."""

    async def first_request(alias: str, collect: Callable[[bool], Any]) -> Any:
        core = collect(True)
        request = next(core)
        core.close()
        return alias, request.alias

    with patch("asyncopation.deletion.api._collect_and_delete", first_request):
        used: Any = await adelete(_loaded(Owner(pk=1, code="a"), "default"), using=using)
    return used


def unsaved_in_django() -> tuple[str, str]:
    return _raised(Harbor().delete)


def _raised(call: Callable[[], Any]) -> tuple[str, str]:
    try:
        call()
    except Exception as exc:
        return type(exc).__name__, str(exc)
    return "none", ""


class RecordingRouter:
    """Sends every write to ``replica`` and records the hints."""

    hints: list[Any] = []  # noqa: RUF012 - emptied by `routed_alias`

    def db_for_read(self, model: Any, **hints: Any) -> str:
        return "read"

    def db_for_write(self, model: Any, **hints: Any) -> str:
        self.hints.append((model, hints.get("instance")))
        return "write"


def routed_alias(using: str | None) -> tuple[str, bool]:
    """The alias of ``adelete(proxy, using=using)`` under ``RecordingRouter``, and whether the router
    was asked with the instance and its own class (a proxy)."""
    owner = _loaded(OwnerProxy(pk=1), "default")
    RecordingRouter.hints.clear()
    with override_settings(DATABASE_ROUTERS=[RecordingRouter()]):
        alias = dd.write_alias(owner, using)
    return alias, RecordingRouter.hints == [(OwnerProxy, owner)]
