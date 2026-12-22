"""`afetch()` of deferred fields and the nested attname loads over recording drivers (ADR-0010
Decisions 2, 4 and 8; no database): the requests of both field paths, the batches, cancellation,
values another task writes and pks it changes during the await, the refusals, the descriptor
subclasses Django ships (`FileDescriptor`) and the ones the port refuses."""

from __future__ import annotations

import asyncio
import warnings
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from django.apps.registry import Apps
from django.db import models
from django.db.models import signals
from django.db.models.fields.related_descriptors import ForeignKeyDeferredAttribute  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.query_utils import DeferredAttribute
from django.utils.deprecation import RemovedInDjango2028Warning  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation import AFETCH_PEERS, afetch, aq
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
    entered_or_failed,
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
    act: Callable[[], object],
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


async def run_at(
    env: CompileEnv,
    instance: Any,
    name: str,
    statement: int,
    act: Callable[[], object],
    *rows: Any,
    mode: Any = AFETCH_PEERS,
) -> Run:
    """``afetch(instance, name)``; during its statement number ``statement`` (from 1) another task
    runs ``act()`` (an assignment: no I/O). Fails when the load never reaches that statement."""
    seen = [0]

    async def during() -> None:
        seen[0] += 1
        if seen[0] == statement:
            act()

    env.default.during = during
    outcome = await run(env, instance, name, *rows, mode=mode)
    if seen[0] < statement:
        raise AssertionError(f"afetch() ended before statement {statement}: {outcome!r}")
    return outcome


def _outcome_of_read(read: Callable[[], Any]) -> str:
    try:
        return str(read())
    except Exception as exc:
        return type(exc).__name__


async def read_during(
    env: CompileEnv,
    instance: Any,
    name: str,
    statement: int,
    read: Callable[[], Any],
    *rows: Any,
    mode: Any = AFETCH_PEERS,
) -> tuple[Run, str]:
    """``afetch(instance, name)``; during its statement number ``statement`` another task runs
    ``read()`` (plain attribute access). The run, and what the read returned (``str``) or raised
    (the exception's type name)."""
    seen: list[str] = []
    outcome = await run_at(
        env,
        instance,
        name,
        statement,
        lambda: seen.append(_outcome_of_read(read)),
        *rows,
        mode=mode,
    )
    return outcome, seen[0]


async def with_a_second_call(
    env: CompileEnv, instance: Any, name: str, *rows: Any, mode: Any = AFETCH_PEERS
) -> tuple[Run, Any]:
    """``afetch(instance, name)`` (A); during its second statement another task starts the same
    ``afetch`` (B), and A's statement waits until B's own statement is in flight. A's run and B's
    value."""
    for result in rows:
        env.default.queue(list(result))
    seen = [0]
    in_flight = asyncio.Event()
    second: list[asyncio.Future[Any]] = []

    async def during() -> None:
        seen[0] += 1
        if seen[0] == 2:
            other = asyncio.ensure_future(afetch(instance, name, mode=mode))
            second.append(other)
            await entered_or_failed(
                [other], in_flight.wait(), "the second afetch() ran no statement"
            )
        if seen[0] == 3:
            in_flight.set()

    env.default.during = during
    first = await run(env, instance, name, mode=mode)
    if isinstance(first.error, AssertionError):  # the helper's own failure, raised in A's statement
        raise first.error
    if not second:
        raise AssertionError(f"afetch() ended before its second statement: {first!r}")
    return first, await second[0]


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
    await entered_or_failed([task], entered.wait(), f"afetch() ended before statement {statement}")
    task.cancel()
    await asyncio.wait([task])
    return Run(statements=list(env.default.statements), cancelled=task.cancelled())


def forget(instance: Any, attname: str) -> None:
    """Defer ``attname`` on ``instance`` again (``del instance.<attname>`` of a plain field)."""
    del instance.__dict__[attname]


def snapshot(instances: list[Any], attname: str) -> tuple[Any, ...]:
    """What a load could change on each instance: whether ``attname`` is loaded, the alias and the
    relation caches."""
    return tuple(
        (
            attname in instance.__dict__,
            instance._state.db,
            tuple(sorted((name, id(obj)) for name, obj in instance._state.fields_cache.items())),
        )
        for instance in instances
    )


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


class WidthPhoto(models.Model):
    """An `ImageField` with a `width_field` only: refused."""

    image = models.ImageField(upload_to="photos/", width_field="width")
    width = models.PositiveIntegerField(null=True)

    Meta = _meta()

    def __str__(self) -> str:
        return self.image.name


class HeightPhoto(models.Model):
    """An `ImageField` with a `height_field` only: refused."""

    image = models.ImageField(upload_to="photos/", height_field="height")
    height = models.PositiveIntegerField(null=True)

    Meta = _meta()

    def __str__(self) -> str:
        return self.image.name


class PlainPhoto(models.Model):
    """An `ImageField` without dimension fields: no `post_init` handler, loaded as a `FileField`."""

    image = models.ImageField(upload_to="photos/")

    Meta = _meta()

    def __str__(self) -> str:
        return self.image.name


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


class PlainKeyAttribute:
    """A key attname descriptor that is no `DeferredAttribute`: it reads and writes `__dict__`."""

    def __init__(self, field: Any) -> None:
        self.field = field

    def __get__(self, instance: Any, cls: Any = None) -> Any:
        return self if instance is None else instance.__dict__[self.field.attname]

    def __set__(self, instance: Any, value: Any) -> None:
        instance.__dict__[self.field.attname] = value


class PlainKeyForeignKey(models.ForeignKey):
    descriptor_class = PlainKeyAttribute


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
    memo_writer = PlainKeyForeignKey(Writer, on_delete=models.CASCADE, related_name="+")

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


class Doodle(models.Model):
    """A foreign key to a model whose base manager has its own prefetch lookup."""

    book = models.ForeignKey(Sketchbook, on_delete=models.CASCADE, related_name="+")

    Meta = _meta()

    def __str__(self) -> str:
        return f"doodle {self.pk}"


class PublishedManager(models.Manager):
    """A default manager that hides rows; it is not the base manager."""

    def get_queryset(self) -> Any:
        return super().get_queryset().filter(published=True)


class Article(models.Model):
    """The default manager hides unpublished rows, the base manager is Django's plain one."""

    title = models.CharField(max_length=20)
    published = models.BooleanField(default=False)

    objects = PublishedManager()

    Meta = _meta()

    def __str__(self) -> str:
        return self.title


def untitled_articles(*pks: int) -> list[Article]:
    """Peers whose ``title`` is deferred."""
    peers = peered([saved(Article(pk=pk, title=f"article-{pk}")) for pk in pks])
    return deferring(peers, "title", *range(len(pks)))


class PrefetchingCoverManager(models.Manager):
    """A base manager whose QuerySets have their own prefetch_related lookup."""

    def get_queryset(self) -> Any:
        return super().get_queryset().prefetch_related("book")


class Cover(models.Model):
    """The reverse one-to-one `sketchbook.cover` goes through this base manager."""

    book = models.OneToOneField(Sketchbook, on_delete=models.CASCADE, related_name="cover")

    objects = PrefetchingCoverManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return f"cover {self.pk}"


class PrefetchedPlace(models.Model):
    name = models.CharField(max_length=20)

    objects = PrefetchingManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return self.name


class PrefetchedShop(PrefetchedPlace):
    """An MTI child of a parent whose base manager has its own prefetch lookup."""

    Meta = _meta()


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


class RSecond(models.Model):
    """A parent whose pk is a one-to-one to `Owner`: a child reads `owner_id` through its parent
    chain (the link to this parent)."""

    owner = models.OneToOneField(
        Owner, primary_key=True, on_delete=models.CASCADE, related_name="+"
    )

    Meta = _meta()

    def __str__(self) -> str:
        return f"rsecond {self.pk}"


class RBoth(FirstParent, RSecond):
    """`owner_id` (the second parent's pk) is answered by the parent chain from `rsecond_ptr_id`."""

    Meta = _meta()


class RLinked(FirstParent, RSecond):
    """`owner_obj`, a non-concrete `ForeignObject` over the inherited `owner_id`: the link's
    write-back processes its cache (a non-concrete field is never deferred), and a `post_init`
    handler caches an owner on `refresh_from_db`'s instance, which that write-back copies."""

    owner_obj = models.ForeignObject(
        Owner,
        on_delete=models.DO_NOTHING,
        from_fields=["owner"],
        to_fields=["id"],
        related_name="+",
    )
    owner_or_none = models.ForeignObject(
        Owner,
        on_delete=models.DO_NOTHING,
        from_fields=["owner"],
        to_fields=["id"],
        related_name="+",
        null=True,
    )

    Meta = _meta()


def _cache_handler_copy(sender: Any, instance: Any, **kwargs: Any) -> None:
    if "first_id" not in instance.__dict__:  # `refresh_from_db`'s instance, not a test's own
        field: Any = RLinked._meta.get_field("owner_obj")
        field.set_cached_value(instance, Owner(pk=7, name="handler copy"))


signals.post_init.connect(_cache_handler_copy, sender=RLinked)


class Pair(models.Model):
    x = models.IntegerField()
    y = models.IntegerField()

    Meta = _meta(unique_together=[("x", "y")])

    def __str__(self) -> str:
        return f"pair {self.pk}"


class Coupled(models.Model):
    """A `ForeignObject` over two key columns, both deferrable: two nested key loads."""

    px = models.IntegerField()
    py = models.IntegerField()
    pair = models.ForeignObject(
        Pair,
        on_delete=models.DO_NOTHING,
        from_fields=["px", "py"],
        to_fields=["x", "y"],
        related_name="+",
    )

    Meta = _meta()

    def __str__(self) -> str:
        return f"coupled {self.pk}"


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


class Card(models.Model):
    note = models.CharField(max_length=20)

    Meta = _meta()

    def __str__(self) -> str:
        return self.note


class SelectingCardManager(models.Manager):
    """A base manager whose QuerySets follow `card` (`select_related`)."""

    def get_queryset(self) -> Any:
        return super().get_queryset().select_related("card")


class Holder(models.Model):
    """A one-to-one whose base manager follows it: `refresh_from_db(fields=["card_id"])` caches a
    card on its temporary instance (pointing back at that instance), which the write-back copies."""

    card = models.OneToOneField(Card, on_delete=models.CASCADE, related_name="holder")
    label = models.CharField(max_length=20)

    objects = SelectingCardManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return self.label


class SelectingWriterManager(models.Manager):
    """A base manager whose QuerySets follow `writer` (`select_related`)."""

    def get_queryset(self) -> Any:
        return super().get_queryset().select_related("writer")


class LockedLedger(models.Model):
    """`refresh_from_db(fields=["writer_id"])` copies the writer; the writer's own base manager
    selects for update, so the relation's query is refused after the key's."""

    writer = models.ForeignKey(LockedWriter, on_delete=models.CASCADE, related_name="+")

    objects = SelectingWriterManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return f"locked ledger {self.pk}"


class OptionalLedger(models.Model):
    """A nullable foreign key whose base manager follows it: a null key's reload caches None."""

    owner = models.ForeignKey(Owner, null=True, on_delete=models.CASCADE, related_name="+")

    objects = SelectingManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return f"optional ledger {self.pk}"


class Badge(models.Model):
    """A unique field read through a descriptor that is no `DeferredAttribute`: the `to_field` of
    `BadgeHolder.badge`."""

    code = _char_field(PlainKeyAttribute)(max_length=10, unique=True)

    Meta = _meta()

    def __str__(self) -> str:
        return f"badge {self.pk}"


class BadgeHolder(models.Model):
    badge = models.OneToOneField(
        Badge, to_field="code", on_delete=models.CASCADE, related_name="holder"
    )

    Meta = _meta()

    def __str__(self) -> str:
        return f"badge holder {self.pk}"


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
        _record(instance)
        instance.extra  # noqa: B018 - user code reading another field
        return instance


# The fetch mode user code saw while an instance was built, in order (`seen_while`).
_SEEN: list[str] = []


def _record(instance: Any) -> None:
    _SEEN.append(type(instance._state.fetch_mode).__name__)


class Watched(models.Model):
    """A `post_init` handler reads `extra` (deferred on `refresh_from_db`'s instance)."""

    note = models.CharField(max_length=20)
    extra = models.CharField(max_length=20)

    Meta = _meta()

    def __str__(self) -> str:
        return self.note


def _read_extra(sender: Any, instance: Any, **kwargs: Any) -> None:
    _record(instance)
    instance.extra  # noqa: B018 - user code reading another field


class Curious(models.Model):
    """An `__init__` override that reads `extra` once constructed."""

    note = models.CharField(max_length=20)
    extra = models.CharField(max_length=20)

    Meta = _meta()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        _record(self)
        self.extra  # noqa: B018 - user code reading another field

    def __str__(self) -> str:
        return self.note


class Follower(models.Model):
    """A `post_init` handler that follows `owner` on a partly loaded instance (`note` deferred)."""

    note = models.CharField(max_length=20)
    owner = models.ForeignKey(Owner, on_delete=models.CASCADE, related_name="+")

    Meta = _meta()

    def __str__(self) -> str:
        return self.note


def _follow_owner(sender: Any, instance: Any, **kwargs: Any) -> None:
    if "note" not in instance.__dict__:  # the reloaded instance, not a test's own construction
        _record(instance)
        instance.owner  # noqa: B018 - user code reading an unloaded relation


class OldFussy(models.Model):
    """A deprecated `from_db()` (no `fetch_mode`) that reads `extra` in its body."""

    note = models.CharField(max_length=20)
    extra = models.CharField(max_length=20)

    Meta = _meta()

    def __str__(self) -> str:
        return self.note

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any) -> Any:  # no fetch_mode: deprecated
        instance = super().from_db(db, field_names, values)
        _record(instance)
        instance.extra  # noqa: B018 - user code reading another field
        return instance


signals.post_init.connect(_read_extra, sender=Watched)
signals.post_init.connect(_follow_owner, sender=Follower)


def without_note(model: type, **values: Any) -> Any:
    """A saved ``model`` instance, its own only live peer, whose ``note`` is deferred."""
    return deferring(peered([saved(model(pk=1, note="n", **values))]), "note", 0)[0]


async def seen_while(load: Awaitable[Run]) -> tuple[Run, list[str]]:
    """``load``'s run and the fetch modes user code saw while it built instances. On a database
    Django's sync path that a ``FetchOne`` read takes raises ``SynchronousOnlyOperation`` on the
    event loop (the integration tests); the unit settings stop it earlier, at the fake engine."""
    _SEEN.clear()
    with warnings.catch_warnings():  # a `from_db()` without `fetch_mode` is deprecated
        warnings.simplefilter("ignore", RemovedInDjango2028Warning)
        outcome = await load
    return outcome, list(_SEEN)


async def evaluated(env: CompileEnv, queryset: Any, *rows: Any) -> Run:
    """``await aq(queryset).alist()``; each of ``rows`` answers one statement."""
    for result in rows:
        env.default.queue(list(result))
    try:
        value = await aq(queryset).alist()
    except Exception as exc:
        return Run(error=exc, statements=list(env.default.statements))
    return Run(value=value, statements=list(env.default.statements))


def ledger_without_owner_id() -> Ledger:
    """A ledger, its own only live peer, whose ``owner_id`` is deferred."""
    return deferring(peered([saved(Ledger(pk=1, owner_id=7, note="n"))]), "owner_id", 0)[0]


def holder_without_card_id() -> Holder:
    """A holder, its own only live peer, whose ``card_id`` is deferred."""
    return deferring(peered([saved(Holder(pk=1, card_id=5, label="h"))]), "card_id", 0)[0]


def optional_ledger_without_owner_id() -> OptionalLedger:
    """An optional ledger, its own only live peer, whose null ``owner_id`` is deferred."""
    return deferring(peered([saved(OptionalLedger(pk=1, owner_id=None))]), "owner_id", 0)[0]


def ledgers_without_owner_id(count: int) -> list[Ledger]:
    """Peered ledgers of owner 7 whose ``owner_id`` is deferred."""
    peers = peered([saved(Ledger(pk=pk, owner_id=7, note="n")) for pk in range(1, count + 1)])
    return deferring(peers, "owner_id", *range(count))


def badges_without_code(count: int) -> list[Badge]:
    peers = peered([saved(Badge(pk=pk, code=f"b{pk}")) for pk in range(1, count + 1)])
    return deferring(peers, "code", *range(count))


def locked_ledger_without_writer_id() -> LockedLedger:
    return deferring(peered([saved(LockedLedger(pk=1, writer_id=7))]), "writer_id", 0)[0]


def coupled_without_keys(count: int) -> list[Coupled]:
    """Peered `Coupled`s 1, 2, ... of pairs (5, 6), (5, 7), ..., both key columns deferred."""
    peers = peered([saved(Coupled(pk=pk, px=5, py=5 + pk)) for pk in range(1, count + 1)])
    deferring(peers, "px", *range(count))
    return deferring(peers, "py", *range(count))


def reloaded_coupled(**loaded: Any) -> Coupled:
    """The instance `refresh_from_db(fields=[...])` builds for `Coupled` 1 with ``loaded``."""
    values = {"id": 1, **loaded}
    return Coupled.from_db("default", list(values), list(values.values()))


def field_write_back(instance: Any, name: str, reloaded: Any) -> Any:
    """The `WriteBack` of the field one-path core of ``name``, its `get()` answered with
    ``reloaded`` (driven by hand, no database)."""
    core = field.fetch_one_core(fetch.resolve(instance, name), instance)
    next(core)
    try:
        core.send([reloaded])
    except StopIteration as done:
        return done.value
    raise AssertionError("the core asked for more than one request")


def covers(write_back: Any, model: Any, name: str) -> bool:
    return write_back.covers(model._meta.get_field(name))


def rlinked_from_db(**loaded: Any) -> RLinked:
    """An `RLinked` built by `from_db` as `only("rsecond_ptr_id")` builds it, plus ``loaded``."""
    values = {"firstparent_ptr_id": 3, "rsecond_ptr_id": 7, **loaded}
    return RLinked.from_db("default", list(values), list(values.values()))


def handler_copy_of(instance: RLinked) -> str:
    """The name of the owner the `post_init` handler cached as `owner_obj`, or ``"<missing>"``."""
    fields_cache: Any = instance._state.fields_cache
    owner = fields_cache.get("owner_obj")
    return "<missing>" if owner is None else owner.name


def rboth_without_owner_id(model: Any = None) -> Any:
    """An `RBoth` (or ``model``, another child of `FirstParent` and `RSecond`), its own only live
    peer, whose `owner_id` and link to `RSecond` are deferred: its `owner` key is loaded through
    the parent chain, by the link's load."""
    return rboths_without_owner_id(1, model)[0]


def rboths_without_owner_id(count: int, model: Any = None) -> list[Any]:
    """Peered `RBoth`s 3, 4, ... of owners 7, 8, ..., `owner_id` and the link deferred."""
    model = model or RBoth
    peers = peered(
        [
            saved(model(first_id=pk, firstparent_ptr_id=pk, rsecond_ptr_id=pk + 4, owner_id=pk + 4))
            for pk in range(3, 3 + count)
        ]
    )
    for child in peers:
        forget(child, "owner_id")
        forget(child, "rsecond_ptr_id")
    return peers


def failing_restore(monkeypatch: Any) -> None:
    """Make putting the key write-back's copy back raise (a user descriptor or ``__eq__`` failing
    during the key comparison)."""

    def restore(*args: Any) -> None:
        raise RuntimeError("restore failed")

    monkeypatch.setattr(fetch, "restore_copy", restore)


class RestoreAborted(BaseException):
    """Not an `Exception`: what a restore raising, say, `KeyboardInterrupt` looks like."""


def aborting_restore(monkeypatch: Any) -> None:
    """Make putting the key write-back's copy back raise a `BaseException`."""

    def restore(*args: Any) -> None:
        raise RestoreAborted

    monkeypatch.setattr(fetch, "restore_copy", restore)


def second_calls_end_at_once(monkeypatch: Any) -> None:
    """Make the second call of `with_a_second_call` end without a statement (a stub). Only that
    call goes through this module's `afetch`: the first runs through `afetch_unit.run`."""
    import tests.support.afetch_fields as module

    async def stub(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(module, "afetch", stub)


def notes_of(outcome: Run) -> list[str]:
    return list(getattr(outcome.error, "__notes__", []))


def cache_relation(instance: Any, name: str, obj: Any) -> None:
    """Cache ``obj`` as ``instance.<name>`` without touching the key (no I/O)."""
    type(instance)._meta.get_field(name).set_cached_value(instance, obj)


def uncache_relation(instance: Any, name: str) -> None:
    type(instance)._meta.get_field(name).delete_cached_value(instance)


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


def image_peers(model: Any, count: int) -> list[Any]:
    """Two or more peered ``model`` instances whose ``image`` is deferred (dimensions given, so
    `post_init` never opens the file)."""
    dimensions = {f.name: 1 for f in model._meta.fields if f.name in ("width", "height")}
    peers = peered(
        [saved(model(pk=pk, image=f"p{pk}.png", **dimensions)) for pk in range(1, count + 1)]
    )
    return deferring(peers, "image", *range(count))


def pads(count: int, *deferred: str) -> list[Pad]:
    """Peered pads with ``deferred`` attnames deferred on each."""
    peers = peered(
        [
            saved(
                Pad(pk=pk, one="a", many="b", chain="c", shout="d", writer_id=7, memo_writer_id=7)
            )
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


# What refuses a base manager with its own prefetch lookups (Decision 6, until #17): the
# single-level prefetch core on the many-path, `alist()`'s evaluation on the one-path's `get()`.
MANY_PATH_PREFETCH_REFUSAL = (
    "asyncopation cannot prefetch through a manager whose QuerySet has its own prefetch_related"
    " lookups yet (issue #17)"
)
ONE_PATH_PREFETCH_REFUSAL = "prefetch_related evaluation is not implemented yet (Phase 4)"


def prefetching_peers(kind: str, count: int) -> tuple[list[Any], str]:
    """``through_a_prefetching_manager``'s instances as a list (kept alive: live peers)."""
    if kind == "forward":
        return doodles(count), "book"
    return peered([saved(Sketchbook(pk=pk, title=f"b{pk}")) for pk in range(1, count + 1)]), "cover"


def prefetched_shop() -> PrefetchedShop:
    return saved(PrefetchedShop(pk=1, prefetchedplace_ptr_id=1, name="shop"))


def doodles(count: int, *deferred: int) -> list[Doodle]:
    """Peered doodles of sketchbook 1, with ``book_id`` deferred on the ones at ``deferred``."""
    peers = peered([saved(Doodle(pk=pk, book_id=1)) for pk in range(1, count + 1)])
    return deferring(peers, "book_id", *deferred) if deferred else peers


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
