"""Accessors for the QuerySet and compiler internals the evaluation engine reads (ADR-0002, 0007),
and the ``from_db`` bindings it materializes with.

Every private attribute and non-public symbol the engine needs goes through here, so a Django
upgrade breaks in one place. Nothing in this module runs I/O: the compiler is only asked about
state that ``as_sql()`` has already computed.
"""

# Ported from django/db/models/query.py::QuerySet.get, QuerySet.first, RelatedPopulator.populate, ValuesIterable.__iter__, NamedValuesListIterable.__iter__ @ 6.1.3
# Changes: the part of get() / first() before the evaluation, without `connections[...]` (get_clone,
# first_queryset), and get()'s part after it (get_result); see engine/read.py and engine/cores.py
# (get_core) for the evaluation. Of the two `values` iterables only the names of a row are here (values_names),
# read by engine/materialize.py. RelatedPopulator.populate (`_populate`) is
# installed only on the populators of a model that overrides from_db() (deprecated or not), and a
# None that from_db() returns is not added to the peers list: Django's raises TypeError
# (`weak_ref(None)`) under a mode that tracks peers, while the None passes through, cached on the
# parent, under one that does not (#15, ADR-0006 Decision 4). Otherwise identical (an AST test pins
# it against Django's).

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from enum import Enum
from functools import partial
from typing import Any
from weakref import ref as weak_ref

from django.db import NotSupportedError
from django.db.models import Model, QuerySet
from django.db.models.query import (
    MAX_GET_RESULTS,  # ty: ignore[missing-module-member] - missing from django-types
    FlatValuesListIterable,
    ModelIterable,
    NamedValuesListIterable,
    RawQuerySet,
    ValuesIterable,
    ValuesListIterable,
    _get_from_db,  # ty: ignore[missing-module-member] - missing from django-types
    get_related_populators,  # ty: ignore[missing-module-member] - missing from django-types
)
from django.db.models.sql.compiler import SQLAggregateCompiler
from django.db.models.sql.constants import GET_ITERATOR_CHUNK_SIZE
from django.db.models.utils import create_namedtuple_class  # ty: ignore[missing-module-member] - missing from django-types
from django.utils.connection import ConnectionDoesNotExist

from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation._django.instances import plain_from_db
from asyncopation._django.release import AFTER_6_1

__all__ = [
    "MAX_GET_RESULTS",
    "ConnectionDoesNotExist",
    "IterableKind",
    "annotation_col_map",
    "bulk_batch_size",
    "cached_result",
    "chunks",
    "clone_query",
    "col_count",
    "compile_copy",
    "copy_filter_sticky",
    "does_not_exist",
    "drop_extra",
    "first_queryset",
    "from_db_callable",
    "get_clone",
    "get_limit",
    "get_result",
    "has_extra_select",
    "iterable_kind",
    "klass_info",
    "known_related_objects",
    "limit_results",
    "namedtuple_class",
    "own_clone",
    "pending_prefetch",
    "prefetch_lookups",
    "queryset_fetch_mode",
    "queryset_fields",
    "raise_on_fetch",
    "related_populators",
    "runs_a_query",
    "select",
    "select_for_update",
    "selected_names",
    "set_cached_result",
    "set_fetch_mode",
    "set_peers",
    "set_prefetch_done",
    "supports_select_for_update_with_limit",
    "values_names",
]


class IterableKind(Enum):
    """Which of Django's result iterables a QuerySet uses (decided by exact class identity)."""

    MODEL = "model"
    VALUES = "values"
    VALUES_LIST = "values_list"
    FLAT = "flat"
    NAMED = "named"


_KINDS = {
    ModelIterable: IterableKind.MODEL,
    ValuesIterable: IterableKind.VALUES,
    ValuesListIterable: IterableKind.VALUES_LIST,
    FlatValuesListIterable: IterableKind.FLAT,
    NamedValuesListIterable: IterableKind.NAMED,
}


def iterable_kind(queryset: Any) -> IterableKind:
    """Classify ``queryset._iterable_class``; subclasses and other iterables are unsupported."""
    cls = queryset._iterable_class
    try:
        return _KINDS[cls]
    except KeyError:
        raise NotImplementedError(
            f"asyncopation cannot evaluate a QuerySet whose iterable class is {cls.__qualname__}"
        ) from None


def cached_result(queryset: Any) -> list[Any] | None:
    return queryset._result_cache


def set_cached_result(queryset: Any, result: list[Any]) -> None:
    queryset._result_cache = result


def pending_prefetch(queryset: Any) -> tuple[Any, ...]:
    """The ``prefetch_related`` lookups ``QuerySet._fetch_all`` still has to run, if any."""
    return () if queryset._prefetch_done else queryset._prefetch_related_lookups


def runs_a_query(value: Any) -> bool:
    """Whether iterating ``value`` is a synchronous query: a QuerySet or RawQuerySet without its rows, or
    with ``prefetch_related`` lookups that have not run."""
    if not isinstance(value, (QuerySet, RawQuerySet)):
        return False
    return cached_result(value) is None or bool(pending_prefetch(value))


def prefetch_lookups(queryset: Any) -> tuple[Any, ...]:
    """Every ``prefetch_related`` lookup of the QuerySet (``aiterator()`` runs them for each chunk)."""
    return queryset._prefetch_related_lookups


def set_prefetch_done(queryset: Any) -> None:
    queryset._prefetch_done = True


def queryset_fetch_mode(queryset: Any) -> Any:
    return queryset._fetch_mode


def set_fetch_mode(queryset: Any, mode: Any) -> None:
    """Set the fetch mode in place (``QuerySet.fetch_mode`` would clone and consume a sticky filter)."""
    queryset._fetch_mode = mode


def raise_on_fetch(queryset: Any) -> Any:
    """Make an engine-built clone ``FETCH_RAISE_PEERS`` in place (it saves one clone: the clone is
    ours, never shared) and return it.

    The wrapper may share a filled-cache QuerySet in a user fetch mode (ADR-0006), and a clone of it
    inherits that mode; the instances the engine itself loads must never lazy-load synchronously
    (ADR-0010 Decision 1: they are peers of each other, as ``alist()`` instances are).
    """
    set_fetch_mode(queryset, FETCH_RAISE_PEERS)
    return queryset


def copy_filter_sticky(target: Any, source: Any) -> None:
    """Give ``target``'s Query the pending sticky-filter flag of ``source``'s (``QuerySet._chain``)."""
    target.query.filter_is_sticky = source.query.filter_is_sticky


def compile_copy(queryset: Any) -> Any:
    """A private copy of the QuerySet's Query to compile: ``as_sql()`` mutates the Query it runs on
    (combined queries gain ``__orderbycol<N>`` annotations), and concurrent evaluations of one
    QuerySet must not see each other's. ``Query.clone()`` shares the ``selected`` dict between the
    copies, and compiling adds the ``__orderbycol<N>`` entries to it: it is copied here, or the
    clone's combined queries (which lack those annotations) would no longer match it."""
    return clone_query(queryset.query)


def clone_query(query: Any) -> Any:
    """``query.clone()`` with its own ``selected`` dict (``Query.clone()`` shares it with the original,
    and compiling or ``exists()`` / ``get_aggregation`` add entries to it)."""
    clone = query.clone()
    if clone.selected:
        clone.selected = dict(clone.selected)
    return clone


def queryset_fields(queryset: Any) -> Any:
    return queryset._fields


def known_related_objects(queryset: Any) -> Any:
    return queryset._known_related_objects


def values_names(query: Any) -> list[str]:
    """The key names of a ``values()`` row (``ValuesIterable.__iter__``, Django 6.1).

    Must be read from the Query BEFORE ``as_sql()``: compiling a combined query ordered by a column
    that is not selected adds ``__orderbycol<N>`` annotations to it, which are not row keys.
    """
    if query.selected:
        return list(query.selected)
    # extra(select=...) cols are always at the start of the row.
    extra, annotations = selected_names(query)
    return [*extra, *query.values_select, *annotations]


def selected_names(query: Any) -> tuple[Any, Any]:
    """The names ``extra(select=...)`` and ``annotate()`` select. After 6.1 the first are annotations too,
    which Django tells apart (``Query.extra_select`` is empty there, and warns)."""
    if AFTER_6_1:
        # Not in the ledger, whose drift test reads the locked 6.1: the function came with Django's next minor.
        return query._partition_extra_annotation_select()
    return query.extra_select, query.annotation_select


def drop_extra(query: Any) -> None:
    """``query.extra = {}``, a line Django has only in 6.1: the attribute cannot be set after it."""
    if not AFTER_6_1:
        query.extra = {}


def namedtuple_class(*names: str) -> Any:
    return create_namedtuple_class(*names)


def select(compiler: Any) -> Any:
    return compiler.select


def klass_info(compiler: Any) -> Any:
    return compiler.klass_info


def annotation_col_map(compiler: Any) -> Any:
    return compiler.annotation_col_map


def col_count(compiler: Any) -> int:
    return compiler.col_count


def has_extra_select(compiler: Any) -> bool:
    # Set by `pre_sql_setup()`, which every compiler runs except SQLAggregateCompiler (the outer query
    # of a subquery count: its `as_sql` selects the aggregates only). Django reads it for MULTI only.
    if isinstance(compiler, SQLAggregateCompiler):
        return False
    return bool(compiler.has_extra_select)


def from_db_callable(model_cls: Any, fetch_mode: Any, init_list: list[str]) -> Any:
    """``model_cls.from_db`` with the fetch mode bound, as ``ModelIterable`` binds it.

    A plain model's instances are built without ``Model.__init__`` (:func:`plain_from_db`, ADR-0017)
    from rows that hold the fields ``init_list``; the rest is about every other model.

    Django binds a ``from_db()`` override that does not accept ``fetch_mode`` (deprecated in 6.1)
    without it, so its instances keep ``ModelState``'s default ``FETCH_ONE``: under ``aq()`` a
    lazy access would then raise ``SynchronousOnlyOperation`` instead of ``FieldFetchBlocked``.
    Such a binding is wrapped to set the QuerySet's mode on each instance, replacing a mode the
    override set itself (a deliberate divergence from Django, ADR-0006 Decision 4); Django's own
    binding (a ``partial``) is returned as it is, including for an override that accepts the mode
    but does not pass it on. Remove with ``RemovedInDjango2028Warning``.
    """
    plain = plain_from_db(model_cls, fetch_mode, init_list)
    if plain is not None:
        return plain
    return _with_fetch_mode(_get_from_db(model_cls, fetch_mode), fetch_mode)


def related_populators(klass_info_: Any, select_: Any, db: str, fetch_mode: Any) -> list[Any]:
    """The ``select_related`` populators, with each ``from_db`` bound as in
    :func:`from_db_callable` and the ported ``populate`` on those of a ``from_db()`` override,
    nested populators included."""
    populators = get_related_populators(klass_info_, select_, db, fetch_mode)
    _adapt_populators(populators, fetch_mode)
    return populators


def _adapt_populators(populators: list[Any], fetch_mode: Any) -> None:
    """Give each populator, nested ones included, the ``from_db`` of a plain model (ADR-0017) or one
    that sets ``fetch_mode`` on a deprecated binding's instances and, for a model that overrides ``from_db()``, the ported
    ``populate`` that keeps a None out of the peers list."""
    for populator in populators:
        populator.from_db = plain_from_db(
            populator.model_cls, fetch_mode, populator.init_list
        ) or _with_fetch_mode(populator.from_db, fetch_mode)
        if _overrides_from_db(populator.model_cls):
            # An override (deprecated or not) may return None, which must not become a peer.
            populator.populate = partial(_populate, populator)
        _adapt_populators(populator.related_populators, fetch_mode)


def _overrides_from_db(model_cls: Any) -> bool:
    """Whether ``model_cls`` overrides ``Model.from_db`` (only an override can return None)."""
    return getattr(model_cls.from_db, "__func__", None) is not Model.from_db.__func__


def _populate(self: Any, row: Any, from_obj: Any) -> None:
    """``RelatedPopulator.populate`` of a model that overrides ``from_db()``: a None it returns is
    cached on the parent without becoming a peer (see the port header)."""
    if self.reorder_for_init:
        obj_data = self.reorder_for_init(row)
    else:
        obj_data = row[self.cols_start : self.cols_end]
    if obj_data[self.pk_idx] is None:
        obj = None
    else:
        obj = self.from_db(
            self.db,
            self.init_list,
            obj_data,
        )
        if self.fetch_mode.track_peers and obj is not None:
            self.peers.append(weak_ref(obj))
            obj._state.peers = self.peers
        for rel_iter in self.related_populators:
            rel_iter.populate(row, obj)
    self.local_setter(from_obj, obj)
    if obj is not None:
        self.remote_setter(obj, from_obj)


def _with_fetch_mode(from_db: Any, fetch_mode: Any) -> Any:
    # `_get_from_db` returns `partial(from_db, fetch_mode=...)` unless the override does not
    # accept the mode (tests/unit/django_drift pins both shapes).
    if isinstance(from_db, partial):
        return from_db
    return _legacy_from_db(from_db, fetch_mode)


def _legacy_from_db(from_db: Callable[..., Any], fetch_mode: Any) -> Callable[..., Any]:
    def bound(db: str, field_names: Any, values: Any) -> Any:
        instance = from_db(db, field_names, values)
        state = getattr(instance, "_state", None)  # an override may return None, as Django allows
        if state is not None:
            state.fetch_mode = fetch_mode
        return instance

    return bound


def set_peers(instance: Any, peers: list[Any]) -> None:
    instance._state.peers = peers


def get_clone(queryset: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    """The QuerySet ``QuerySet.get`` evaluates, before the limit (Django 6.1, up to ``num = len(clone)``)."""
    query = queryset.query
    if query.combinator and (args or kwargs):
        raise NotSupportedError(
            f"Calling QuerySet.get(...) with filters after {query.combinator}() is not supported."
        )
    # `get()` calls `self._chain()` here, not `all()`
    clone = (
        queryset._chain()
        if query.combinator
        else own_clone(queryset.filter(*args, **kwargs), queryset)
    )
    if query.can_filter() and not query.distinct_fields:
        clone = clone.order_by()
    return raise_on_fetch(clone)


def get_limit(clone: Any, *, supports_limit: bool | None) -> int | None:
    """Set ``get()``'s ``MAX_GET_RESULTS`` limit on ``clone`` unless it selects for update on a
    backend without ``supports_select_for_update_with_limit`` (``supports_limit`` is that feature,
    read by the caller from the compile-only wrapper only for a select-for-update clone); the limit."""
    limit = None
    if not select_for_update(clone) or supports_limit:
        limit = MAX_GET_RESULTS
    if limit is not None:
        limit_results(clone, limit)
    return limit


def does_not_exist(model: Any) -> Exception:
    """The ``DoesNotExist`` Django's ``get()`` raises for no row of ``model``, with its message."""
    return model.DoesNotExist(f"{model._meta.object_name} matching query does not exist.")


def get_result(model: Any, rows: list[Any], limit: int | None) -> Any:
    """``get()`` after ``num = len(clone)``: the one object, or Django's ``DoesNotExist`` /
    ``MultipleObjectsReturned`` with its messages."""
    num = len(rows)
    if num == 1:
        return rows[0]
    if not num:
        raise does_not_exist(model)
    returned = num if not limit or num < limit else f"more than {limit - 1}"
    raise model.MultipleObjectsReturned(
        f"get() returned more than one {model._meta.object_name} -- it returned {returned}!"
    )


def own_clone(clone: Any, shared: Any) -> Any:
    """``clone``, or a ``_chain()`` of ``shared`` if a QuerySet subclass returned ``shared`` itself:
    the engine mutates its clones and must never touch the wrapper's own QuerySet."""
    return shared._chain() if clone is shared else clone


def supports_select_for_update_with_limit(wrapper: Any) -> bool:
    """``connections[alias].features.supports_select_for_update_with_limit`` of the compile-only
    ``wrapper`` (it carries the real server's features once the alias is open)."""
    return bool(wrapper.features.supports_select_for_update_with_limit)


def bulk_batch_size(wrapper: Any, fields: Any, count: int) -> int:
    """``connections[alias].ops.bulk_batch_size(fields, objs)`` of the compile-only ``wrapper`` for
    ``count`` objects (Django reads only ``len(objs)``, the fields and settings or class attributes:
    no I/O)."""
    return int(wrapper.ops.bulk_batch_size(list(fields), range(count)))


def select_for_update(queryset: Any) -> bool:
    return bool(queryset.query.select_for_update)


def limit_results(queryset: Any, high: int) -> None:
    """``clone.query.set_limits(high=high)``: ``get()`` mutates its own clone."""
    queryset.query.set_limits(high=high)


def first_queryset(queryset: Any) -> Any:
    """The QuerySet ``QuerySet.first`` slices: ordered by ``pk`` when it has no ordering."""
    if queryset.ordered or not queryset.query.default_ordering:
        return queryset
    queryset._check_ordering_first_last_queryset_aggregation(method="first")
    return raise_on_fetch(own_clone(queryset.order_by("pk"), queryset))


def chunks(pk_list: Sequence[Any]) -> Iterator[Sequence[Any]]:
    """``pk_list`` in slices of ``GET_ITERATOR_CHUNK_SIZE`` (100), as ``DeleteQuery.delete_batch``
    and ``UpdateQuery.update_batch`` iterate it (none for an empty list)."""
    for offset in range(0, len(pk_list), GET_ITERATOR_CHUNK_SIZE):
        yield pk_list[offset : offset + GET_ITERATOR_CHUNK_SIZE]
