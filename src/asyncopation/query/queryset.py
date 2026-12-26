"""``aq()`` and the ``AsyncQuerySet`` composition wrapper (ADR-0006 Decisions 1, 2 and 4).

QuerySet building stays Django's: chaining methods are proxied and every QuerySet they return is
wrapped again, so user-defined QuerySet methods keep working. Evaluation is Asyncopation's own. A
coroutine method Django defines on ``QuerySet`` that is not implemented here yet raises
``NotImplementedError`` and never falls through to Django's ``sync_to_async`` version, and the
synchronous evaluators raise ``SyncEvaluationError`` instead of blocking the event loop.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import inspect
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Coroutine, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from django.db.models import Manager, QuerySet

from asyncopation._django import query as dq
from asyncopation._django.create import Base
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS, is_raising
from asyncopation._django.managers import BaseManager
from asyncopation._django.own_reads import read_version
from asyncopation._django.raw import RawQuerySet
from asyncopation._django.versions import caller_of
from asyncopation.deletion.api import delete_queryset
from asyncopation.engine.evaluate import evaluate_list
from asyncopation.engine.iterate import iterate
from asyncopation.engine.read import (
    evaluate_aggregate,
    evaluate_contains,
    evaluate_count,
    evaluate_earliest,
    evaluate_exists,
    evaluate_explain,
    evaluate_first,
    evaluate_get,
    evaluate_in_bulk,
    evaluate_last,
    evaluate_latest,
)
from asyncopation.errors import SyncEvaluationError
from asyncopation.query.raw import AsyncRawQuerySet
from asyncopation.relations.api import related_writes, relation_method, writes_relation
from asyncopation.relations.common import Write
from asyncopation.writes import api as writes

__all__ = [
    "AQ_MANAGER_HOOK",
    "AsyncQuerySet",
    "aq",
    "aq_base",
    "call_on_manager_queryset",
    "manager_queryset",
    "refuse_blocked",
    "wrap_result",
]

# The method a manager-level object (`AsyncObjects`, ADR-0009 Decision 7) defines on its type to
# hand `aq()` its bound manager; `query/objects.py` imports this module, not the other way round.
AQ_MANAGER_HOOK = "_asyncopation_aq_manager"

# Django's own coroutine methods (alist-like evaluators, aget, acreate, ...): ours replace them one by
# one; until then they must not reach `sync_to_async`. The scan is over the class, so a Django
# upgrade that adds one is blocked too.
# Async generators (`aiterator`) are not coroutine functions, so both predicates are needed.
_DJANGO_COROUTINES = frozenset(
    name
    for name, value in vars(QuerySet).items()
    if inspect.iscoroutinefunction(value) or inspect.isasyncgenfunction(value)
)

# Synchronous evaluators (ADR-0006 Decision 2) -> the coroutine to await instead.
_SYNC_EVALUATORS = {
    "get": "aget",
    "first": "afirst",
    "last": "alast",
    "earliest": "aearliest",
    "latest": "alatest",
    "count": "acount",
    "exists": "aexists",
    "contains": "acontains",
    "iterator": "aiterator",
    "aggregate": "aaggregate",
    "update": "aupdate",
    "delete": "adelete",
    "create": "acreate",
    "get_or_create": "aget_or_create",
    "update_or_create": "aupdate_or_create",
    "bulk_create": "abulk_create",
    "bulk_update": "abulk_update",
    "in_bulk": "ain_bulk",
    "explain": "aexplain",
}


# Evaluators whose async twin is not a coroutine.
_ITERATION_ADVICE = {"iterator": "use `async for` over aiterator() instead"}


# The writes only a related manager has (ADR-0021).
_RELATION_WRITES = frozenset({"add", "remove", "clear", "set"})


def _evaluation_error(name: str, hint: str | None = None) -> SyncEvaluationError:
    use = f"; await {hint}() instead" if hint else ""
    return SyncEvaluationError(f"{name} would run a blocking database query on the event loop{use}")


class AsyncQuerySet:
    """Wraps a Django QuerySet; created by :func:`aq`, never by hand."""

    # `_fresh`: the QuerySet came straight from a manager, so `all()` behaves as `Manager.all()`.
    # `_prefetched`: the cache was already filled when `aq()` wrapped it (a prefetched related
    # manager), so `all()` may share it; a cache `alist()` filled later is never shared.
    # Invariant: `_prefetched` implies `_fresh` (only `aq()` sets it, always with `fresh=True`).
    # `_manager`: the Manager `aq()` wrapped (None: a QuerySet). It has no queryset-only method
    # (`adelete`), and a related one adds its relation to `acreate()`.
    # `_base`: what `aq_base()` was given (None: `aq()`); its own version of a write is not called.
    __slots__ = ("_base", "_fresh", "_manager", "_prefetched", "_queryset")

    def __init__(
        self,
        queryset: Any,
        *,
        fresh: bool = False,
        prefetched: bool = False,
        manager: Any = None,
        base: Any = None,
    ) -> None:
        self._queryset = queryset
        self._base = base
        self._fresh = fresh
        self._prefetched = prefetched
        self._manager = manager

    @property
    def queryset(self) -> Any:
        """The wrapped Django QuerySet (unwrap before passing it to code that type-checks it)."""
        return self._queryset

    # -- evaluation -------------------------------------------------------------------------
    async def alist(self) -> list[Any]:
        """Evaluate the QuerySet and return the rows as a list.

        Fills the result cache of the wrapped QuerySet (``aq()`` cloned it, so the one you passed in
        is untouched; a manager's own fresh QuerySet is the exception, nobody else holds it); a
        second call returns the cache's rows without I/O, as Django's does. The list is a copy:
        changing it never changes the cache.
        """
        return await evaluate_list(self._queryset)

    def _own(self, name: str) -> Any:
        """The QuerySet or manager whose declared ``a<name>()`` runs instead of the port (ADR-0023 Decision 11)."""
        return read_version(self._manager, self._queryset, name, self._base)

    async def aget(self, *args: Any, **kwargs: Any) -> Any:
        """The one object matching the arguments; ``DoesNotExist`` / ``MultipleObjectsReturned`` as Django's ``get()``."""
        version = self._own("get")
        if version is not None:
            return await version.aget(*args, **kwargs)
        return await evaluate_get(self._queryset, args, kwargs)

    async def afirst(self) -> Any:
        """The first object (ordered by ``pk`` when the QuerySet has no ordering), or ``None``."""
        version = self._own("first")
        if version is not None:
            return await version.afirst()
        return await evaluate_first(self._queryset)

    async def acount(self) -> int:
        """The number of rows: the result cache's length when it is filled, else ``COUNT(*)``."""
        version = self._own("count")
        if version is not None:
            return await version.acount()
        return await evaluate_count(self._queryset)

    async def aexists(self) -> bool:
        """Whether the QuerySet has any row (a ``LIMIT 1`` query unless the result cache is filled)."""
        version = self._own("exists")
        if version is not None:
            return await version.aexists()
        return await evaluate_exists(self._queryset)

    async def alast(self) -> Any:
        """The last object (by ``pk`` when the QuerySet has no ordering), or ``None``."""
        version = self._own("last")
        if version is not None:
            return await version.alast()
        return await evaluate_last(self._queryset)

    async def aearliest(self, *fields: Any) -> Any:
        """The first object by ``fields``, or by the model's ``Meta.get_latest_by``."""
        version = self._own("earliest")
        if version is not None:
            return await version.aearliest(*fields)
        return await evaluate_earliest(self._queryset, fields)

    async def alatest(self, *fields: Any) -> Any:
        """The last object by ``fields``, or by the model's ``Meta.get_latest_by``."""
        version = self._own("latest")
        if version is not None:
            return await version.alatest(*fields)
        return await evaluate_latest(self._queryset, fields)

    async def acontains(self, obj: Any) -> bool:
        """Whether the QuerySet has ``obj`` (a ``LIMIT 1`` query unless the result cache is filled)."""
        version = self._own("contains")
        if version is not None:
            return await version.acontains(obj)
        return await evaluate_contains(self._queryset, obj)

    async def aaggregate(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """The aggregates over the rows, by name, as Django's ``aggregate()``."""
        version = self._own("aggregate")
        if version is not None:
            return await version.aaggregate(*args, **kwargs)
        return await evaluate_aggregate(self._queryset, args, kwargs)

    async def ain_bulk(self, id_list: Any = None, *, field_name: str = "pk") -> dict[Any, Any]:
        """The objects by ``field_name`` (a unique field): those of ``id_list``, or every one."""
        version = self._own("in_bulk")
        if version is not None:
            return await version.ain_bulk(id_list, field_name=field_name)
        return await evaluate_in_bulk(self._queryset, id_list, field_name)

    async def aexplain(self, *, format: str | None = None, **options: Any) -> str:
        """The database's EXPLAIN output for the query (``analyze=True`` runs it)."""
        version = self._own("explain")
        if version is not None:
            return await version.aexplain(format=format, **options)
        return await evaluate_explain(self._queryset, format, options)

    def adelete(self) -> Coroutine[Any, Any, tuple[int, dict[str, int]]]:
        """Delete the rows with Django's cascade rules, as ``QuerySet.delete()`` (ADR-0013): await
        it for the number of deleted rows and the count per model label. ``pre_delete`` /
        ``post_delete`` are sent with ``Signal.asend``.

        Checked when called, before the coroutine exists (ADR-0013 Decision 1): queryset-only, as
        in Django, so the wrapper of a manager (``aq(Model.objects)``) raises ``AttributeError``
        (``all()`` first; ``Model.aobjects`` has no ``adelete`` either). A QuerySet whose class overrides
        ``delete()`` (a soft delete) needs an ``adelete()`` marked with ``@asyncopation.async_override``, which
        is then called; without one, or with a ``_raw_delete()`` of its own, it raises ``NotImplementedError``."""
        if self._manager is not None or (
            self._base is not None and isinstance(self._base.source, BaseManager)
        ):
            raise AttributeError(
                "'AsyncQuerySet' of a manager has no adelete(): QuerySet.delete() is "
                "queryset-only, as Manager.delete does not exist; use aq(manager.all()).adelete()"
            )
        return delete_queryset(self._queryset, self._base, self._after_write)

    def acreate(self, **kwargs: Any) -> Coroutine[Any, Any, Any]:
        """Create an object, save it with an INSERT and return it, as ``create()`` (ADR-0014). Through
        the manager of a reverse foreign key or a generic relation (``aq(author.books)``) the relation
        is set; through a many-to-many manager the object is added to it, with ``through_defaults`` for the
        other fields of the through row.

        Checked when called: a model that overrides ``save()`` needs an async twin, ``asave()``, which is
        then called (see ``asyncopation.asave``), and so does a manager or QuerySet class that overrides
        ``create()``; without one it raises ``NotImplementedError``."""
        related = related_writes(self._manager)
        if related is not None:
            return self._relation_written(
                related.acreate(self._manager, self._queryset, self._raising_mode(), kwargs)
            )
        return writes.create(
            self._manager, self._queryset, self._raising_mode(), kwargs, self._base
        )

    def abulk_create(
        self,
        objs: Iterable[Any],
        batch_size: int | None = None,
        ignore_conflicts: bool = False,
        update_conflicts: bool = False,
        update_fields: Iterable[str] | None = None,
        unique_fields: Iterable[str] | None = None,
    ) -> Coroutine[Any, Any, list[Any]]:
        """Insert ``objs`` with one INSERT per batch, as ``bulk_create()``: neither ``save()`` nor the
        signals run, and MySQL does not give the new objects their automatic pks."""
        return writes.bulk_create(
            self._manager,
            self._queryset,
            objs,
            batch_size=batch_size,
            ignore_conflicts=ignore_conflicts,
            update_conflicts=update_conflicts,
            update_fields=update_fields,
            unique_fields=unique_fields,
            base=self._base,
        )

    def aupdate(self, **kwargs: Any) -> Coroutine[Any, Any, int]:
        """Update the rows in one statement, as ``update()``, and return how many it matched: neither
        ``save()`` nor the signals run. A QuerySet or manager class that overrides ``update()`` needs an
        async version, as for :meth:`acreate`."""
        return writes.update(self._manager, self._queryset, kwargs, self._after_write, self._base)

    def abulk_update(
        self, objs: Iterable[Any], fields: Iterable[str], batch_size: int | None = None
    ) -> Coroutine[Any, Any, int]:
        """Write ``fields`` of ``objs`` with one UPDATE per batch, in one transaction, as
        ``bulk_update()``: neither ``save()`` nor the signals run."""
        return writes.bulk_update(
            self._manager, self._queryset, objs, fields, batch_size, self._base
        )

    def aget_or_create(
        self, defaults: Mapping[str, Any] | None = None, **kwargs: Any
    ) -> Coroutine[Any, Any, tuple[Any, bool]]:
        """The object that matches ``kwargs``, created from them and ``defaults`` when there is none, as
        ``get_or_create()``: ``(object, created)``. An ``IntegrityError`` of the creation (another task
        was faster) is followed by a second read. Refuses what :meth:`acreate` refuses, and takes
        ``through_defaults`` as it does."""
        related = related_writes(self._manager)
        if related is not None:
            return self._relation_written(
                related.aget_or_create(
                    self._manager, self._queryset, self._raising_mode(), defaults, kwargs
                )
            )
        return writes.get_or_create(
            self._manager, self._queryset, self._raising_mode(), defaults, kwargs, self._base
        )

    def aupdate_or_create(
        self,
        defaults: Mapping[str, Any] | None = None,
        create_defaults: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> Coroutine[Any, Any, tuple[Any, bool]]:
        """Lock and update the object that matches ``kwargs`` with ``defaults``, or create it, as
        ``update_or_create()``: ``(object, created)``, in one transaction. Refuses what
        :meth:`acreate` refuses, and takes ``through_defaults`` as it does."""
        related = related_writes(self._manager)
        if related is not None:
            return self._relation_written(
                related.aupdate_or_create(
                    self._manager,
                    self._queryset,
                    self._raising_mode(),
                    defaults,
                    create_defaults,
                    kwargs,
                )
            )
        return writes.update_or_create(
            self._manager,
            self._queryset,
            self._raising_mode(),
            defaults,
            create_defaults,
            kwargs,
            self._base,
        )

    # -- the relation of a related manager (ADR-0021) -----------------------------------------
    def aadd(self, *objs: Any, **options: Any) -> Coroutine[Any, Any, None]:
        """Add ``objs`` to the relation of a related manager, as ``add()``: ``aq(book.tags).aadd(tag)``.
        A many-to-many manager also takes keys, and ``through_defaults=`` for the other fields of the
        through row; the managers of a reverse foreign key and a generic relation take ``bulk=``
        (``bulk=False`` saves each object)."""
        return self._write_relation("aadd", objs, options)

    def aremove(self, *objs: Any, **options: Any) -> Coroutine[Any, Any, None]:
        """Remove ``objs`` from the relation, as ``remove()``: the through rows are deleted, a nullable
        reverse foreign key becomes NULL (``AttributeError`` for one that is not nullable), and the
        objects of a generic relation are deleted. ``bulk=`` as for :meth:`aadd`."""
        return self._write_relation("aremove", objs, options)

    def aclear(self, *args: Any, **options: Any) -> Coroutine[Any, Any, None]:
        """Remove every object from the relation, as ``clear()``; see :meth:`aremove`."""
        return self._write_relation("aclear", args, options)

    def aset(self, *args: Any, **options: Any) -> Coroutine[Any, Any, None]:
        """``aset(objs, ...)``: make ``objs`` the objects of the relation, as ``set()``: what is missing is added, the rest
        removed, in one transaction; ``clear=True`` removes everything first. ``objs`` may be a QuerySet,
        which is read asynchronously. ``through_defaults=`` and ``bulk=`` as for :meth:`aadd`."""
        return self._write_relation("aset", args, options)

    def _write_relation(
        self, name: str, args: tuple[Any, ...], options: dict[str, Any]
    ) -> Coroutine[Any, Any, Any]:
        method = relation_method(self._manager, self._queryset, name)
        if method is None:  # a method of the user's own QuerySet class, or AttributeError
            return self.__getattr__(name)(*args, **options)
        given = {name: _unwrap(value) for name, value in options.items()}
        return self._relation_written(method(self._manager, *map(_unwrap, args), **given))

    async def _relation_written[T](self, write: Write[T]) -> T:
        """Run ``write``; the wrapper then reads the relation anew, as the manager it wraps does, also after
        an error."""
        try:
            result = await write()
        except BaseException:
            with contextlib.suppress(Exception):  # the error of the write is the one to raise
                self._read_anew()
            raise
        self._read_anew()
        return result

    def _read_anew(self) -> None:
        fresh = manager_queryset(self._manager.get_queryset(), manager=self._manager)
        self._queryset, self._prefetched = fresh._queryset, fresh._prefetched

    def _raising_mode(self) -> Any:
        """The fetch mode of the objects this wrapper makes: never one that reads on the event loop."""
        mode = dq.queryset_fetch_mode(self._queryset)
        return mode if is_raising(mode) else FETCH_RAISE_PEERS

    def _after_write(self) -> None:
        if not is_raising(dq.queryset_fetch_mode(self._queryset)):
            # The QuerySet was wrapped as it is because its cache was filled (an evaluated QuerySet,
            # a prefetched related manager); the write emptied that cache, so later reads go
            # through a raising clone instead of the caller's fetch mode.
            self._queryset = _raise_clone(self._queryset)
        self._prefetched = False

    async def __aiter__(self) -> AsyncIterator[Any]:
        """Iterate the rows: evaluates like :meth:`alist` (filling the result cache) first."""
        for obj in await self.alist():
            yield obj

    def aiterator(self, chunk_size: int = 2000) -> AsyncGenerator[Any]:
        """Iterate the rows without keeping them, ``chunk_size`` at a time, as Django's
        ``aiterator()``: always a new query, the result cache is neither read nor filled.

        The query's connection is held until the iteration ends. Leaving the loop early (``break``,
        an exception) leaves the close to the event loop's finalizer; close it at once with
        ``async with contextlib.aclosing(qs.aiterator()) as rows``. Inside ``async_atomic`` no other
        query can run on that database until then (``ConcurrentQueryError``); with
        ``prefetch_related()`` there, every row is fetched first and kept until the end instead, and
        other queries can run."""
        queryset = self._queryset
        if not is_raising(dq.queryset_fetch_mode(queryset)):
            queryset = _raise_clone(queryset)  # wrapped as it was, for its filled cache
        return iterate(queryset, chunk_size)

    # -- synchronous evaluators are refused ---------------------------------------------------
    def __iter__(self) -> Any:
        raise _evaluation_error("iterating an aq() QuerySet", "alist")

    def __len__(self) -> int:
        raise _evaluation_error("len() of an aq() QuerySet", "acount")

    def __bool__(self) -> bool:
        raise _evaluation_error("bool() of an aq() QuerySet", "aexists")

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, slice):
            if key.step:  # Django evaluates the QuerySet to apply a step
                raise _evaluation_error("slicing an aq() QuerySet with a step", "alist")
            return _wrap(
                self._queryset[key],
                own_method=type(self._queryset).__getitem__ in _DJANGO_FUNCTIONS,
            )
        raise _evaluation_error("indexing an aq() QuerySet", "aget")

    def __reduce__(self) -> Any:
        # QuerySet.__getstate__ evaluates the QuerySet (blocking I/O), so pickling is refused.
        raise _evaluation_error("pickling an aq() QuerySet")

    def all(self) -> AsyncQuerySet:
        """A new wrapper over a clone. Straight from a manager it behaves as ``Manager.all()``,
        which returns ``get_queryset()`` unchained: the pending sticky filter is kept, and a
        prefetched cache is returned as it is (``aq(t.books).all().alist()`` makes no statement),
        but only once: the result is an ordinary wrapper, so its own ``all()`` is a new unevaluated
        QuerySet, as Django's ``t.books.all().all()`` is. A cache that ``alist()`` filled is not
        shared: ``all()`` is always a new unevaluated QuerySet.

        ``copy.copy`` differs on purpose: it is an unevaluated clone that drops a prefetched cache,
        so a copy of a prefetched wrapper queries where its ``all()`` reads the cache."""
        if self._prefetched:
            return AsyncQuerySet(self._queryset)
        wrapped = _wrap(
            self._queryset.all(), own_method=type(self._queryset).all in _DJANGO_FUNCTIONS
        )
        if self._fresh:
            dq.copy_filter_sticky(wrapped.queryset, self._queryset)
        return wrapped

    def __copy__(self) -> AsyncQuerySet:
        # A clone (copy.copy would evaluate the QuerySet) that keeps FETCH_RAISE_PEERS and the
        # pending sticky filter, like the wrapper it copies.
        return AsyncQuerySet(_raise_clone(self._queryset), fresh=self._fresh, manager=self._manager)

    def __deepcopy__(self, memo: dict[int, Any]) -> AsyncQuerySet:
        return AsyncQuerySet(
            _wrap(copy.deepcopy(self._queryset, memo)).queryset,
            fresh=self._fresh,
            manager=self._manager,
        )

    # -- combining ----------------------------------------------------------------------------
    def __or__(self, other: Any) -> AsyncQuerySet:
        return _wrap(
            self._queryset | _unwrap(other),
            self,
            other,
            own_method=type(self._queryset).__or__ in _DJANGO_FUNCTIONS,
        )

    def __and__(self, other: Any) -> AsyncQuerySet:
        return _wrap(
            self._queryset & _unwrap(other),
            self,
            other,
            own_method=type(self._queryset).__and__ in _DJANGO_FUNCTIONS,
        )

    def __xor__(self, other: Any) -> AsyncQuerySet:
        return _wrap(
            self._queryset ^ _unwrap(other),
            self,
            other,
            own_method=type(self._queryset).__xor__ in _DJANGO_FUNCTIONS,
        )

    def __repr__(self) -> str:
        # QuerySet.__repr__ evaluates self[:21]; this one never touches the database.
        return f"<AsyncQuerySet of {self._queryset.model._meta.label} using {self._queryset.db!r}>"

    # -- proxying -----------------------------------------------------------------------------
    if TYPE_CHECKING:  # `__getattr__` runs it: a QuerySet class may have a `raw()` of its own

        def raw(
            self,
            raw_query: str,
            params: Any = (),
            translations: dict[str, str] | None = None,
            using: str | None = None,
        ) -> AsyncRawQuerySet: ...

    def __getattr__(self, name: str) -> Any:
        if name == "_queryset" or (name.startswith("__") and name.endswith("__")):
            # Not proxied: protocol lookups (copy, pickle) and an instance without its slot yet
            # must not recurse into the QuerySet.
            raise AttributeError(name)
        refuse_blocked(name)
        if name in _RELATION_WRITES and writes_relation(self._manager, name):
            raise _evaluation_error(f"{name}() of a related manager", f"a{name}")
        attribute = getattr(self._queryset, name)
        if callable(attribute) and not isinstance(attribute, type):
            return _proxy(attribute, self)
        return attribute


def refuse_blocked(name: str) -> None:
    """Raise for a name of the blocking tables (ADR-0006 Decision 2), also used by ``aobjects``
    (ADR-0009 Decision 3): sync evaluators and Django's coroutines that are not implemented."""
    if name in _ITERATION_ADVICE:
        raise SyncEvaluationError(
            f"QuerySet.{name}() would run a blocking database query on the event loop; "
            f"{_ITERATION_ADVICE[name]}"
        )
    if name in _SYNC_EVALUATORS:
        raise _evaluation_error(f"QuerySet.{name}()", _SYNC_EVALUATORS[name])
    if name in _DJANGO_COROUTINES:
        raise NotImplementedError(f"AsyncQuerySet.{name}() is not implemented yet")


# Every name `refuse_blocked` raises for: `aobjects` refuses them before reading the manager.
BLOCKED_NAMES = frozenset().union(_ITERATION_ADVICE, _SYNC_EVALUATORS, _DJANGO_COROUTINES)


# The functions Django defines on QuerySet: a method (a bound method's function, or the class
# attribute for an operator, all() or slicing) that is one of them is not an override or a
# user-defined method.
_DJANGO_FUNCTIONS = frozenset(v for v in vars(QuerySet).values() if inspect.isfunction(v))


def _proxy(method: Any, owner: AsyncQuerySet) -> Any:
    # Only Django's own methods are known to return a fresh clone; a user-defined one (an override
    # included) may return any QuerySet, such as one it stores.
    own = getattr(method, "__func__", None) in _DJANGO_FUNCTIONS

    @functools.wraps(method)
    def call(*args: Any, **kwargs: Any) -> Any:
        return _call(method, owner, own, args, kwargs)

    return call


def _call(method: Any, owner: AsyncQuerySet, own: bool, args: Any, kwargs: dict[str, Any]) -> Any:
    # Django never receives a wrapper: ``none().union(aq_qs)`` returns the argument itself, and
    # it would hand the wrapper back as if it were a QuerySet.
    result = method(
        *(_unwrap(value) for value in args),
        **{key: _unwrap(value) for key, value in kwargs.items()},
    )
    return _wrap(result, owner, *args, *kwargs.values(), own_method=own)


def call_on_manager_queryset(manager: Any, name: str, args: Any, kwargs: dict[str, Any]) -> Any:
    """``aq(manager).<name>(*args, **kwargs)`` without building a proxy function: the call a
    manager-level copied QuerySet method makes (ADR-0009 Decision 4). The name has passed
    :func:`refuse_blocked` already."""
    wrapper = aq(manager)
    attribute = getattr(wrapper._queryset, name)
    if not callable(attribute) or isinstance(attribute, type):
        return getattr(wrapper, name)(*args, **kwargs)
    own = getattr(attribute, "__func__", None) in _DJANGO_FUNCTIONS
    return _call(attribute, wrapper, own, args, kwargs)


def _unwrap(value: Any) -> Any:
    # Not an `AsyncRawQuerySet`: Django's `__in` lookup iterates a RawQuerySet, which would run it synchronously.
    return value._queryset if isinstance(value, AsyncQuerySet) else value


def _wrap(value: Any, *operands: Any, own_method: bool = True) -> Any:
    """Re-wrap what a proxied method returned. Django's chaining methods hand back a fresh clone,
    so a ``FETCH_RAISE_PEERS`` result is wrapped as it is; any other QuerySet (Django's
    ``FETCH_RAISE`` included) is cloned into that mode, and so is anything a user-defined method
    (``own_method=False``) returned: it may be a QuerySet that the method stores.

    A result that IS one of ``operands`` (wrappers or QuerySets: the receiver or an argument) is
    cloned whatever its mode: ``none() | qs`` and ``none().union(qs)`` return ``qs`` itself, and a
    user-defined method may return its receiver or an argument, so wrapping it as it is would let
    ``alist()`` fill a QuerySet someone else holds. The one exception is a result whose cache is
    already filled (a prefetched related manager, a wrapper that ``alist()`` filled, a stored
    QuerySet a user method returns): Django returns that same QuerySet and evaluating it makes no
    statement (``cached | none() is cached``), so the result shares it; ``alist()`` only reads that
    cache. The result is an ordinary wrapper, so its own ``all()`` re-queries as Django's does."""
    if isinstance(value, RawQuerySet):
        return AsyncRawQuerySet(value)
    if not isinstance(value, QuerySet):
        return value
    operands_held = [operand for operand in operands if value is _unwrap(operand)]
    if dq.cached_result(value) is not None:
        return AsyncQuerySet(value)
    if operands_held or not own_method or dq.queryset_fetch_mode(value) is not FETCH_RAISE_PEERS:
        return AsyncQuerySet(_raise_clone(value))
    return AsyncQuerySet(value)


def _raise_clone(queryset: Any) -> Any:
    """A ``FETCH_RAISE_PEERS`` clone of ``queryset`` that keeps its pending sticky-filter state.

    ``QuerySet.fetch_mode()`` is a chain, which consumes ``query.filter_is_sticky``; ``t.books.all()``
    followed by ``.filter(tags__name=x)`` must behave as it does without the clone.
    """
    clone = queryset.fetch_mode(FETCH_RAISE_PEERS)
    dq.copy_filter_sticky(clone, queryset)
    return clone


def aq(obj: Any) -> AsyncQuerySet:
    """Wrap a QuerySet or Manager (related managers included) for asynchronous evaluation.

    ``aq(aq(x))`` is ``aq(x)``. The QuerySet gets ``FETCH_RAISE_PEERS`` (ADR-0010 Decision 1) so
    attribute access never does synchronous I/O, and the instances of one evaluation are peers that
    ``afetch()`` can load together. A real ``Manager``'s own fresh ``get_queryset()`` result is switched in place,
    because ``QuerySet.fetch_mode()`` would clone it and a clone consumes the pending sticky filter
    of a many-to-many related manager (``aq(tag.books).filter(tags__name=x)`` would then differ
    from Django's). This assumes ``Manager.get_queryset()`` returns a fresh QuerySet, as Django's
    and related managers do; one that is already in a raising mode (Django's ``FETCH_RAISE`` or
    ``FETCH_RAISE_PEERS``) may be shared and is cloned.
    Everything else (a QuerySet you pass, or what a duck-typed ``get_queryset()`` returns) may be
    shared, so it is cloned and never touched; the clone keeps the sticky state. The one exception
    is a QuerySet whose result cache is filled (a related manager after ``prefetch_related``): it is
    wrapped as it is, because ``alist()`` only reads that cache. A ``RawQuerySet`` gets an
    :class:`AsyncRawQuerySet`; the annotation does not say so, because an overload for it would cost every argument
    of type ``Any`` its return type (``aq(qs).raw(...)`` is typed).
    """
    if isinstance(obj, AsyncQuerySet):
        return obj
    if isinstance(obj, (RawQuerySet, AsyncRawQuerySet)):
        wrapped: Any = obj if isinstance(obj, AsyncRawQuerySet) else AsyncRawQuerySet(obj)
        return wrapped
    if isinstance(obj, Manager):
        return manager_queryset(obj.get_queryset(), manager=obj)
    # The manager-level `aobjects` object (ADR-0009 Decision 7), found on its type: its instance
    # `__getattr__` proxies a manager and must not be asked.
    bound_manager = getattr(type(obj), AQ_MANAGER_HOOK, None)
    if bound_manager is not None:
        return aq(bound_manager(obj))
    from_source = not isinstance(obj, QuerySet) and hasattr(obj, "get_queryset")
    queryset = obj.get_queryset() if from_source else obj
    _require_queryset(queryset)
    # A `BaseManager.from_queryset(...)` manager that is no `Manager` has no `delete()` either.
    manager = obj if from_source and isinstance(obj, BaseManager) else None
    if dq.cached_result(queryset) is not None:
        return AsyncQuerySet(queryset, manager=manager)
    return AsyncQuerySet(_raise_clone(queryset), manager=manager)


def aq_base(obj: Any, *, behind: type | None = None) -> AsyncQuerySet:
    """The base implementation of the reads and writes, for an ``@async_override`` method of a QuerySet or manager class
    to call where the synchronous one calls ``super()``::

        class SluggedQuerySet(models.QuerySet):
            def create(self, **kwargs):
                return super().create(slug=slugify(kwargs["title"]), **kwargs)

            @async_override
            async def acreate(self, **kwargs):
                return await aq_base(self).acreate(slug=slugify(kwargs["title"]), **kwargs)

    ``acreate()`` is that of the next class behind the one the call is written in, as with ``super()``; from a
    manager's method it then goes on to the QuerySet class; at the end stands Asyncopation's implementation.
    ``behind`` names the class for a call from outside: ``aq_base(qs, behind=SluggedQuerySet)`` is
    ``super(SluggedQuerySet, qs)``. Everything else, and what a chained method such as ``filter()`` returns, is as
    with :func:`aq`. A method raises ``NotImplementedError`` when it would skip an override that has no async
    version, or a version because the call is written in none of the classes and names none."""
    if isinstance(obj, BaseManager):
        wrapper = aq(obj.get_queryset())
    elif isinstance(obj, QuerySet):
        wrapper = aq(obj)
    else:
        raise TypeError(f"aq_base() takes a QuerySet or a manager, not {type(obj).__name__}")
    caller = caller_of(sys._getframe(1), type(obj).__mro__, behind)
    return AsyncQuerySet(wrapper._queryset, base=Base(obj, caller))


def manager_queryset(queryset: Any, *, manager: Any = None) -> AsyncQuerySet:
    """Wrap a real ``Manager``'s own fresh ``get_queryset()`` result (or Django's ``all()``, which
    returns it unchained): ``FETCH_RAISE_PEERS`` is set in place (ADR-0006 Decision 4, ADR-0010
    Decision 1); a QuerySet that is already in a raising mode (Django's ``FETCH_RAISE`` or
    ``FETCH_RAISE_PEERS``) may be shared and is cloned; a filled cache is wrapped as it is."""
    _require_queryset(queryset)
    if dq.cached_result(queryset) is not None:
        return AsyncQuerySet(queryset, fresh=True, prefetched=True, manager=manager)
    if is_raising(dq.queryset_fetch_mode(queryset)):
        return AsyncQuerySet(_raise_clone(queryset), fresh=True, manager=manager)
    dq.set_fetch_mode(queryset, FETCH_RAISE_PEERS)
    return AsyncQuerySet(queryset, fresh=True, manager=manager)


def wrap_result(value: Any) -> Any:
    """Re-wrap what a user-defined method returned (ADR-0006 Decision 4): a QuerySet is cloned into
    ``FETCH_RAISE_PEERS`` unless its cache is filled; anything else is returned as it is."""
    return _wrap(value, own_method=False)


def _require_queryset(value: Any) -> None:
    if not isinstance(value, QuerySet):
        raise TypeError(f"aq() takes a QuerySet or a Manager, not {type(value).__name__}")
