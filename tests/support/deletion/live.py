"""``aq(qs).adelete()`` beside Django's ``qs.delete()`` on the live test database (ADR-0013
Validation, differential).

Django's side runs first, in a worker thread, inside ``transaction.atomic()`` that is rolled back
once the result, the rows and the signals were recorded, so the committed seed is untouched for
our side. Our side then runs either in autocommit (``mode="autocommit"``, committed; rows read
back through the sync ORM; ``writable_db`` re-seeds after the test) or inside an ``async_atomic``
block that is rolled back after reading the rows through our own connection
(``mode="in-block"``; nothing is committed, so it can run many times in one test, as the
Hypothesis property does). Both sides compare:

- the result ``(total, [(label, count), ...])`` (the dict's order is Django's too);
- every row of every on_delete coverage table (``values_list()`` in pk order);
- the error: type, message and the protected / restricted objects as ``(label, pk)``;
- the model signals when receivers are connected (``receivers=True``: which signal, sender,
  instance and its pk at the call, ``using``, and ``origin`` as type, model and where clause);
- the pk of every instance ``pre_delete`` saw, after the delete returned (``None``);
- the statements, one by one by verb and table (``statement_shape``; in ``in-block`` mode both
  sides run inside a block, so neither sends BEGIN / COMMIT; ``autocommit_counts`` compares a
  committed run with its BEGIN / COMMIT).

``receivers`` is ``False`` (none), ``True`` (every sender) or a ``Receivers`` (some senders only,
and senders whose receivers the first hub ``pre_delete`` connects). ``around`` is a context manager
factory entered around the delete call itself on both sides (not around reading the rows).

Connected receivers change what is collected (no fast delete, no deferred fields), so
``receivers`` is a case dimension of its own. Every function only observes and returns an
outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import re
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from typing import Any, cast

import pytest
from django.apps import apps
from django.db import transaction
from django.db.models import (
    FETCH_RAISE,  # ty: ignore[missing-module-member] - missing from django-types
    Model,
    QuerySet,
    signals,
)

from harness.catalog.models import (
    Album,
    Artist,
    Author,
    AuthorProfile,
    Book,
    BookEdition,
    Category,
    Comment,
    DbChild,
    DbGrandchild,
    DbHub,
    DbNullable,
    Fallback,
    Guard,
    GuardNote,
    Hub,
    Kiosk,
    Loose,
    Market,
    Order,
    Passport,
    Place,
    Restaurant,
    Review,
    Rim,
    Song,
    SongNote,
    Spoke,
    Tag,
    Venue,
)
from tests.support.capture.counts import fresh_capture
from tests.support.deletion.store import where_shape
from tests.support.hooks.events import Recorder
from tests.support.seeded import in_sync
from tests.support.transaction.live_sql import (
    baseline_snapshot,
    django_controls,
    observed_controls,
    settled_snapshot,
)

ALIAS = "default"

# -- cases ---------------------------------------------------------------------------------------
CASES: dict[str, Callable[[], QuerySet[Any]]] = {
    "hub-2": lambda: Hub.objects.filter(name="hub-2"),
    "hub-3-loose-dangles": lambda: Hub.objects.filter(name="hub-3"),
    "hub-4": lambda: Hub.objects.filter(name="hub-4"),
    "hub-5-past-a-chunk": lambda: Hub.objects.filter(name="hub-5"),
    "hubs-2-to-5": lambda: Hub.objects.filter(name__in=["hub-2", "hub-3", "hub-4", "hub-5"]),
    "hub-0-protected": lambda: Hub.objects.filter(name="hub-0"),
    "hubs-0-to-2-protected": lambda: Hub.objects.filter(name__in=["hub-0", "hub-1", "hub-2"]),
    "spokes-of-hub-5": lambda: Spoke.objects.filter(hub__name="hub-5"),
    "spoke-without-hub": lambda: Spoke.objects.filter(hub__isnull=True),
    "rims": lambda: Rim.objects.all(),
    "guards": lambda: Guard.objects.all(),
    "fallbacks": lambda: Fallback.objects.all(),
    "loose": lambda: Loose.objects.all(),
    "artist-0-restricted": lambda: Artist.objects.filter(name="artist-0"),
    "artist-1": lambda: Artist.objects.filter(name="artist-1"),
    "artist-2-diamond": lambda: Artist.objects.filter(name="artist-2"),
    "all-artists": lambda: Artist.objects.all(),
    "album-0-restricted": lambda: Album.objects.filter(title="album-0"),
    "songs": lambda: Song.objects.all(),
    "db-hub-0": lambda: DbHub.objects.filter(name="db-hub-0"),
    "db-hubs": lambda: DbHub.objects.filter(name__startswith="db-hub-"),
    "venue-plain": lambda: Venue.objects.filter(name="venue-plain"),
    "venue-of-a-kiosk": lambda: Venue.objects.filter(name="kiosk-0"),
    "no-match": lambda: Hub.objects.filter(name="nothing"),
    "empty": lambda: Hub.objects.filter(pk__in=[]),
    "prefetch-related": lambda: Hub.objects.filter(name="hub-4").prefetch_related("spokes"),
    # auto-created models: the M2M through rows go with the tag, and get no signal
    "tag-0": lambda: Tag.objects.filter(name="tag-0"),
    # a self-referential nullable CASCADE, and a row collected twice (a root and its child)
    "category-root-0": lambda: Category.objects.filter(name="root-0"),
    "categories-collected-twice": lambda: Category.objects.filter(name__in=["root-0", "child-0-0"]),
    # the QuerySet.delete preamble: what it switches off and what it clears
    "select-for-update": lambda: Hub.objects.select_for_update().filter(name="hub-4"),
    "select-related-ordered": lambda: (
        Spoke.objects.select_related("hub").order_by("-position").filter(hub__name="hub-2")
    ),
    "rims-through-a-join": lambda: Rim.objects.filter(spoke__hub__name="hub-2"),
    "only-pk": lambda: Hub.objects.only("pk").filter(name="hub-2"),
    "defer-name": lambda: Hub.objects.defer("name").filter(name="hub-4"),
    # multi-table inheritance: a child collects its parent rows (ADR-0013 Decision 9)
    "kiosks": lambda: Kiosk.objects.all(),
    "kiosks-only-pk": lambda: Kiosk.objects.only("pk"),
    "restaurants": lambda: Restaurant.objects.all(),
    "places-of-restaurants": lambda: Place.objects.filter(name__in=["place-1", "place-3"]),
    "market-of-kiosks": lambda: Market.objects.filter(name="market-0"),
    # generic relations (ADR-0013 Decision 9): the comments go with their target
    "book-with-comments": lambda: Book.objects.filter(title="book-0"),
    "authors-with-everything": lambda: Author.objects.filter(name__in=["author-1", "author-2"]),
}
"""QuerySets deleted through both paths (names, never pks: the seed's pks change on re-seed)."""


@dataclass(frozen=True)
class Instance:
    """One instance read with the sync ORM, for ``obj.delete(**options)`` beside
    ``adelete(obj, **options)``."""

    obj: Model
    options: dict[str, Any] = field(default_factory=dict)


INSTANCE_CASES: dict[str, Callable[[], Instance]] = {
    "hub": lambda: Instance(Hub.objects.get(name="hub-2")),
    "hub-protected": lambda: Instance(Hub.objects.get(name="hub-0")),
    "artist-restricted": lambda: Instance(Artist.objects.get(name="artist-0")),
    "rim-fast": lambda: Instance(cast(Any, Rim.objects.order_by("pk").first())),
    "using": lambda: Instance(Hub.objects.get(name="hub-4"), {"using": ALIAS}),
    "book-with-comments": lambda: Instance(Book.objects.get(title="book-0")),
    "author": lambda: Instance(Author.objects.get(name="author-1")),
    # its passport refers to `email`, which the instance defers
    "author-deferring-a-target": lambda: Instance(Author.objects.only("name").get(name="author-1")),
    "restaurant": lambda: Instance(Restaurant.objects.get(name="place-1")),
    "restaurant-deferring-its-parent": lambda: Instance(
        Restaurant.objects.only("seats").get(name="place-1")
    ),
    "restaurant-with-its-parent-cached": lambda: Instance(
        Restaurant.objects.select_related("place_ptr").get(name="place-1")
    ),
    "restaurant-keep-parents": lambda: Instance(
        Restaurant.objects.get(name="place-1"), {"keep_parents": True}
    ),
    "kiosk-keep-parents": lambda: Instance(
        Kiosk.objects.get(name="kiosk-0"), {"keep_parents": True}
    ),
    "place-of-a-restaurant": lambda: Instance(Place.objects.get(name="place-1")),
}
"""Instances deleted through both paths."""


def child_in_fetch_raise() -> Instance:
    """A multi-table child whose fetch mode refuses the lazy load of its parent object."""
    return Instance(Restaurant.objects.fetch_mode(FETCH_RAISE).get(name="place-1"))  # ty: ignore[missing-attribute] - missing from django-types


INSTANCE_CASE_NAMES = sorted(INSTANCE_CASES)
INSTANCE_ERRORS = ["artist-restricted", "hub-protected"]

CASE_NAMES = sorted(CASES)
ERRORS = ["album-0-restricted", "artist-0-restricted", "hub-0-protected", "hubs-0-to-2-protected"]
CHANGING = sorted(set(CASES) - set(ERRORS) - {"no-match", "empty"})
"""The cases whose delete changes rows (guards against a vacuous comparison)."""
COUNTED = sorted(set(CASE_NAMES) - {"prefetch-related", "kiosks-only-pk"})
"""Cases whose statement counts match Django's: ``prefetch_related`` lookups are dropped from the
delete query on purpose and its deferred fields are loaded (ADR-0013 Decision 1), so the parents of
``only("pk")`` children need no query each."""

CASE_PARAMS = [
    *(pytest.param(name, False, id=f"{name}-no-receivers") for name in CASE_NAMES),
    *(pytest.param(name, True, id=f"{name}-receivers") for name in CASE_NAMES),
]
"""``(name, receivers)`` of every differential case."""
COUNTED_PARAMS = [param for param in CASE_PARAMS if param.values[0] in COUNTED]


def ondelete_tables() -> tuple[type[Model], ...]:
    """Every on_delete coverage model whose table exists on this backend, plus the tags with their
    auto-created M2M through table, the self-referential categories, and everything an author, a
    book or a place reaches."""
    models: list[type[Model]] = [
        Hub, Spoke, Rim, Guard, GuardNote, Fallback, Loose, Artist, Album, Song, SongNote, Venue,
        Market, Kiosk,
        DbHub, DbChild, DbGrandchild, DbNullable, Tag, Book.tags.through, Category,
        Author, AuthorProfile, Passport, Book, BookEdition, Order, Review, Comment, Place, Restaurant,
    ]  # fmt: skip
    if apps.is_installed("harness.pgcatalog"):
        from harness.pgcatalog.models import DbDefaultChild

        models.append(DbDefaultChild)
    return tuple(models)


def table_rows() -> dict[str, list[tuple[Any, ...]]]:
    """Every row of the on_delete tables, in pk order (sync ORM)."""
    return {
        model._meta.label: list(cast(Any, model)._base_manager.order_by("pk").values_list())
        for model in ondelete_tables()
    }


async def our_table_rows() -> dict[str, list[tuple[Any, ...]]]:
    """The same rows read through asyncopation (inside a block: its uncommitted writes)."""
    from asyncopation import aq

    rows = {}
    for model in ondelete_tables():
        queryset = cast(Any, model)._base_manager.order_by("pk").values_list()
        rows[model._meta.label] = list(await aq(queryset).alist())
    return rows


# -- observations ----------------------------------------------------------------------------------
def _describe_origin(origin: Any) -> Any:
    if not isinstance(origin, QuerySet):
        return type(origin).__name__, origin.pk
    return type(origin).__name__, origin.model._meta.label, where_shape(origin.query.where)


@dataclass
class SignalLog:
    calls: list[tuple[Any, ...]] = field(default_factory=list)
    seen: list[Model] = field(default_factory=list)
    """Every instance ``pre_delete`` received."""
    deferred: list[tuple[str, ...]] = field(default_factory=list)
    """The deferred fields of every instance ``pre_delete`` received, at the call."""
    origins: list[Any] = field(default_factory=list)
    """The ``origin`` of every call, as received."""

    def pre(self, sender: Any, instance: Model, using: str, origin: Any, **kwargs: Any) -> None:
        self.calls.append(self._call("pre_delete", sender, instance, using, origin))
        self.seen.append(instance)
        self.deferred.append(tuple(sorted(instance.get_deferred_fields())))
        self.origins.append(origin)

    def post(self, sender: Any, instance: Model, using: str, origin: Any, **kwargs: Any) -> None:
        self.calls.append(self._call("post_delete", sender, instance, using, origin))
        self.origins.append(origin)

    @staticmethod
    def _call(name: str, sender: Any, instance: Model, using: str, origin: Any) -> tuple[Any, ...]:
        return (
            name,
            sender._meta.label,
            instance._meta.label,
            instance.pk,
            using,
            _describe_origin(origin),
        )

    @property
    def pks_after(self) -> list[Any]:
        return [instance.pk for instance in self.seen]


_UIDS = itertools.count()


@dataclass(frozen=True)
class Receivers:
    """Which senders ``SignalLog``'s receivers are connected for: ``senders`` (``None``: every
    sender) from the start, ``late_senders`` from the first ``pre_delete`` of a ``Hub`` (a
    receiver connected while the delete runs)."""

    senders: tuple[type[Model], ...] | None = None
    late_senders: tuple[type[Model], ...] = ()


EVERY_SENDER = Receivers()


def receivers_setup(receivers: bool | Receivers) -> Receivers | None:
    if receivers is True:
        return EVERY_SENDER
    if receivers is False:
        return None
    return receivers


def _connect_log(log: SignalLog, senders: tuple[Any, ...] | None, uids: list[Any]) -> None:
    for sender in senders or (None,):
        uid = f"adelete-live-{next(_UIDS)}"
        signals.pre_delete.connect(log.pre, sender=sender, weak=False, dispatch_uid=f"{uid}-pre")
        signals.post_delete.connect(log.post, sender=sender, weak=False, dispatch_uid=f"{uid}-post")
        uids.append((sender, uid))


@contextlib.contextmanager
def connected(log: SignalLog | None, setup: Receivers | None = EVERY_SENDER) -> Generator[None]:
    """``log``'s receivers on ``pre_delete`` / ``post_delete`` as ``setup`` says (none for a
    ``None`` log or setup)."""
    if log is None or setup is None:
        yield
        return
    uids: list[Any] = []
    connector_uid = f"adelete-live-connector-{next(_UIDS)}"

    def connect_late(sender: Any, **kwargs: Any) -> None:
        signals.pre_delete.disconnect(sender=Hub, dispatch_uid=connector_uid)
        _connect_log(log, setup.late_senders, uids)

    _connect_log(log, setup.senders, uids)
    if setup.late_senders:
        signals.pre_delete.connect(connect_late, sender=Hub, weak=False, dispatch_uid=connector_uid)
    try:
        yield
    finally:
        signals.pre_delete.disconnect(sender=Hub, dispatch_uid=connector_uid)
        for sender, uid in uids:
            signals.pre_delete.disconnect(sender=sender, dispatch_uid=f"{uid}-pre")
            signals.post_delete.disconnect(sender=sender, dispatch_uid=f"{uid}-post")


_TABLE = re.compile(r"\b(?:FROM|UPDATE|INTO)\s+[`\"]?(\w+)[`\"]?", re.IGNORECASE)


def statement_shape(sql: str) -> tuple[str, str | None]:
    """``(verb, first table)`` of a statement: ``("DELETE", "catalog_rim")``, ``("BEGIN", None)``.

    Oracle has no RELEASE SAVEPOINT: Django logs a comment for it, `-- RELEASE SAVEPOINT ... (faked)`."""
    sql = sql.removeprefix("-- ")
    words = sql.split(None, 1)
    match = _TABLE.search(sql)
    return (words[0].upper() if words else "", match.group(1) if match else None)


def describe_error(error: BaseException | None) -> tuple[Any, ...] | None:
    if error is None:
        return None
    objects = getattr(error, "protected_objects", None)
    if objects is None:
        objects = getattr(error, "restricted_objects", None)
    keys = None if objects is None else tuple(sorted((o._meta.label, o.pk) for o in objects))
    return type(error).__name__, str(error.args[0]) if error.args else str(error), keys


def _result(result: Any) -> Any:
    if result is None:
        return None
    total, per_model = result
    return type(total).__name__, total, list(per_model.items())


@dataclass(frozen=True)
class Side:
    result: Any
    error: tuple[Any, ...] | None
    rows: dict[str, list[tuple[Any, ...]]]
    calls: list[tuple[Any, ...]]
    pks_after: list[Any]
    statements: int
    controls: list[str]
    shapes: list[tuple[str, str | None]] = field(default_factory=list)
    """``statement_shape`` of every statement, in order."""
    target_after: dict[str, Any] | None = None
    """The loaded fields of a deleted ``Instance`` once the call returned."""


@dataclass(frozen=True)
class Pair:
    django: Side
    ours: Side
    seed: dict[str, list[tuple[Any, ...]]]

    @property
    def changed(self) -> bool:
        return self.django.rows != self.seed


# -- Django's side ---------------------------------------------------------------------------------
Around = Callable[[], contextlib.AbstractContextManager[Any]]
Build = Callable[[], "QuerySet[Any] | Instance"]


def _django_delete(target: Any) -> Any:
    if isinstance(target, Instance):
        return target.obj.delete(**target.options)
    return target.delete()


def _fields_of(target: Any) -> dict[str, Any] | None:
    """The loaded field values of an ``Instance`` (``None`` for a QuerySet)."""
    if not isinstance(target, Instance):
        return None
    return {name: value for name, value in vars(target.obj).items() if not name.startswith("_")}


def _django_side(
    build: Build,
    receivers: bool | Receivers,
    around: Around = contextlib.nullcontext,
) -> Side:
    setup = receivers_setup(receivers)
    log = SignalLog() if setup else None
    result = error = None
    target = build()  # outside the capture: an `Instance` is read here
    with connected(log, setup), transaction.atomic(using=ALIAS):
        with fresh_capture(ALIAS) as captured:
            try:
                with around():
                    result = _django_delete(target)
            except Exception as exc:
                error = exc
        rows = table_rows()
        transaction.set_rollback(True, using=ALIAS)
    return Side(
        _result(result),
        describe_error(error),
        rows,
        [] if log is None else log.calls,
        [] if log is None else log.pks_after,
        len(captured.captured_queries),
        django_controls(captured.captured_queries),
        [statement_shape(query["sql"]) for query in captured.captured_queries],
        _fields_of(target),
    )


# -- our side --------------------------------------------------------------------------------------
class _Rollback(Exception):
    """Raised to roll our block back on purpose."""


async def _our_delete(
    build: Build, recorder: Recorder, around: Around = contextlib.nullcontext
) -> tuple[Any, Any]:
    from asyncopation import adelete, aq, observe

    target = build()
    with observe(recorder):
        try:
            with around():
                if isinstance(target, Instance):
                    return await adelete(target.obj, **target.options), None
                return await aq(target).adelete(), None
        except Exception as exc:
            return None, exc


async def _our_side(
    build: Build,
    receivers: bool | Receivers,
    mode: str,
    around: Around = contextlib.nullcontext,
) -> Side:
    from asyncopation.transaction import async_atomic

    setup = receivers_setup(receivers)
    log = SignalLog() if setup else None
    recorder = Recorder()
    result: Any = None
    error: Any = None
    target = await in_sync(build)  # an `Instance` is read with the sync ORM, as Django's is
    rows: dict[str, list[tuple[Any, ...]]] = {}
    with connected(log, setup):
        if mode == "autocommit":
            result, error = await _our_delete(lambda: target, recorder, around)
            rows = await in_sync(table_rows)
        else:
            try:
                async with async_atomic(ALIAS):
                    result, error = await _our_delete(lambda: target, recorder, around)
                    rows = await our_table_rows()
                    raise _Rollback
            except _Rollback:
                pass
    return Side(
        _result(result),
        describe_error(error),
        rows,
        [] if log is None else log.calls,
        [] if log is None else log.pks_after,
        len(recorder.started),
        observed_controls(recorder),
        [statement_shape(sql) for sql in recorder.sqls],
        _fields_of(target),
    )


async def compare(
    name: str, *, receivers: bool | Receivers = False, mode: str = "autocommit"
) -> Pair:
    """Case ``name`` through Django (rolled back) and through ``aq(qs).adelete()``."""
    return await compare_build(CASES[name], receivers=receivers, mode=mode)


async def compare_instance(
    name: str, *, receivers: bool | Receivers = False, mode: str = "autocommit"
) -> Pair:
    """Case ``name`` through Django's ``obj.delete()`` (rolled back) and through ``adelete(obj)``."""
    return await compare_build(INSTANCE_CASES[name], receivers=receivers, mode=mode)


def _warm_content_types() -> None:
    """Both sides find the ContentTypes cached: Django's run would otherwise fill the cache for ours
    (the cold cache has a test of its own)."""
    from django.contrib.contenttypes.models import ContentType

    ContentType.objects.get_for_models(Author, Book)


async def compare_build(
    build: Build,
    *,
    receivers: bool | Receivers = False,
    mode: str = "autocommit",
    around: Around = contextlib.nullcontext,
) -> Pair:
    seed = await in_sync(table_rows)
    await in_sync(_warm_content_types)
    django = await in_sync(lambda: _django_side(build, receivers, around))
    ours = await _our_side(build, receivers, mode, around)
    return Pair(django, ours, seed)


# -- query counts in autocommit (both committed) -----------------------------------------------------
@dataclass(frozen=True)
class Counts:
    django: int
    ours: int
    django_controls: list[str]
    our_controls: list[str]
    django_result: Any
    our_result: Any
    our_error: tuple[Any, ...] | None
    django_shapes: list[tuple[str, str | None]] = field(default_factory=list)
    our_shapes: list[tuple[str, str | None]] = field(default_factory=list)


def _django_committed(
    build: Callable[[], QuerySet[Any]],
) -> tuple[int, list[str], Any, list[tuple[str, str | None]]]:
    from harness.seed import reset

    with fresh_capture(ALIAS) as captured:
        result = build().delete()
    queries = list(captured.captured_queries)
    reset()  # back to the seed (new pks: rows are not compared here)
    shapes = [statement_shape(query["sql"]) for query in queries]
    return len(queries), django_controls(queries), _result(result), shapes


async def autocommit_counts(name: str) -> Counts:
    """Statements of a committed delete, BEGIN / COMMIT included, on both sides, and both
    results (our error, if any: a count is only meaningful for a delete that ran)."""
    build = CASES[name]
    django_count, django_ctl, django_result, django_shapes = await in_sync(
        lambda: _django_committed(build)
    )
    recorder = Recorder()
    result, error = await _our_delete(build, recorder)
    return Counts(
        django_count,
        len(recorder.started),
        django_ctl,
        observed_controls(recorder),
        django_result,
        _result(result),
        describe_error(error),
        django_shapes,
        [statement_shape(sql) for sql in recorder.sqls],
    )


# -- other scenarios -------------------------------------------------------------------------------
@dataclass(frozen=True)
class Refusal:
    error: BaseException | None
    rows_unchanged: bool
    writes: list[str]
    """The statements other than SELECT our side sent (BEGIN, DELETE, UPDATE, ...)."""


async def generic_relation_on_a_cold_cache() -> tuple[Pair, list[tuple[str, str | None]]]:
    """Case ``book-with-comments`` with no ContentType cached on either side, and the tables our
    statements read before the first write."""
    from tests.support.related_managers import isolated_content_type_cache

    build = CASES["book-with-comments"]
    seed = await in_sync(table_rows)
    with isolated_content_type_cache():
        django = await in_sync(lambda: _django_side(build, False))
    with isolated_content_type_cache():
        ours = await _our_side(build, False, "in-block")
    read = [(verb, table and table.lower()) for verb, table in ours.shapes]
    return Pair(django, ours, seed), read


@dataclass(frozen=True)
class RolledBack:
    result: Any
    rows_inside_changed: bool
    rows_after_unchanged: bool


async def deleted_then_rolled_back(name: str) -> RolledBack:
    """``adelete()`` inside an ``async_atomic`` block that is then rolled back."""
    from asyncopation import aq
    from asyncopation.transaction import async_atomic

    before = await in_sync(table_rows)
    result: Any = None
    inside: dict[str, list[tuple[Any, ...]]] = {}
    try:
        async with async_atomic(ALIAS):
            result = _result(await aq(CASES[name]()).adelete())
            inside = await our_table_rows()
            raise _Rollback
    except _Rollback:
        pass
    return RolledBack(result, inside != before, await in_sync(table_rows) == before)


async def through_aobjects(name: str) -> tuple[Any, Any]:
    """``Model.aobjects.filter(...).adelete()`` and Django's ``delete()`` (rolled back) of the
    same filter: ``(ours, django's)`` results."""
    filters = {"hub-4": (Hub, {"name": "hub-4"}), "songs": (Song, {})}
    model, kwargs = filters[name]
    django = await in_sync(lambda: _django_side(lambda: model.objects.filter(**kwargs), False))
    ours = await cast(Any, model).aobjects.filter(**kwargs).adelete()
    return _result(ours), django.result


async def rows_after_reuse(name: str) -> tuple[int, list[Any]]:
    """``alist()`` fills the wrapper's cache, ``adelete()`` resets it: the next ``alist()`` reads
    again. Returns the number of rows before and the rows after."""
    from asyncopation import aq

    wrapper = aq(CASES[name]())
    before = await wrapper.alist()
    await wrapper.adelete()
    return len(before), await wrapper.alist()


# -- cancellation ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Cancelled:
    reached: bool
    cancelled: bool
    error: str | None
    post_delete_calls: int
    pks_after: list[Any]
    rows_unchanged: bool
    pool_before: Any
    pool_after: Any


async def cancelled_in_a_receiver(name: str, point: str) -> Cancelled:
    """``adelete()`` of case ``name`` with an async receiver on ``point`` (``pre_delete`` or
    ``post_delete``) that blocks at its first call; the task is cancelled there. A sync receiver
    records every ``post_delete`` (Django runs sync receivers before async ones)."""
    from asyncopation import aq

    pool_before = await baseline_snapshot()
    before = await in_sync(table_rows)
    log = SignalLog()
    reached = asyncio.Event()

    async def blocker(**kwargs: Any) -> None:
        reached.set()
        await asyncio.Event().wait()

    signal = signals.pre_delete if point == "pre_delete" else signals.post_delete
    uid = f"adelete-cancel-{next(_UIDS)}"
    with connected(log):
        signal.connect(blocker, weak=False, dispatch_uid=uid)
        try:
            task = asyncio.ensure_future(aq(CASES[name]()).adelete())
            waiter = asyncio.ensure_future(reached.wait())
            await asyncio.wait([task, waiter], timeout=10, return_when=asyncio.FIRST_COMPLETED)
            waiter.cancel()
            task.cancel()
            await asyncio.wait([task])
        finally:
            signal.disconnect(dispatch_uid=uid)
    error = None
    if not task.cancelled() and task.exception() is not None:
        error = type(task.exception()).__name__
    posts = [call for call in log.calls if call[0] == "post_delete"]
    return Cancelled(
        reached.is_set(),
        task.cancelled(),
        error,
        len(posts),
        log.pks_after,
        await in_sync(table_rows) == before,
        pool_before,
        await settled_snapshot(pool_before),
    )


# -- the Hypothesis property -------------------------------------------------------------------------
ROOTS: dict[str, tuple[type[Model], str, tuple[str, ...]]] = {
    "Hub": (Hub, "name__in", tuple(f"hub-{k}" for k in range(6))),
    "Spoke": (Spoke, "hub__name__in", tuple(f"hub-{k}" for k in range(6))),
    "Artist": (Artist, "name__in", tuple(f"artist-{k}" for k in range(3))),
    "Album": (Album, "title__in", tuple(f"album-{k}" for k in range(5))),
    "Song": (Song, "title__in", ("song-0-0", "song-0-1", "song-2-0", "song-4-1", "song-cross")),
    "DbHub": (DbHub, "name__in", tuple(f"db-hub-{k}" for k in range(3))),
    "Fallback": (Fallback, "label__in", ("f-0", "f-1", "f-2")),
    # a fast delete through a join (the rims of the chosen hubs)
    "Rim": (Rim, "spoke__hub__name__in", tuple(f"hub-{k}" for k in range(6))),
    "Category": (
        Category,
        "name__in",
        ("root-0", "root-1", "root-2", "child-0-0", "child-1-1", "grandchild-0"),
    ),
    "Tag": (Tag, "name__in", ("tag-0", "tag-1", "tag-2")),
}
"""Root models of the generated deletes, the lookup that selects rows by name and the names."""


def build_spec(root: str, names: tuple[str, ...]) -> Callable[[], QuerySet[Any]]:
    model, lookup, _all = ROOTS[root]
    return lambda: cast(Any, model).objects.filter(**{lookup: list(names)})


RECEIVER_CHOICES: dict[str, bool | Receivers] = {
    "none": False,
    "every-sender": True,
    "hub-only": Receivers(senders=(Hub,)),
    "spoke-only": Receivers(senders=(Spoke,)),
    "rim-only": Receivers(senders=(Rim,)),
    "album-only": Receivers(senders=(Album,)),
    "song-only": Receivers(senders=(Song,)),
    "category-only": Receivers(senders=(Category,)),
    "fallback-only": Receivers(senders=(Fallback,)),
}
"""The receivers a generated delete runs with (review m22): none, every sender, or one model."""


def spec_receivers(name: str) -> bool | Receivers:
    return RECEIVER_CHOICES[name]


# -- the review's scenarios (PR 3) -----------------------------------------------------------------
def _manager_wrappers() -> dict[str, tuple[Callable[[], Any], Callable[[], QuerySet[Any]]]]:
    from asyncopation import aq

    return {
        "aq-all": (lambda: aq(Rim.objects.all()), lambda: Rim.objects.all()),
        "aobjects-all": (lambda: cast(Any, Rim).aobjects.all(), lambda: Rim.objects.all()),
        # the manager wrapper's queryset-only flag must not survive chaining (review m25)
        "aq-manager-all": (lambda: aq(Rim.objects).all(), lambda: Rim.objects.all()),
        "aq-manager-filter": (
            lambda: aq(Hub.objects).filter(name="hub-4"),
            lambda: Hub.objects.filter(name="hub-4"),
        ),
    }


MANAGER_KINDS = ["aobjects-all", "aq-all", "aq-manager-all", "aq-manager-filter"]


async def manager_all_deletes(kind: str) -> tuple[Any, Any]:
    """``adelete()`` of a wrapper made from a manager (``MANAGER_KINDS``) beside Django's
    ``delete()`` of the same QuerySet (rolled back): ``(ours, django's)`` results."""
    ours, django_build = _manager_wrappers()[kind]
    django = await in_sync(lambda: _django_side(django_build, False))
    return _result(await ours().adelete()), django.result


@dataclass(frozen=True)
class Origins:
    calls: int
    all_the_wrapped_queryset: bool
    django_all_the_queryset: bool


async def origin_identity(name: str) -> Origins:
    """Whether every receiver got the QuerySet ``aq()`` wrapped (``wrapper.queryset``) as
    ``origin``, as Django's receivers get the QuerySet ``delete()`` was called on (not the delete
    query either side collects)."""
    from asyncopation import aq

    def django_side() -> bool:
        log = SignalLog()
        queryset = CASES[name]()
        with connected(log), transaction.atomic(using=ALIAS):
            queryset.delete()
            transaction.set_rollback(True, using=ALIAS)
        return bool(log.origins) and all(origin is queryset for origin in log.origins)

    django = await in_sync(django_side)
    log = SignalLog()
    wrapper = aq(CASES[name]())
    wrapped = wrapper.queryset  # before the delete: the wrapper may hold a new clone after it
    with connected(log):
        await wrapper.adelete()
    same = bool(log.origins) and all(origin is wrapped for origin in log.origins)
    return Origins(len(log.origins), same, django)


async def deferred_fields_seen(name: str) -> list[tuple[str, ...]]:
    """The deferred fields of every instance our ``pre_delete`` receivers got."""
    from asyncopation import aq

    log = SignalLog()
    with connected(log):
        await aq(CASES[name]()).adelete()
    return log.deferred


@contextlib.contextmanager
def post_init_reading(model: type[Model], attname: str) -> Generator[None]:
    """A ``post_init`` receiver for ``model`` that reads ``attname`` of every instance built (a
    deferred field would be loaded by a query)."""

    def receiver(sender: Any, instance: Model, **kwargs: Any) -> None:
        getattr(instance, attname)

    uid = f"adelete-post-init-{next(_UIDS)}"
    signals.post_init.connect(receiver, sender=model, weak=False, dispatch_uid=uid)
    try:
        yield
    finally:
        signals.post_init.disconnect(sender=model, dispatch_uid=uid)


POST_INIT_READERS: dict[str, tuple[type[Model], str]] = {
    "hub-2": (Spoke, "position"),
    "artist-1": (Album, "title"),
    "category-root-0": (Category, "name"),
}
"""Cases whose cascade evaluates a related model's rows with deferred fields in Django (no signal
receivers, not fast-deletable), and the field a ``post_init`` receiver of that model reads (review
n6: the collector reaches ``can_defer`` for that model)."""


async def compare_with_post_init_reader(name: str, mode: str = "autocommit") -> Pair:
    """Case ``name`` through both paths while a ``post_init`` receiver reads
    ``POST_INIT_READERS[name]``."""
    model, attname = POST_INIT_READERS[name]
    with post_init_reading(model, attname):
        return await compare(name, mode=mode)


class ReceiverError(Exception):
    """Raised by a receiver on purpose."""


@dataclass(frozen=True)
class InBlock:
    caught: str | None
    later_result: Any
    exit_error: str | None
    rows_unchanged: bool
    later_committed: bool


async def protected_error_caught_in_a_block() -> InBlock:
    """Inside ``async_atomic``: ``adelete()`` of hub-0 raises ``ProtectedError`` (caught), then the
    rims are deleted; the block commits (the error came before any write)."""
    from asyncopation import aq
    from asyncopation.transaction import async_atomic

    before = await in_sync(table_rows)
    caught: str | None = None
    later: Any = None
    exit_error: str | None = None
    try:
        async with async_atomic(ALIAS):
            try:
                await aq(CASES["hub-0-protected"]()).adelete()
            except Exception as exc:
                caught = type(exc).__name__
            later = _result(await aq(Rim.objects.all()).adelete())
    except Exception as exc:
        exit_error = type(exc).__name__
    after = await in_sync(table_rows)
    return InBlock(
        caught,
        later,
        exit_error,
        after == before,
        after["catalog.Rim"] == [] != before["catalog.Rim"],
    )


async def write_failure_caught_in_a_block() -> InBlock:
    """Inside ``async_atomic``: ``adelete()`` of hub-2 fails after its first DELETE (a
    ``post_delete`` receiver raises); the error is caught and the block is left. The delete's own
    ``savepoint=False`` block marked the outer one, so its exit raises (ADR-0011 Decision 7) and
    rolls back (Django's block rolls back silently here: ADR-0013 Decision 10)."""
    from asyncopation import aq
    from asyncopation.transaction import async_atomic

    def receiver(**kwargs: Any) -> None:
        raise ReceiverError("post_delete failed")

    before = await in_sync(table_rows)
    caught: str | None = None
    exit_error: str | None = None
    uid = f"adelete-failing-{next(_UIDS)}"
    signals.post_delete.connect(receiver, sender=Hub, weak=False, dispatch_uid=uid)
    try:
        async with async_atomic(ALIAS):
            try:
                await aq(CASES["hub-2"]()).adelete()
            except ReceiverError as exc:
                caught = type(exc).__name__
    except Exception as exc:
        exit_error = type(exc).__name__
    finally:
        signals.post_delete.disconnect(sender=Hub, dispatch_uid=uid)
    return InBlock(caught, None, exit_error, await in_sync(table_rows) == before, False)


@contextlib.contextmanager
def default_querying_the_database(field_name: str) -> Generator[None]:
    """``Fallback.<field_name>``'s default becomes a callable that reads a hub through the sync ORM
    (restored afterwards, with Django's cached ``_get_default``)."""
    model_field: Any = Fallback._meta.get_field(field_name)
    saved_default = model_field.default
    saved_cache = model_field.__dict__.pop("_get_default", None)
    model_field.default = lambda: Hub.objects.get(name="fallback-default").pk
    model_field.__dict__.pop("_get_default", None)
    try:
        yield
    finally:
        model_field.default = saved_default
        model_field.__dict__.pop("_get_default", None)
        if saved_cache is not None:
            model_field.__dict__["_get_default"] = saved_cache


async def with_a_querying_default(name: str) -> Refusal:
    """``adelete()`` of case ``name`` while SET_DEFAULT's default queries the database."""
    before = await in_sync(table_rows)
    recorder = Recorder()
    with default_querying_the_database("defaulted"):
        _ignored, error = await _our_delete(CASES[name], recorder)
    writes = [sql for sql in recorder.sqls if not sql.lstrip().upper().startswith("SELECT")]
    return Refusal(error, await in_sync(table_rows) == before, writes)


STATEMENT_POINTS: dict[str, Callable[[str], bool]] = {
    "collect-select": lambda sql: sql.lstrip().upper().startswith("SELECT"),
    "hub-delete": lambda sql: (
        sql.lstrip().upper().startswith("DELETE") and "catalog_hub" in sql.lower()
    ),
}
"""Where ``cancelled_in_a_statement`` blocks: the first SELECT (the collect phase reads the root),
or the hub's DELETE on the atomic path (after the rims' fast delete and the field updates ran)."""


@dataclass(frozen=True)
class StatementCancel:
    reached: bool
    cancelled: bool
    error: str | None
    writes_before: int
    rows_unchanged: bool
    pool_before: Any
    pool_after: Any


async def cancelled_in_a_statement(name: str, point: str) -> StatementCancel:
    """``adelete()`` of case ``name`` (no receivers) whose statement at ``point`` is held by an
    interceptor until the task is cancelled there."""
    from asyncopation import aq, intercept, observe

    pool_before = await baseline_snapshot()
    before = await in_sync(table_rows)
    reached = asyncio.Event()
    matches = STATEMENT_POINTS[point]
    recorder = Recorder()

    async def holding(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if matches(sql) and not reached.is_set():
            reached.set()
            await asyncio.Event().wait()
        return await execute(sql, params, many, context)

    async def delete() -> Any:
        # the scope is entered inside the task: leaving it removes the shared registration
        with intercept(holding), observe(recorder):
            return await aq(CASES[name]()).adelete()

    task = asyncio.ensure_future(delete())
    waiter = asyncio.ensure_future(reached.wait())
    await asyncio.wait([task, waiter], timeout=10, return_when=asyncio.FIRST_COMPLETED)
    waiter.cancel()
    task.cancel()
    await asyncio.wait([task])
    error = None
    if not task.cancelled() and task.exception() is not None:
        error = type(task.exception()).__name__
    writes = [
        sql
        for sql in recorder.sqls
        if sql.lstrip().upper().startswith(("DELETE", "UPDATE")) and not matches(sql)
    ]
    return StatementCancel(
        reached.is_set(),
        task.cancelled(),
        error,
        len(writes),
        await in_sync(table_rows) == before,
        pool_before,
        await settled_snapshot(pool_before),
    )


def signalled_senders(side: Side) -> set[str]:
    """The sender labels of every signal ``side`` recorded."""
    return {call[1] for call in side.calls}


def result_labels(side: Side) -> set[str]:
    """The model labels of ``side``'s per-model counts."""
    return {label for label, _count in side.result[2]}


# -- another alias -------------------------------------------------------------------------------
@dataclass(frozen=True)
class OtherAliasDelete:
    result: Any
    django_result: Any
    usings: frozenset[str]
    """The ``using`` every receiver call got."""
    statement_aliases: frozenset[str]
    """The alias of every statement the deletion ran."""


async def deleted_on_another_alias() -> OtherAliasDelete:
    """``aq(Hub.objects.using("other").filter(name="hub-4")).adelete()`` with receivers connected,
    beside Django's ``delete()`` on ``other`` (rolled back); ``other`` is a copy of ``default`` (the
    ``two_alias_delete_env`` fixture). hub-4 takes the atomic path (two field updates, a dangling
    ``Loose`` row)."""
    from asyncopation import aq
    from tests.support.hooks.scenarios import registered
    from tests.support.transaction.live_aliases import OTHER

    def django_delete() -> Any:
        with transaction.atomic(using=OTHER):
            result = Hub.objects.using(OTHER).filter(name="hub-4").delete()
            transaction.set_rollback(True, using=OTHER)
        return result

    django_result = await in_sync(django_delete)
    usings: list[str] = []

    async def receiver(**kwargs: Any) -> None:
        usings.append(kwargs["using"])

    recorder = Recorder()
    signals.pre_delete.connect(receiver, sender=Hub, weak=False)
    signals.post_delete.connect(receiver, sender=Hub, weak=False)
    try:
        with registered(recorder):
            result = await aq(Hub.objects.using(OTHER).filter(name="hub-4")).adelete()
    finally:
        signals.pre_delete.disconnect(receiver, sender=Hub)
        signals.post_delete.disconnect(receiver, sender=Hub)
    return OtherAliasDelete(
        result,
        django_result,
        frozenset(usings),
        frozenset(event.alias for event in recorder.started),
    )


# -- the #94 review's scenarios (PR 4) -------------------------------------------------------------
@contextlib.contextmanager
def prefetching_base_manager(model: type[Model], lookup: str) -> Generator[None]:
    """``model._base_manager`` adds ``prefetch_related(lookup)`` while inside (Django's cached
    ``Options.base_manager`` is replaced, then restored)."""
    from django.db import models

    class Prefetching(models.Manager):
        def get_queryset(self) -> Any:
            return super().get_queryset().prefetch_related(lookup)

    manager: Any = Prefetching()
    manager.name = "_base_manager"
    manager.model = model
    manager.auto_created = True
    options: Any = model._meta
    saved = options.__dict__.pop("base_manager", None)
    options.__dict__["base_manager"] = manager
    try:
        yield
    finally:
        options.__dict__.pop("base_manager", None)
        if saved is not None:
            options.__dict__["base_manager"] = saved


async def compare_with_a_callable_default(name: str, value: Any) -> Pair:
    """Case ``name`` while ``Fallback.defaulted``'s default is ``lambda: value`` (around the
    deletes only)."""
    from tests.support.deletion.scripted import default_returning

    return await compare_build(CASES[name], around=lambda: default_returning("defaulted", value))


def column(rows: dict[str, list[tuple[Any, ...]]], label: str, index: int) -> list[Any]:
    """Column ``index`` of every row of ``label``."""
    return [row[index] for row in rows[label]]


async def compare_with_a_prefetching_base_manager(name: str) -> Pair:
    """Case ``name`` while ``Spoke._base_manager`` prefetches the rims (only around the deletes)."""
    return await compare_build(CASES[name], around=lambda: prefetching_base_manager(Spoke, "rims"))


@dataclass(frozen=True)
class ErrorObjects:
    error: str | None
    count: int
    deferred: set[str]
    """The deferred fields of every object of the error, together."""
    read_errors: list[str]
    """The errors of ``str(obj)`` and of reading every concrete field of every object."""
    statements: int
    """The statements those reads ran."""


def _read_everything(objects: Any) -> list[str]:
    errors = []
    for obj in objects:
        for read in [
            str,
            *(lambda o, f=f: getattr(o, f.attname) for f in obj._meta.concrete_fields),
        ]:
            try:
                read(obj)
            except Exception as exc:
                errors.append(type(exc).__name__)
    return errors


def _error_objects(error: BaseException | None) -> list[Any]:
    """The objects of a ``ProtectedError`` / ``RestrictedError`` (none for another outcome)."""
    return list(
        getattr(error, "protected_objects", None)
        or getattr(error, "restricted_objects", None)
        or ()
    )


async def error_objects_read_after_the_error(name: str) -> ErrorObjects:
    """``adelete()`` of an ``ERRORS`` case; the ``ProtectedError`` / ``RestrictedError`` is caught
    and its objects are read (``str()`` and every concrete field) under an observer."""
    from asyncopation import aq, observe

    error: BaseException | None = None
    try:
        await aq(CASES[name]()).adelete()
    except Exception as exc:
        error = exc
    objects = _error_objects(error)
    recorder = Recorder()
    with observe(recorder):
        read_errors = _read_everything(objects)
    deferred = set().union(*(obj.get_deferred_fields() for obj in objects))
    return ErrorObjects(
        None if error is None else type(error).__name__,
        len(objects),
        deferred,
        read_errors,
        len(recorder.started),
    )


async def django_error_objects_deferred(name: str) -> set[str]:
    """The deferred fields of the objects of Django's ``ProtectedError`` / ``RestrictedError`` for
    an ``ERRORS`` case, read right after the error (rolled back; nothing is loaded lazily): the
    guard that the "loaded whole" tests compare with a deferral Django really makes."""

    def run() -> set[str]:
        error: BaseException | None = None
        with transaction.atomic(using=ALIAS):
            try:
                CASES[name]().delete()
            except Exception as exc:
                error = exc
            transaction.set_rollback(True, using=ALIAS)
        return set().union(*(obj.get_deferred_fields() for obj in _error_objects(error)))

    return await in_sync(run)


@dataclass(frozen=True)
class ReusedCache:
    labels: list[str]
    """The ``label`` of every row the wrapper's ``alist()`` read after the delete (a stale cache
    would still hold the deleted ``f-0``)."""
    lazy_error: str | None
    """What reading the first row's ``defaulted`` (a foreign key) lazily raised."""


async def alist_after_adelete_of_a_filled_cache(kind: str) -> ReusedCache:
    """A wrapper over a QuerySet of hub-2's nulled fallbacks whose result cache was filled
    synchronously (``evaluated``: evaluated by ``list()``; ``prefetched``:
    ``aq(hub.nulled_fallbacks).all()`` of a hub fetched with ``prefetch_related``) deletes its rows;
    a new fallback of hub-2 is created; the wrapper's next ``alist()`` reads it and its
    ``defaulted`` hub is accessed lazily (``nulled`` would be known from the related manager)."""
    from asyncopation import aq

    def evaluated() -> Any:
        queryset = Fallback.objects.filter(nulled__name="hub-2")
        list(queryset)
        return queryset

    def prefetched() -> Any:
        return Hub.objects.prefetch_related("nulled_fallbacks").get(name="hub-2")

    def create() -> None:
        hub = Hub.objects.get(name="hub-2")
        Fallback.objects.create(nulled=hub, defaulted=hub, set_to=hub, label="f-new")

    if kind == "evaluated":
        wrapper = aq(await in_sync(evaluated))
    else:
        wrapper = aq((await in_sync(prefetched)).nulled_fallbacks).all()
    await wrapper.adelete()
    await in_sync(create)
    rows = await wrapper.alist()
    lazy_error = None
    try:
        rows[0].defaulted  # noqa: B018
    except Exception as exc:
        lazy_error = type(exc).__name__
    return ReusedCache([row.label for row in rows], lazy_error)


async def alist_of_another_wrapper_after_adelete() -> ReusedCache:
    """Documented limit (ADR-0013 Decision 10, third review t3): two wrappers over one QuerySet of
    hub-2's nulled fallbacks whose cache was filled synchronously (each wraps that object as it
    is); the first deletes its rows (emptying the object's cache), a new fallback of hub-2 is
    created, and the second wrapper's ``alist()`` evaluates the object in the caller's fetch mode:
    the new row's ``defaulted`` hub is then read lazily by Django's sync query."""
    from asyncopation import aq

    def evaluated() -> Any:
        queryset = Fallback.objects.filter(nulled__name="hub-2")
        list(queryset)
        return queryset

    def create() -> None:
        hub = Hub.objects.get(name="hub-2")
        Fallback.objects.create(nulled=hub, defaulted=hub, set_to=hub, label="f-new")

    queryset = await in_sync(evaluated)
    first, second = aq(queryset), aq(queryset)
    await first.adelete()
    await in_sync(create)
    rows = await second.alist()
    lazy_error = None
    try:
        rows[0].defaulted  # noqa: B018
    except Exception as exc:
        lazy_error = type(exc).__name__
    return ReusedCache([row.label for row in rows], lazy_error)


# -- a raising receiver in autocommit (review m18) -------------------------------------------------
RAISING_POINTS = {"pre_delete": signals.pre_delete, "post_delete": signals.post_delete}


@contextlib.contextmanager
def raising_on_hub(point: str, kind: str) -> Generator[None]:
    """A receiver for ``Hub`` on ``point`` that raises ``ReceiverError`` (``kind``: a sync or an
    async function)."""

    def sync_receiver(**kwargs: Any) -> None:
        raise ReceiverError(f"{point} failed")

    async def async_receiver(**kwargs: Any) -> None:
        raise ReceiverError(f"{point} failed")

    signal = RAISING_POINTS[point]
    uid = f"adelete-raising-{next(_UIDS)}"
    receiver = sync_receiver if kind == "sync" else async_receiver
    signal.connect(receiver, sender=Hub, weak=False, dispatch_uid=uid)
    try:
        yield
    finally:
        signal.disconnect(sender=Hub, dispatch_uid=uid)


def _django_autocommit_side(build: Callable[[], QuerySet[Any]], point: str, kind: str) -> Side:
    log = SignalLog()
    result = error = None
    with connected(log), raising_on_hub(point, kind):
        try:
            result = build().delete()
        except Exception as exc:
            error = exc
    return Side(
        _result(result), describe_error(error), table_rows(), log.calls, log.pks_after, 0, []
    )


async def compare_with_a_raising_receiver(name: str, point: str, kind: str) -> Pair:
    """Case ``name`` in autocommit on both sides (nothing is committed: the receiver raises before
    the delete's block ends) with a logging receiver for every sender and a raising one for
    ``Hub``."""
    build = CASES[name]
    seed = await in_sync(table_rows)
    django = await in_sync(lambda: _django_autocommit_side(build, point, kind))
    log = SignalLog()
    with connected(log), raising_on_hub(point, kind):
        result, error = await _our_delete(build, Recorder())
    ours = Side(
        _result(result),
        describe_error(error),
        await in_sync(table_rows),
        log.calls,
        log.pks_after,
        0,
        [],
    )
    return Pair(django, ours, seed)


# -- Signal.asend calls (review M3) ------------------------------------------------------------------
async def asend_calls(name: str, receivers: bool | Receivers = False) -> int:
    """How many times ``adelete()`` of case ``name`` called ``Signal.asend``."""
    from django.dispatch import Signal

    calls = []
    original = Signal.asend

    async def counting(self: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(self)
        return await original(self, *args, **kwargs)

    setup = receivers_setup(receivers)
    Signal.asend = counting
    try:
        with connected(SignalLog() if setup else None, setup):
            await _our_delete(CASES[name], Recorder())
    finally:
        Signal.asend = original
    return len(calls)


# -- gathered adelete() calls (review m27) -----------------------------------------------------------
GATHERED = ("hub-2", "artist-2-diamond")
"""Two deletes over tables that share no row (no lock wait between their transactions)."""


@dataclass(frozen=True)
class GatheredDeletes:
    django_results: list[Any]
    our_results: list[Any]
    django_rows: dict[str, list[tuple[Any, ...]]]
    our_rows: dict[str, list[tuple[Any, ...]]]


def _django_one_after_the_other(names: tuple[str, ...]) -> tuple[list[Any], dict[str, Any]]:
    with transaction.atomic(using=ALIAS):
        results = [_result(CASES[name]().delete()) for name in names]
        rows = table_rows()
        transaction.set_rollback(True, using=ALIAS)
    return results, rows


async def gathered_in_autocommit() -> GatheredDeletes:
    """``asyncio.gather`` of two ``adelete()`` calls in autocommit beside Django's two deletes one
    after the other (rolled back)."""
    from asyncopation import aq

    django_results, django_rows = await in_sync(lambda: _django_one_after_the_other(GATHERED))
    outcomes = await asyncio.gather(*(aq(CASES[name]()).adelete() for name in GATHERED))
    return GatheredDeletes(
        django_results,
        [_result(outcome) for outcome in outcomes],
        django_rows,
        await in_sync(table_rows),
    )


@dataclass(frozen=True)
class GatheredInBlock:
    errors: list[str | None]
    needs_rollback: bool
    later_count: int | None
    exit_error: str | None
    rows_unchanged: bool


async def gathered_in_a_block() -> GatheredInBlock:
    """Two ``adelete()`` calls in ``gather`` children of the task that owns an ``async_atomic``
    block; then the parent counts the rims and leaves the block."""
    from asyncopation import aq
    from asyncopation.connection.executor import current_executor
    from asyncopation.transaction import async_atomic

    before = await in_sync(table_rows)
    names: list[str | None] = []
    needs_rollback = False
    later: int | None = None
    exit_error: str | None = None
    try:
        async with async_atomic(ALIAS):
            outcomes = await asyncio.gather(
                *(aq(CASES[name]()).adelete() for name in GATHERED), return_exceptions=True
            )
            names = [
                type(outcome).__name__ if isinstance(outcome, BaseException) else None
                for outcome in outcomes
            ]
            needs_rollback = cast(Any, current_executor(ALIAS)).transaction.needs_rollback
            later = await aq(Rim.objects.all()).acount()
    except Exception as exc:
        exit_error = type(exc).__name__
    return GatheredInBlock(
        names, needs_rollback, later, exit_error, await in_sync(table_rows) == before
    )


@dataclass(frozen=True)
class CancelledInBlock:
    reached: bool
    cancelled: bool
    user_write_ran: bool
    rows_unchanged: bool
    pool_before: Any
    pool_after: Any


async def cancelled_inside_a_user_block() -> CancelledInBlock:
    """Inside the user's ``async_atomic`` block: the loose rows are deleted, then ``adelete()`` of
    hub-2 blocks in an async ``post_delete`` receiver of ``Hub`` (after the hub's DELETE ran) and
    the task is cancelled there."""
    from asyncopation import aq
    from asyncopation.transaction import async_atomic

    pool_before = await baseline_snapshot()
    before = await in_sync(table_rows)
    reached = asyncio.Event()
    user_write: list[Any] = []

    async def blocker(**kwargs: Any) -> None:
        reached.set()
        await asyncio.Event().wait()

    async def user_code() -> None:
        async with async_atomic(ALIAS):
            user_write.append(await aq(Loose.objects.all()).adelete())
            await aq(CASES["hub-2"]()).adelete()

    uid = f"adelete-cancel-block-{next(_UIDS)}"
    signals.post_delete.connect(blocker, sender=Hub, weak=False, dispatch_uid=uid)
    try:
        task = asyncio.ensure_future(user_code())
        waiter = asyncio.ensure_future(reached.wait())
        await asyncio.wait([task, waiter], timeout=10, return_when=asyncio.FIRST_COMPLETED)
        waiter.cancel()
        task.cancel()
        await asyncio.wait([task])
    finally:
        signals.post_delete.disconnect(sender=Hub, dispatch_uid=uid)
    return CancelledInBlock(
        reached.is_set(),
        task.cancelled(),
        bool(user_write) and user_write[0][0] > 0,
        await in_sync(table_rows) == before,
        pool_before,
        await settled_snapshot(pool_before),
    )
