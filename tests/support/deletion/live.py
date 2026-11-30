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
- the number of statements (in ``in-block`` mode both sides run inside a block, so neither sends
  BEGIN / COMMIT; ``autocommit_counts`` compares a committed run with its BEGIN / COMMIT).

Connected receivers change what is collected (no fast delete, no deferred fields), so
``receivers`` is a case dimension of its own. Every function only observes and returns an
outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from typing import Any, cast

import pytest
from django.db import connection, connections, transaction
from django.db.models import Model, QuerySet, signals
from django.test.utils import CaptureQueriesContext

from harness.catalog.models import (
    Album,
    Artist,
    Book,
    DbChild,
    DbDefaultChild,
    DbGrandchild,
    DbHub,
    DbNullable,
    Fallback,
    Guard,
    Hub,
    Kiosk,
    Loose,
    Market,
    Rim,
    Song,
    Spoke,
    Venue,
)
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
}
"""QuerySets deleted through both paths (names, never pks: the seed's pks change on re-seed)."""

CASE_NAMES = sorted(CASES)
ERRORS = ["album-0-restricted", "artist-0-restricted", "hub-0-protected", "hubs-0-to-2-protected"]
CHANGING = sorted(set(CASES) - set(ERRORS) - {"no-match", "empty"})
"""The cases whose delete changes rows (guards against a vacuous comparison)."""
COUNTED = sorted(set(CASE_NAMES) - {"prefetch-related"})
"""Cases whose statement counts match Django's (``prefetch_related`` lookups are dropped from the
delete query on purpose, ADR-0013 Decision 1)."""

NOT_WITH_RECEIVERS = {"venue-of-a-kiosk"}
"""With receivers connected Django collects the kiosk instead of fast-deleting it, which reaches
the MTI refusal of ADR-0013 Decision 9 (``REFUSED_WITH_RECEIVERS``)."""
RECEIVER_CASE_NAMES = sorted(set(CASE_NAMES) - NOT_WITH_RECEIVERS)
CASE_PARAMS = [
    *(pytest.param(name, False, id=f"{name}-no-receivers") for name in CASE_NAMES),
    *(pytest.param(name, True, id=f"{name}-receivers") for name in RECEIVER_CASE_NAMES),
]
"""``(name, receivers)`` of every differential case."""
COUNTED_PARAMS = [param for param in CASE_PARAMS if param.values[0] in COUNTED]
CHANGING_WITH_RECEIVERS = sorted(set(CHANGING) - NOT_WITH_RECEIVERS)

REFUSED: dict[str, Callable[[], QuerySet[Any]]] = {
    "mti-child-by-cascade": lambda: Market.objects.filter(name="market-0"),
    "mti-child": lambda: Kiosk.objects.all(),
    "generic-relation": lambda: Book.objects.filter(pk__in=Book.objects.order_by("pk")[:1]),
}
"""QuerySets ``adelete()`` refuses until #22's last PR (ADR-0013 Decision 9)."""
REFUSED_WITH_RECEIVERS: dict[str, Callable[[], QuerySet[Any]]] = {
    "venue-of-a-kiosk": CASES["venue-of-a-kiosk"],
}
"""Refused only when model signals have receivers (the MTI child is collected, not fast-deleted)."""


def ondelete_tables() -> tuple[type[Model], ...]:
    """Every on_delete coverage model whose table exists on this backend."""
    models: list[type[Model]] = [
        Hub, Spoke, Rim, Guard, Fallback, Loose, Artist, Album, Song, Venue, Market, Kiosk,
        DbHub, DbChild, DbGrandchild, DbNullable,
    ]  # fmt: skip
    if DbDefaultChild._meta.can_migrate(cast(Any, connection)):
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
        return (type(origin).__name__,)
    return type(origin).__name__, origin.model._meta.label, where_shape(origin.query.where)


@dataclass
class SignalLog:
    calls: list[tuple[Any, ...]] = field(default_factory=list)
    seen: list[Model] = field(default_factory=list)
    """Every instance ``pre_delete`` received."""

    def pre(self, sender: Any, instance: Model, using: str, origin: Any, **kwargs: Any) -> None:
        self.calls.append(self._call("pre_delete", sender, instance, using, origin))
        self.seen.append(instance)

    def post(self, sender: Any, instance: Model, using: str, origin: Any, **kwargs: Any) -> None:
        self.calls.append(self._call("post_delete", sender, instance, using, origin))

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


@contextlib.contextmanager
def connected(log: SignalLog | None) -> Generator[None]:
    """``log``'s receivers on ``pre_delete`` / ``post_delete`` for every sender (none for ``None``)."""
    if log is None:
        yield
        return
    uid = f"adelete-live-{next(_UIDS)}"
    signals.pre_delete.connect(log.pre, weak=False, dispatch_uid=f"{uid}-pre")
    signals.post_delete.connect(log.post, weak=False, dispatch_uid=f"{uid}-post")
    try:
        yield
    finally:
        signals.pre_delete.disconnect(dispatch_uid=f"{uid}-pre")
        signals.post_delete.disconnect(dispatch_uid=f"{uid}-post")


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


@dataclass(frozen=True)
class Pair:
    django: Side
    ours: Side
    seed: dict[str, list[tuple[Any, ...]]]

    @property
    def changed(self) -> bool:
        return self.django.rows != self.seed


# -- Django's side ---------------------------------------------------------------------------------
def _django_side(build: Callable[[], QuerySet[Any]], receivers: bool) -> Side:
    log = SignalLog() if receivers else None
    result = error = None
    with connected(log), transaction.atomic(using=ALIAS):
        with CaptureQueriesContext(connections[ALIAS]) as captured:
            try:
                result = build().delete()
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
    )


# -- our side --------------------------------------------------------------------------------------
class _Rollback(Exception):
    """Raised to roll our block back on purpose."""


async def _our_delete(build: Callable[[], QuerySet[Any]], recorder: Recorder) -> tuple[Any, Any]:
    from asyncopation import aq, observe

    with observe(recorder):
        try:
            return await aq(build()).adelete(), None
        except Exception as exc:
            return None, exc


async def _our_side(build: Callable[[], QuerySet[Any]], receivers: bool, mode: str) -> Side:
    from asyncopation.transaction import async_atomic

    log = SignalLog() if receivers else None
    recorder = Recorder()
    result: Any = None
    error: Any = None
    rows: dict[str, list[tuple[Any, ...]]] = {}
    with connected(log):
        if mode == "autocommit":
            result, error = await _our_delete(build, recorder)
            rows = await in_sync(table_rows)
        else:
            try:
                async with async_atomic(ALIAS):
                    result, error = await _our_delete(build, recorder)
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
    )


async def compare(name: str, *, receivers: bool = False, mode: str = "autocommit") -> Pair:
    """Case ``name`` through Django (rolled back) and through ``aq(qs).adelete()``."""
    return await compare_build(CASES[name], receivers=receivers, mode=mode)


async def compare_build(
    build: Callable[[], QuerySet[Any]], *, receivers: bool = False, mode: str = "autocommit"
) -> Pair:
    seed = await in_sync(table_rows)
    django = await in_sync(lambda: _django_side(build, receivers))
    ours = await _our_side(build, receivers, mode)
    return Pair(django, ours, seed)


# -- query counts in autocommit (both committed) -----------------------------------------------------
@dataclass(frozen=True)
class Counts:
    django: int
    ours: int
    django_controls: list[str]
    our_controls: list[str]


def _django_committed(build: Callable[[], QuerySet[Any]]) -> tuple[int, list[str]]:
    from harness.seed import reset

    with CaptureQueriesContext(connections[ALIAS]) as captured:
        build().delete()
    queries = list(captured.captured_queries)
    reset()  # back to the seed (new pks: rows are not compared here)
    return len(queries), django_controls(queries)


async def autocommit_counts(name: str) -> Counts:
    """Statements of a committed delete, BEGIN / COMMIT included, on both sides."""
    build = CASES[name]
    django_count, django_ctl = await in_sync(lambda: _django_committed(build))
    recorder = Recorder()
    await _our_delete(build, recorder)
    return Counts(django_count, len(recorder.started), django_ctl, observed_controls(recorder))


# -- other scenarios -------------------------------------------------------------------------------
@dataclass(frozen=True)
class Refusal:
    error: BaseException | None
    rows_unchanged: bool
    writes: list[str]
    """The statements other than SELECT our side sent (BEGIN, DELETE, UPDATE, ...)."""


async def refused(name: str, *, receivers: bool = False) -> Refusal:
    before = await in_sync(table_rows)
    recorder = Recorder()
    build = REFUSED_WITH_RECEIVERS[name] if receivers else REFUSED[name]
    with connected(SignalLog() if receivers else None):
        _result, error = await _our_delete(build, recorder)
    writes = [sql for sql in recorder.sqls if not sql.lstrip().upper().startswith("SELECT")]
    return Refusal(error, await in_sync(table_rows) == before, writes)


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
}
"""Root models of the generated deletes, the lookup that selects rows by name and the names."""


def build_spec(root: str, names: tuple[str, ...]) -> Callable[[], QuerySet[Any]]:
    model, lookup, _all = ROOTS[root]
    return lambda: cast(Any, model).objects.filter(**{lookup: list(names)})
