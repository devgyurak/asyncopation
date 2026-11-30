"""`afetch()` of deferred fields and the nested attname loads over recording drivers (ADR-0010
Decisions 2, 4 and 8; no database): the requests of both field paths, the batches, cancellation,
values another task writes and pks it changes during the await, the refusals, the descriptor
subclasses Django ships (`FileDescriptor`) and the ones the port refuses."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.apps.registry import Apps
from django.db import models
from django.db.models.fields.related_descriptors import ForeignKeyDeferredAttribute  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.query_utils import DeferredAttribute

from asyncopation import AFETCH_PEERS, afetch
from asyncopation._django import fetch
from asyncopation._django import query as dq
from asyncopation.engine.runner import BatchSize, Core, Evaluate
from asyncopation.fetch import field
from harness.catalog.models import Author, Book, Place, Restaurant
from tests.support.afetch_unit import (
    AUTHOR_ROWS,
    LockedWriter,
    Run,
    Writer,
    authors,
    books,
    deferring,
    outside_its_own_peers,
    peered,
    restaurants,
    run,
    run_on,
    saved,
)
from tests.support.engine.evaluate import CompileEnv

__all__ = ["Run", "run", "run_on"]

# -- instances --------------------------------------------------------------------------------


def untitled_books(count: int, *, alias: str = "default") -> list[Book]:
    """Peered books 1, 2, ... (by author 10), loaded from ``alias``, whose ``title`` is deferred."""
    peers = books(*(10,) * count, alias=alias)
    return deferring(peers, "title", *range(count))


def keyless_books(*author_ids: int) -> list[Book]:
    """Peered books 1, 2, ... whose ``author_id`` is deferred (the rows have ``author_ids``)."""
    return deferring(books(*author_ids), "author_id", *range(len(author_ids)))


def unnamed_restaurants(*pks: int) -> list[Restaurant]:
    """Peered restaurants ``pks`` whose ``name`` is deferred."""
    return restaurants(*pks, deferred_name=True)


def restaurants_without_parent_id(*pks: int) -> list[Restaurant]:
    """Peered restaurants whose inherited ``id`` (the parent's pk) is deferred: the parent chain
    (``place_ptr_id``) answers it."""
    return deferring(restaurants(*pks), "id", *range(len(pks)))


def emailless_authors(*pks: int, deferred: tuple[int, ...] = ()) -> list[Author]:
    """Peered authors ``pks`` whose ``email`` (the passport's ``to_field``) is deferred on the ones
    at ``deferred`` (on all when empty)."""
    peers = authors(*pks)
    return deferring(peers, "email", *(deferred or range(len(pks))))


def with_cached_parent(restaurant: Restaurant) -> Place:
    """Cache a parent on ``restaurant``'s ``place_ptr`` (the write-back of a field of an MTI child
    clears it)."""
    parent = Place(pk=restaurant.pk, name="cached parent")
    Restaurant.place_ptr.field.set_cached_value(restaurant, parent)  # ty: ignore[missing-attribute]
    return parent


def without_db(instance: Any) -> Any:
    """``instance`` with no ``_state.db`` (as built, not loaded): the router picks the alias."""
    instance._state.db = None
    return instance


def with_cached_author(book: Book) -> Author:
    """Cache an author on ``book`` without loading ``author_id`` (no I/O)."""
    author = Author(pk=99, name="cached")
    Book.author.field.set_cached_value(book, author)  # ty: ignore[missing-attribute]
    return author


def deferred_on(instances: list[Any], attname: str) -> tuple[bool, ...]:
    return tuple(attname not in instance.__dict__ for instance in instances)


def values_of(instances: list[Any], attname: str) -> tuple[Any, ...]:
    return tuple(instance.__dict__.get(attname, "<deferred>") for instance in instances)


def title_rows(*pks: int) -> list[tuple[int, str]]:
    """The ``values_list("pk", "title")`` rows of books ``pks``."""
    return [(pk, f"title-{pk}") for pk in pks]


def refreshed_book(pk: int) -> list[Book]:
    """The result of ``Book.objects.filter(pk=pk).only("title")``: what the one-path's ``get()``
    is answered with when driven by hand."""
    return [Book.from_db("default", ["id", "title"], [pk, f"title-{pk}"])]


def unsaved(instance: Any) -> Any:
    """``instance`` with its pk cleared (as before its first save)."""
    instance.pk = None
    return instance


def with_prefetched_entry(instance: Any, name: str) -> dict[str, Any]:
    """Give ``instance`` a prefetched-objects cache with an entry ``name``; the cache."""
    cache: dict[str, Any] = {name: []}
    instance._prefetched_objects_cache = cache
    return cache


# -- requests a core yields -------------------------------------------------------------------


@dataclass(frozen=True)
class Requests:
    kinds: list[str]
    batch_size: BatchSize | None
    evaluated: list[str]  # the SQL of each evaluated QuerySet

    @property
    def batch_request(self) -> tuple[str, int] | None:
        """The ``BatchSize`` request's alias and count."""
        return None if self.batch_size is None else (self.batch_size.alias, self.batch_size.count)

    @property
    def batch_field_names(self) -> list[str]:
        """The names of the fields the ``BatchSize`` request passes (``[opts.pk]``)."""
        return [] if self.batch_size is None else [f.name for f in self.batch_size.fields]


def _describe(request: Any) -> str:
    return type(request).__name__


def requests_of(core: Core[Any], answers: list[Any]) -> Requests:
    """Drive ``core`` by hand, answering its requests with ``answers`` in order."""
    kinds: list[str] = []
    batch: BatchSize | None = None
    evaluated: list[str] = []
    pending = list(answers)
    try:
        request = next(core)
        while True:
            kinds.append(_describe(request))
            if isinstance(request, BatchSize):
                batch = request
            if isinstance(request, Evaluate):
                evaluated.append(str(request.queryset.query))
            request = core.send(pending.pop(0))
    except StopIteration:
        return Requests(kinds, batch, evaluated)


def fetch_many_requests(instances: list[Any], name: str, answers: list[Any]) -> Requests:
    return requests_of(field.fetch_many_core(fetch.resolve(instances[0], name), instances), answers)


def fetch_one_requests(instance: Any, name: str, answers: list[Any]) -> Requests:
    return requests_of(field.fetch_one_core(fetch.resolve(instance, name), instance), answers)


def batch_size_of(monkeypatch: Any, size: int) -> None:
    """Make every ``BatchSize`` request answer ``size``."""
    monkeypatch.setattr(dq, "bulk_batch_size", lambda wrapper, fields, count: size)


def with_a_duplicate(peers: list[Book]) -> list[Book]:
    """``peers`` plus another instance of the first book's row in the same peers list (an id list
    with a duplicate, which ``in_bulk`` keeps)."""
    twin = saved(Book(pk=peers[0].pk, author_id=peers[0].author_id))
    del twin.__dict__["title"]
    return peered([*peers, twin])


# -- other tasks during the await -------------------------------------------------------------


async def run_while(
    env: CompileEnv,
    instance: Any,
    name: str,
    act: Callable[[], None],
    *rows: Any,
    mode: Any = AFETCH_PEERS,
    times: int = 1,
) -> Run:
    """``afetch(instance, name)``; during each of its first ``times`` statements another task runs
    ``act()`` (an assignment: no I/O)."""
    remaining = [times]

    async def during() -> None:
        if remaining[0]:
            remaining[0] -= 1
            act()

    env.default.during = during
    return await run(env, instance, name, *rows, mode=mode)


async def cancelled_during(
    env: CompileEnv, instance: Any, name: str, statement: int, *rows: Any, mode: Any = AFETCH_PEERS
) -> Run:
    """``afetch()`` cancelled while its statement number ``statement`` (from 1) is in flight; the
    statements before it are answered with ``rows`` in order."""
    for result in rows:
        env.default.queue(list(result))
    seen = [0]
    entered = asyncio.Event()

    async def during() -> None:
        seen[0] += 1
        if seen[0] == statement:
            entered.set()
            await asyncio.Event().wait()  # never set: the statement stays in flight

    env.default.during = during
    task = asyncio.ensure_future(afetch(instance, name, mode=mode))
    await entered.wait()
    task.cancel()
    await asyncio.wait([task])
    return Run(statements=list(env.default.statements), cancelled=task.cancelled())


# -- throwaway models -------------------------------------------------------------------------

_registry = Apps()


def _meta(**options: Any) -> type:
    return type("Meta", (), {"app_label": "afetch_fields", "apps": _registry, **options})


class Sheet(models.Model):
    """A `FileField`: its `FileDescriptor` (a `DeferredAttribute` with its own `__get__`) wraps the
    value in a `FieldFile`."""

    doc = models.FileField(upload_to="sheets/")
    caption = models.CharField(max_length=50)

    Meta = _meta()

    def __str__(self) -> str:
        return self.caption


class Photo(models.Model):
    """An `ImageField` with dimension fields: refused on both paths."""

    image = models.ImageField(upload_to="photos/", width_field="width", height_field="height")
    width = models.PositiveIntegerField(null=True)
    height = models.PositiveIntegerField(null=True)
    caption = models.CharField(max_length=50)

    Meta = _meta()

    def __str__(self) -> str:
        return self.caption


class FetchOneOverridingAttribute(DeferredAttribute):
    def fetch_one(self, instance: Any) -> None:
        super().fetch_one(instance)  # ty: ignore[missing-attribute] - missing from django-types


class FetchManyOverridingAttribute(DeferredAttribute):
    def fetch_many(self, instances: Any) -> None:
        super().fetch_many(instances)  # ty: ignore[missing-attribute] - missing from django-types


class ParentChainOverridingAttribute(DeferredAttribute):
    def _check_parent_chain(self, instance: Any) -> Any:
        return super()._check_parent_chain(instance)  # ty: ignore[missing-attribute] - missing from django-types


class ShoutingAttribute(DeferredAttribute):
    """Overrides `__get__` (honoured: the value is read through it) and `__set__` (honoured: the
    load writes through it)."""

    def __get__(self, instance: Any, cls: Any = None) -> Any:
        value = super().__get__(instance, cls)  # ty: ignore[missing-attribute] - missing from django-types
        return value if instance is None else value.upper()

    def __set__(self, instance: Any, value: Any) -> None:
        instance.__dict__[self.field.attname] = f"{value}!"


class OverridingKeyAttribute(ForeignKeyDeferredAttribute):
    def fetch_one(self, instance: Any) -> None:
        super().fetch_one(instance)


def _char_field(descriptor: type) -> type:
    return type(
        f"{descriptor.__name__}Field", (models.CharField,), {"descriptor_class": descriptor}
    )


class OverridingKeyForeignKey(models.ForeignKey):
    descriptor_class = OverridingKeyAttribute


class PrefetchingManager(models.Manager):
    """A base manager whose QuerySets have their own prefetch_related lookup."""

    def get_queryset(self) -> Any:
        return super().get_queryset().prefetch_related("sketches")


class Pad(models.Model):
    """Fields whose descriptors override what the port replaces, or `__get__` / `__set__`."""

    one = _char_field(FetchOneOverridingAttribute)(max_length=10)
    many = _char_field(FetchManyOverridingAttribute)(max_length=10)
    chain = _char_field(ParentChainOverridingAttribute)(max_length=10)
    shout = _char_field(ShoutingAttribute)(max_length=10)
    writer = OverridingKeyForeignKey(Writer, on_delete=models.CASCADE, related_name="+")

    Meta = _meta()

    def __str__(self) -> str:
        return f"pad {self.pk}"


class Sketchbook(models.Model):
    title = models.CharField(max_length=50)

    objects = PrefetchingManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return self.title


class Sketch(models.Model):
    book = models.ForeignKey(Sketchbook, on_delete=models.CASCADE, related_name="sketches")

    Meta = _meta()

    def __str__(self) -> str:
        return f"sketch {self.pk}"


class FirstParent(models.Model):
    first_id = models.AutoField(primary_key=True)

    Meta = _meta()

    def __str__(self) -> str:
        return f"first {self.pk}"


class SecondParent(models.Model):
    second_id = models.AutoField(primary_key=True)
    label = models.CharField(max_length=20)

    Meta = _meta()

    def __str__(self) -> str:
        return self.label


class TwoParents(FirstParent, SecondParent):
    """Multiple inheritance: the pk is the link to `FirstParent`; the link to `SecondParent`
    (`secondparent_ptr`) is another field, which `only()` can defer."""

    Meta = _meta()


class Owner(models.Model):
    name = models.CharField(max_length=20)

    Meta = _meta()

    def __str__(self) -> str:
        return self.name


class SelectingManager(models.Manager):
    """A base manager whose QuerySets follow `owner` (`select_related`)."""

    def get_queryset(self) -> Any:
        return super().get_queryset().select_related("owner")


class Ledger(models.Model):
    """`refresh_from_db(fields=["owner_id"])` gets the owner cached on its temporary instance (the
    base manager's `select_related`), which the write-back copies."""

    owner = models.ForeignKey(Owner, on_delete=models.CASCADE, related_name="+")
    note = models.CharField(max_length=20)

    objects = SelectingManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return self.note


class Fussy(models.Model):
    """A `from_db()` that reads another field: deferred on `refresh_from_db`'s instance."""

    note = models.CharField(max_length=20)
    extra = models.CharField(max_length=20)

    Meta = _meta()

    def __str__(self) -> str:
        return self.note

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any, **kwargs: Any) -> Any:
        instance = super().from_db(db, field_names, values, **kwargs)
        instance.extra  # noqa: B018 - user code reading another field
        return instance


def ledger_without_owner_id() -> Ledger:
    return deferring([saved(Ledger(pk=1, owner_id=7, note="n"))], "owner_id", 0)[0]


def fussy_without_note() -> Fussy:
    return deferring([saved(Fussy(pk=1, note="n", extra="e"))], "note", 0)[0]


def mode_and_peers(obj: Any) -> tuple[str, int]:
    """The fetch mode of ``obj`` and the length of its peers list."""
    return type(obj._state.fetch_mode).__name__, len(obj._state.peers)


def two_parents_without_second_link() -> TwoParents:
    """A `TwoParents` whose second parent's pk (``second_id``) and the link to it are deferred:
    ``second_id`` is answered by the parent chain once the link is loaded."""
    child = saved(TwoParents(first_id=3, firstparent_ptr_id=3, secondparent_ptr_id=8, second_id=8))
    del child.__dict__["second_id"]
    del child.__dict__["secondparent_ptr_id"]
    return child


def sheets(*pks: int) -> list[Sheet]:
    """Peered sheets whose ``doc`` is deferred."""
    peers = peered([saved(Sheet(pk=pk, doc=f"sheets/{pk}.txt", caption=f"s{pk}")) for pk in pks])
    return deferring(peers, "doc", *range(len(pks)))


def loaded_sheet() -> Sheet:
    return saved(Sheet(pk=1, doc="sheets/1.txt", caption="s1"))


def loaded_photo() -> Photo:
    return saved(Photo(pk=1, image="p1.png", width=1, height=1, caption="p1"))


def photos(count: int) -> list[Photo]:
    peers = peered(
        [
            # dimensions given: `post_init` would otherwise open the image file to measure it
            saved(Photo(pk=pk, image=f"p{pk}.png", width=1, height=1, caption=f"p{pk}"))
            for pk in range(1, count + 1)
        ]
    )
    return deferring(peers, "image", *range(count))


def pads(count: int, *deferred: str) -> list[Pad]:
    """Peered pads with ``deferred`` attnames deferred on each."""
    peers = peered(
        [
            saved(Pad(pk=pk, one="a", many="b", chain="c", shout="d", writer_id=7))
            for pk in range(1, count + 1)
        ]
    )
    for attname in deferred:
        deferring(peers, attname, *range(count))
    return peers


def locked_writers(count: int) -> list[Any]:
    """Peered `LockedWriter`s (a base manager that selects for update) whose name is deferred."""
    peers = peered([saved(LockedWriter(pk=pk, name=f"w{pk}")) for pk in range(7, 7 + count)])
    return deferring(peers, "name", *range(count))


def sketchbooks(count: int) -> list[Sketchbook]:
    """Peered sketchbooks (a base manager with its own prefetch lookup) whose title is deferred."""
    peers = peered([saved(Sketchbook(pk=pk, title=f"b{pk}")) for pk in range(1, count + 1)])
    return deferring(peers, "title", *range(count))


def is_field_file(value: Any) -> bool:
    from django.db.models.fields.files import FieldFile

    return isinstance(value, FieldFile)


def outside_its_own_peers_with_email_deferred() -> tuple[Author, list[Author]]:
    """Author 10, whose email is deferred and whose peers list holds only authors 11 and 12 (their
    emails loaded): Django never reads its email (``get_prefetch_querysets`` reads the others')."""
    peers = emailless_authors(10, 11, 12, deferred=(0,))
    return outside_its_own_peers(peers), peers


def author_rows(*pks: int) -> list[tuple[Any, ...]]:
    return [AUTHOR_ROWS[pk] for pk in pks]
