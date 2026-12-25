"""The pure halves of Django's deletion (ADR-0013 Decisions 3, 6 and 8).

``QuerySet._raw_delete`` and ``DeleteQuery.delete_batch`` / ``do_query`` build ``DeleteQuery``
objects and run ``execute_sql(ROW_COUNT)``; the generators in ``engine/write.py`` yield those
statements as requests, and this module builds the queries. ``CollectorState`` is Django's
``Collector`` without its I/O (``collect`` and ``delete`` are the cores of
``asyncopation.deletion``), ``classify_on_delete`` recognises the built-in ``on_delete`` handlers
and ``delete_query_of`` is the preamble of ``QuerySet.delete``. No request, no ``await``.
"""

# Ported from django/db/models/query.py::QuerySet._raw_delete, QuerySet.delete @ 6.1.3
# Ported from django/db/models/sql/subqueries.py::DeleteQuery.delete_batch, DeleteQuery.do_query @ 6.1.3
# Ported from django/db/models/deletion.py::Collector, CASCADE, PROTECT, SET @ 6.1.3
# Ported from django/db/models/base.py::Model.delete @ 6.1.3
# Ported from django/db/models/fields/related.py::ForeignKey.get_default @ 6.1.3
# Ported from django/contrib/contenttypes/fields.py::GenericRelation.bulk_related_objects @ 6.1.3
# Changes: `execute_sql(ROW_COUNT)` is the core's `Compile` + `Execute`; `delete_batch`'s chunk loop
# and the sum of the row counts live in the core (`engine/write.py`). `QuerySet.delete` stops at
# its `Collector` (`delete_query_of`; the delete query also drops its `prefetch_related` lookups,
# ADR-0013 Decision 1). `CollectorState` keeps the Collector's state and its methods without I/O
# (`add` takes evaluated objects; `get_del_batches` takes the batch size the core asked for;
# `clear_restricted_objects_from_queryset` is split into the QuerySet to evaluate and the set
# clearing; `force_collection` is not ported); the error messages of PROTECT and of `collect` are
# built by `protect_error` / `protected_error` / `restricted_error` (f-strings, same text); `SET(...)` is recognised by its
# closure's shape instead of being called (`classify_on_delete`); `related_objects` gives its
# QuerySet `FETCH_RAISE_PEERS` and drops the base manager's `prefetch_related` lookups, and so does
# `delete_query_of` to the delete query (ADR-0013
# Decision 10: the collected instances never lazy-load); `delete_query_of` also clears the delete
# query's deferred loading, and `collect` keeps every field of a model whose instances may read one
# while they are built (`can_defer`): Django would load such a field with one query per instance.
# `Model.delete` stops at its `Collector` (`check_deletable_base`, `write_alias`).
# `bulk_related_objects` takes the ContentType the core looked up (`generic_targets`) and gives its
# QuerySet what `related_objects` gives. The MTI parents Django reads through their descriptor are
# built by `asyncopation._django.fetch`'s port, or loaded with `parents_queryset` (ADR-0013 Decision 9).

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from enum import Enum
from functools import partial, reduce
from itertools import chain
from operator import attrgetter, or_
from typing import Any

from django.db.models import (
    CASCADE,
    PROTECT,
    RESTRICT,
    SET_DEFAULT,
    SET_NULL,
    ForeignKey,
    Model,
    ProtectedError,
    Q,
    QuerySet,
    RestrictedError,
    signals,
)
from django.db.models.deletion import SKIP_COLLECTION  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.deletion import get_candidate_relations_to_delete as _candidates
from django.db.models.sql.subqueries import DeleteQuery

from asyncopation._django import contenttypes
from asyncopation._django.apps import is_installed
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation._django.overrides import own_twin, refuse_bypassed
from asyncopation._django.query import does_not_exist, set_fetch_mode

__all__ = [
    "CollectorState",
    "OnDelete",
    "RecordingCollector",
    "can_defer_constraint_checks",
    "candidate_relations",
    "check_deletable_base",
    "check_instance",
    "classify_on_delete",
    "content_type_of",
    "default_function",
    "default_value",
    "delete_query",
    "delete_query_of",
    "filter_delete_chunk",
    "generic_targets",
    "is_django_generic_relation",
    "is_unevaluated",
    "missing_parent",
    "own_adelete",
    "parents_by_key",
    "protect_error",
    "raw_delete_query",
    "read_fields",
    "refuse_own_get_default",
    "reset_pks",
    "write_alias",
]


def raw_delete_query(queryset: Any) -> Any:
    """The ``DeleteQuery`` that ``queryset._raw_delete(using)`` executes."""
    query = queryset.query.clone()
    query.__class__ = DeleteQuery
    return query


def delete_query(model: Any) -> Any:
    """``sql.DeleteQuery(model)``, the query ``Collector.delete`` runs ``delete_batch`` on."""
    return DeleteQuery(model)


def filter_delete_chunk(query: Any, chunk: Sequence[Any]) -> None:
    """One chunk of ``delete_batch`` up to ``do_query``'s ``execute_sql``: ``WHERE <pk attname> IN
    chunk`` on the model's table alone."""
    self = query
    field = self.get_meta().pk
    self.clear_where()
    self.add_filter(f"{field.attname}__in", chunk)
    # do_query(self.get_meta().db_table, self.where, using)
    table = self.get_meta().db_table
    where = self.where
    self.alias_map = {table: self.alias_map[table]}
    self.where = where


# -- QuerySet.delete -----------------------------------------------------------------------------
def delete_query_of(queryset: Any) -> Any:
    """The QuerySet ``queryset.delete()`` collects: Django's checks (``NotSupportedError`` for a
    combined query, ``TypeError`` for a slice, ``distinct(*fields)`` and ``values()``), then the
    chained query with ``_for_write``, no ``select_for_update`` / ``select_related`` / ordering, and
    (ADR-0013 Decision 1) no ``prefetch_related`` lookups."""
    self = queryset
    self._not_support_combined_queries("delete")
    if self.query.is_sliced:
        raise TypeError("Cannot use 'limit' or 'offset' with delete().")
    if self.query.distinct_fields:
        raise TypeError("Cannot call delete() after .distinct(*fields).")
    if self._fields is not None:
        raise TypeError("Cannot call delete() after .values() or .values_list()")

    del_query = self._chain()

    # The delete is actually 2 queries - one to find related objects,
    # and one to delete. Make sure that the discovery of related
    # objects is performed on the same database as the deletion.
    del_query._for_write = True

    # Disable non-supported fields.
    del_query.query.select_for_update = False
    del_query.query.select_related = False
    del_query.query.clear_ordering(force=True)
    # The collected instances do not need prefetched relations (ADR-0013 Decision 1), never
    # lazy-load (Decision 10) and so load every field: Django loads a deferred field the collector
    # reads (a `to_field` target) with one query per instance.
    del_query.query.clear_deferred_loading()
    # In place: `del_query` is our own clone (two chained clones fewer; review n2).
    del_query._prefetch_related_lookups = ()
    set_fetch_mode(del_query, FETCH_RAISE_PEERS)
    return del_query


# -- Model.delete --------------------------------------------------------------------------------
def check_instance(obj: Any) -> None:
    """``TypeError`` for anything but a model instance."""
    if not isinstance(obj, Model):
        raise TypeError(
            f"adelete() deletes one model instance, not a {type(obj).__name__}; delete the rows of"
            " a QuerySet with aq(qs).adelete()"
        )


def own_adelete(model: Any) -> bool:
    """Whether deleting a ``model`` instance is its own ``adelete()``'s work (ADR-0023 Decision 3); refuses a
    model with a ``delete()`` of its own that would be skipped."""
    return own_twin(model, "delete", "adelete()")


def check_deletable_base(obj: Any) -> None:
    """What the base implementation checks: ``AsyncModel.adelete()`` (ADR-0019) and ``adelete_base()``, which
    the model's own ``adelete()`` calls."""
    refuse_bypassed(type(obj), "delete")
    _check_pk(obj)


def _check_pk(obj: Any) -> None:
    if not obj._is_pk_set():
        raise ValueError(
            f"{obj._meta.object_name} object can't be deleted because its"
            f" {obj._meta.pk.attname} attribute is set to None."
        )


def write_alias(obj: Any, using: str | None) -> str:
    """The alias ``obj.delete(using=using)`` deletes on: ``using``, or the write router's
    (``router.db_for_write(obj.__class__, instance=obj)``, asked through a QuerySet's ``db``)."""
    if using:
        return using
    routed: Any = QuerySet(model=obj.__class__, hints={"instance": obj})
    routed._for_write = True
    return routed.db


def can_defer_constraint_checks(wrapper: Any) -> bool:
    """``connections[using].features.can_defer_constraint_checks`` of the compile-only ``wrapper``
    (a class attribute: True on PostgreSQL, False on MySQL / MariaDB)."""
    return bool(wrapper.features.can_defer_constraint_checks)


def reset_pks(data: Iterable[tuple[Any, Iterable[Any]]]) -> None:
    """``setattr(instance, model._meta.pk.attname, None)`` for every deleted instance, as
    ``Collector.delete`` ends."""
    for model, instances in data:
        for instance in instances:
            setattr(instance, model._meta.pk.attname, None)


def is_unevaluated(objs: Any) -> bool:
    """Whether ``objs`` is a QuerySet whose truthiness or iteration would query (Django's hidden
    I/O in ``Collector.add`` and the handlers): the core evaluates it with ``Evaluate`` first."""
    return isinstance(objs, QuerySet) and objs._result_cache is None


def candidate_relations(opts: Any) -> Iterator[Any]:
    """Django's ``get_candidate_relations_to_delete(opts)`` (reused as it is: it reads ``_meta``)."""
    return iter(_candidates(opts))


def read_fields(model: Any, keep_parents: bool) -> tuple[Any, ...]:
    """The fields ``collect`` reads on the objects of ``model`` to find their related rows: the
    targets of every relation it follows. An instance the caller loaded with ``only()`` may defer
    one (a foreign key's ``to_field``)."""
    fields = {}
    for related in candidate_relations(model._meta):
        if keep_parents and related.model._meta.concrete_model in model._meta.all_parents:
            continue
        if related.field.remote_field.on_delete in SKIP_COLLECTION:
            continue
        fields.update(dict.fromkeys(related.field.foreign_related_fields))
    return tuple(fields)


def parents_by_key(parents: Iterable[Any], target: Any) -> dict[Any, Any]:
    """The loaded MTI parents by the value of ``target``, the field their children link to."""
    return {getattr(parent, target.attname): parent for parent in parents}


def missing_parent(link: Any) -> Exception:
    """The ``DoesNotExist`` of a child whose parent row is gone."""
    return does_not_exist(link.remote_field.model)


# -- generic relations -----------------------------------------------------------------------------
def is_django_generic_relation(field: Any) -> bool:
    """Whether ``field`` (a private field with ``bulk_related_objects``) runs Django's own one, which
    :func:`generic_targets` ports."""
    if not is_installed("django.contrib.contenttypes"):
        return False
    from django.contrib.contenttypes.fields import GenericRelation

    django_s: Any = GenericRelation.bulk_related_objects
    return getattr(type(field), "bulk_related_objects", None) is django_s


def content_type_of(field: Any, using: str) -> Any:
    """The ContentType ``field.bulk_related_objects`` looks up on ``using``: from the cache, or the
    ``LoadContentType`` to run."""
    return contenttypes.for_model(using, field.model, field.for_concrete_model)


def generic_targets(field: Any, objs: Iterable[Any], using: str, content_type: Any) -> Any:
    """``field.bulk_related_objects(objs, using)`` with its ContentType looked up."""
    queryset = field.remote_field.model._base_manager.db_manager(using).filter(
        **{
            f"{field.content_type_field_name}__pk": content_type.pk,
            f"{field.object_id_field_name}__in": [obj.pk for obj in objs],
        }
    )
    return _never_lazy(queryset)


def _never_lazy(queryset: Any) -> Any:
    """``queryset`` (our own fresh clone, changed in place) without ``prefetch_related`` lookups and
    in ``FETCH_RAISE_PEERS`` (ADR-0013 Decisions 1 and 10)."""
    queryset._prefetch_related_lookups = ()
    set_fetch_mode(queryset, FETCH_RAISE_PEERS)
    return queryset


# -- on_delete recognition (ADR-0013 Decision 6) ---------------------------------------------------
class OnDelete(Enum):
    CASCADE = "cascade"
    PROTECT = "protect"
    RESTRICT = "restrict"
    SET_NULL = "set_null"
    SET_DEFAULT = "set_default"
    SET_VALUE = "set_value"
    SKIP = "skip"
    """DO_NOTHING and the database-level DB_CASCADE / DB_SET_NULL / DB_SET_DEFAULT."""
    SET_CALLABLE = "set_callable"
    UNKNOWN = "unknown"


_BY_IDENTITY = (
    (CASCADE, OnDelete.CASCADE),
    (PROTECT, OnDelete.PROTECT),
    (RESTRICT, OnDelete.RESTRICT),
    (SET_NULL, OnDelete.SET_NULL),
    (SET_DEFAULT, OnDelete.SET_DEFAULT),
)


def classify_on_delete(handler: Any) -> tuple[OnDelete, Any]:
    """The built-in handler ``handler`` is, and the value of a ``SET(value)``.

    By identity with Django's handlers (``SKIP_COLLECTION`` for DO_NOTHING and the DB_* ones);
    ``SET(...)`` returns a new closure per call, so it is recognised by its module, qualified name
    and ``deconstruct()``, which gives the value without calling the handler. A callable value is
    ``SET_CALLABLE``; anything else is ``UNKNOWN``.
    """
    if any(handler is skipped for skipped in SKIP_COLLECTION):
        return OnDelete.SKIP, None
    for builtin, kind in _BY_IDENTITY:
        if handler is builtin:
            return kind, None
    if (
        getattr(handler, "__module__", None) == "django.db.models.deletion"
        and getattr(handler, "__qualname__", None) == "SET.<locals>.set_on_delete"
        and callable(deconstruct := getattr(handler, "deconstruct", None))
    ):
        path, args, kwargs = deconstruct()
        if path == "django.db.models.SET" and len(args) == 1 and not kwargs:
            value = args[0]
            if callable(value):
                return OnDelete.SET_CALLABLE, value
            return OnDelete.SET_VALUE, value
    return OnDelete.UNKNOWN, None


def protect_error(field: Any, sub_objs: Any) -> ProtectedError:
    """The ``ProtectedError`` the ``PROTECT`` handler raises (``sub_objs`` is evaluated)."""
    return ProtectedError(
        f"Cannot delete some instances of model '{field.remote_field.model.__name__}' because "
        "they are referenced through a protected foreign key: "
        f"'{sub_objs[0].__class__.__name__}.{field.name}'",
        sub_objs,
    )


# -- Collector without I/O -------------------------------------------------------------------------
class CollectorState:
    """Django's ``Collector`` state and its methods that do no I/O (``force_collection`` dropped)."""

    def __init__(self, using: str, origin: Any = None) -> None:
        self.using = using
        # A Model or QuerySet object.
        self.origin = origin
        # Initially, {model: {instances}}, later values become lists.
        self.data: defaultdict[Any, Any] = defaultdict(set)
        # {(field, value): [instances, …]}
        self.field_updates: defaultdict[tuple[Any, Any], list[Any]] = defaultdict(list)
        # {model: {field: {instances}}}
        self.restricted_objects: defaultdict[Any, Any] = defaultdict(partial(defaultdict, set))
        # fast_deletes is a list of queryset-likes that can be deleted without
        # fetching the objects into memory.
        self.fast_deletes: list[Any] = []

        # Tracks deletion-order dependency for databases without transactions
        # or ability to defer constraint checks. Only concrete model classes
        # should be included, as the dependencies exist only between actual
        # database tables; proxy models are represented here by their concrete
        # parent.
        self.dependencies: defaultdict[Any, set[Any]] = defaultdict(set)  # {model: {models}}

    def add(
        self,
        objs: Any,
        source: Any = None,
        nullable: bool = False,
        reverse_dependency: bool = False,
    ) -> list[Any]:
        """``Collector.add``; ``objs`` is evaluated (a list, or a QuerySet whose result cache the
        core filled with ``Evaluate``), so its truthiness does no I/O."""
        if not objs:
            return []
        new_objs = []
        model = objs[0].__class__
        instances = self.data[model]
        for obj in objs:
            if obj not in instances:
                new_objs.append(obj)
        instances.update(new_objs)
        # Nullable relationships can be ignored -- they are nulled out before
        # deleting, and therefore do not affect the order in which objects have
        # to be deleted.
        if source is not None and not nullable:
            self.add_dependency(source, model, reverse_dependency=reverse_dependency)
        return new_objs

    def add_dependency(self, model: Any, dependency: Any, reverse_dependency: bool = False) -> None:
        if reverse_dependency:
            model, dependency = dependency, model
        self.dependencies[model._meta.concrete_model].add(dependency._meta.concrete_model)
        self.data.setdefault(dependency, self.data.default_factory())  # ty: ignore[not-callable]

    def add_field_update(self, field: Any, value: Any, objs: Any) -> None:
        """
        Schedule a field update. 'objs' must be a homogeneous iterable
        collection of model instances (e.g. a QuerySet).
        """
        self.field_updates[field, value].append(objs)

    def add_restricted_objects(self, field: Any, objs: Any) -> None:
        if objs:
            model = objs[0].__class__
            self.restricted_objects[model][field].update(objs)

    def clear_restricted_objects_from_set(self, model: Any, objs: Any) -> None:
        if model in self.restricted_objects:
            self.restricted_objects[model] = {
                field: items - objs for field, items in self.restricted_objects[model].items()
            }

    def restricted_queryset(self, model: Any, qs: Any) -> Any:
        """The QuerySet ``clear_restricted_objects_from_queryset`` evaluates (``None`` when
        ``model`` holds no restricted objects); the core evaluates it and clears the set."""
        if model in self.restricted_objects:
            return qs.filter(
                pk__in=[obj.pk for objs in self.restricted_objects[model].values() for obj in objs]
            )
        return None

    def _has_signal_listeners(self, model: Any) -> bool:
        return signals.pre_delete.has_listeners(model) or signals.post_delete.has_listeners(model)

    def can_fast_delete(self, objs: Any, from_field: Any = None) -> bool:
        """
        Determine if the objects in the given queryset-like or single object
        can be fast-deleted. This can be done if there are no cascades, no
        parents and no signal listeners for the object class.

        The 'from_field' tells where we are coming from - we need this to
        determine if the objects are in fact to be deleted. Allow also
        skipping parent -> child -> parent chain preventing fast delete of
        the child.
        """
        if from_field and from_field.remote_field.on_delete is not CASCADE:
            return False
        if hasattr(objs, "_meta"):
            model = objs._meta.model
        elif hasattr(objs, "model") and hasattr(objs, "_raw_delete"):
            model = objs.model
        else:
            return False
        if self._has_signal_listeners(model):
            return False
        # The use of from_field comes from the need to avoid cascade back to
        # parent when parent delete is cascading to child.
        opts = model._meta
        return (
            all(link == from_field for link in opts.concrete_model._meta.parents.values())
            and
            # Foreign keys pointing to this model.
            all(
                related.field.remote_field.on_delete in SKIP_COLLECTION
                for related in candidate_relations(opts)
            )
            and (
                # Something like generic foreign key.
                not any(hasattr(field, "bulk_related_objects") for field in opts.private_fields)
            )
        )

    def get_del_batches(self, objs: Sequence[Any], batch_size: int) -> list[Sequence[Any]]:
        """
        Return the objs in suitably sized batches for the used connection
        (``batch_size`` is ``ops.bulk_batch_size``, asked with ``BatchSize``).
        """
        conn_batch_size = max(batch_size, 1)
        if len(objs) > conn_batch_size:
            return [objs[i : i + conn_batch_size] for i in range(0, len(objs), conn_batch_size)]
        else:
            return [objs]

    def related_objects(self, related_model: Any, related_fields: Any, objs: Any) -> Any:
        """
        Get a QuerySet of the related model to objs via related fields (with
        ``FETCH_RAISE_PEERS``, as every QuerySet asyncopation evaluates for the caller: ADR-0013
        Decision 10; without the base manager's ``prefetch_related`` lookups: Decision 1).
        """
        predicate = Q.create(  # ty: ignore[missing-attribute] - missing from django-types
            [(f"{related_field.name}__in", objs) for related_field in related_fields],
            connector=Q.OR,
        )
        # In place: `filter()` returned our own clone (two chained clones fewer; review n2).
        return _never_lazy(related_model._base_manager.using(self.using).filter(predicate))

    def parents_queryset(self, link: Any, objs: Iterable[Any]) -> Any:
        """The parent rows of ``objs`` through the parent link ``link``, every field loaded: what
        ``ForwardOneToOneDescriptor.get_object`` queries one by one for children with a deferred
        parent field (ADR-0013 Decision 9)."""
        (target,) = link.foreign_related_fields
        keys = [getattr(obj, link.attname) for obj in objs]
        parents = link.remote_field.model._base_manager.using(self.using)
        return _never_lazy(parents.filter(**{f"{target.attname}__in": keys}))

    def can_defer(self, related_model: Any) -> bool:
        """Whether ``collect`` may defer the non-referenced fields of ``related_model``: not when
        building an instance may read one (a ``post_init`` receiver, an ``__init__`` or
        ``from_db`` override), because the read would load it synchronously, where Django runs one
        query per instance (ADR-0013 Decision 4: then every field is loaded)."""
        return not (
            signals.post_init.has_listeners(related_model)
            or related_model.__init__ is not Model.__init__
            or related_model.from_db.__func__ is not Model.from_db.__func__
        )

    def referenced_fields(self, related_model: Any) -> tuple[str, ...]:
        """The attnames ``collect`` keeps when it defers the other fields of ``related_model``."""
        return tuple(
            set(
                chain.from_iterable(
                    (rf.attname for rf in rel.field.foreign_related_fields)
                    for rel in candidate_relations(related_model._meta)
                )
            )
        )

    def protected_error(self, model: Any, protected_objects: Mapping[str, list[Any]]) -> Any:
        return ProtectedError(
            f"Cannot delete some instances of model {model.__name__!r} because they are "
            f"referenced through protected foreign keys: {', '.join(protected_objects)}.",
            set(chain.from_iterable(protected_objects.values())),
        )

    def restricted_error(self, model: Any) -> Any:
        """The ``RestrictedError`` of ``collect``'s final check, or ``None``."""
        if self.restricted_objects.values():
            restricted_objects = defaultdict(list)
            for related_model, fields in self.restricted_objects.items():
                for field, objs in fields.items():
                    if objs:
                        key = f"'{related_model.__name__}.{field.name}'"
                        restricted_objects[key] += objs
            if restricted_objects:
                return RestrictedError(
                    f"Cannot delete some instances of model {model.__name__!r} because "
                    "they are referenced through restricted foreign keys: "
                    f"{', '.join(restricted_objects)}.",
                    set(chain.from_iterable(restricted_objects.values())),
                )
        return None

    def sort(self) -> None:
        sorted_models: list[Any] = []
        concrete_models = set()
        models = list(self.data)
        while len(sorted_models) < len(models):
            found = False
            for model in models:
                if model in sorted_models:
                    continue
                dependencies = self.dependencies.get(model._meta.concrete_model)
                if not (dependencies and dependencies.difference(concrete_models)):
                    sorted_models.append(model)
                    concrete_models.add(model._meta.concrete_model)
                    found = True
            if not found:
                return
        self.data = {model: self.data[model] for model in sorted_models}  # ty: ignore[invalid-assignment]

    def sorted_data(self) -> list[tuple[Any, list[Any]]]:
        """The first lines of ``Collector.delete``: every model's instances sorted by pk, then the
        models in ``sort()`` order."""
        # sort instance collections
        for model, instances in self.data.items():
            self.data[model] = sorted(instances, key=attrgetter("pk"))

        # if possible, bring the models in an order suitable for databases that
        # don't support transactions or cannot defer constraint checks until
        # the end of a transaction.
        self.sort()
        return list(self.data.items())

    def split_field_updates(self) -> list[tuple[Any, Any, Any, Any, tuple[Any, ...]]]:
        """``Collector.delete``'s field-update loop up to its I/O: per ``(field, value)``, the lazy
        QuerySets combined with ``reduce(or_)`` (``None`` without any) and the model and pks of the
        evaluated objects (``None`` and ``()`` without any)."""
        result = []
        for (field, value), instances_list in self.field_updates.items():
            updates = []
            objs = []
            for instances in instances_list:
                if isinstance(instances, QuerySet) and instances._result_cache is None:
                    updates.append(instances)
                else:
                    objs.extend(instances)
            combined_updates = reduce(or_, updates) if updates else None
            model = objs[0].__class__ if objs else None
            pks = tuple({obj.pk for obj in objs})
            result.append((field, value, combined_updates, model, pks))
        return result


_DJANGO_RAW_DELETE = vars(QuerySet)["_raw_delete"]


def overrides_raw_delete(queryset: Any) -> bool:
    """Whether the class of a fast-delete QuerySet overrides ``_raw_delete``, which Django's
    ``Collector.delete`` calls for it and ``raw_delete_core`` would bypass (ADR-0013 Decision 1)."""
    return getattr(type(queryset), "_raw_delete", _DJANGO_RAW_DELETE) is not _DJANGO_RAW_DELETE


class RecordingCollector:
    """The ``collector`` of a project's own ``on_delete`` handler (ADR-0023 Decision 5): it notes the calls, and
    the collect core carries them out when the handler is done. ``data`` can be read until the first of them, for
    after it Django's collector would have changed."""

    __slots__ = ("_calls", "_sealed", "_state")

    def __init__(self, state: CollectorState) -> None:
        self._state = state
        self._calls: list[tuple[str, dict[str, Any]]] = []
        self._sealed = False

    @property
    def using(self) -> str:
        return self._state.using

    @property
    def origin(self) -> Any:
        return self._state.origin

    @property
    def data(self) -> Any:
        if self._calls:
            raise NotImplementedError(
                "collector.data was read after a call of the collector: asyncopation carries the calls of an"
                " on_delete handler out when it returned, so `data` does not have them yet"
            )
        return self._state.data

    def collect(
        self,
        objs: Any,
        source: Any = None,
        nullable: bool = False,
        collect_related: bool = True,
        source_attr: str | None = None,
        reverse_dependency: bool = False,
        keep_parents: bool = False,
        fail_on_restricted: bool = True,
    ) -> None:
        self._note(
            "collect",
            objs=_as_given(objs),
            source=source,
            nullable=nullable,
            collect_related=collect_related,
            source_attr=source_attr,
            reverse_dependency=reverse_dependency,
            keep_parents=keep_parents,
            fail_on_restricted=fail_on_restricted,
        )

    def add_field_update(self, field: Any, value: Any, objs: Any) -> None:
        self._note("add_field_update", field=field, value=value, objs=objs)

    def add_restricted_objects(self, field: Any, objs: Any) -> None:
        self._note("add_restricted_objects", field=field, objs=_as_given(objs))

    def add_dependency(self, model: Any, dependency: Any, reverse_dependency: bool = False) -> None:
        self._note(
            "add_dependency",
            model=model,
            dependency=dependency,
            reverse_dependency=reverse_dependency,
        )

    def _note(self, name: str, **arguments: Any) -> None:
        if self._sealed:
            raise RuntimeError(
                f"collector.{name}() was called after the on_delete handler returned"
            )
        self._calls.append((name, arguments))

    def seal(self) -> list[tuple[str, dict[str, Any]]]:
        """The calls, in their order; there are no more."""
        self._sealed = True
        return self._calls

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(
            f"collector.{name} is not available to an on_delete handler that asyncopation calls: it has collect(),"
            " add_field_update(), add_restricted_objects(), add_dependency(), using, origin and data"
        )


def _as_given(objs: Any) -> Any:
    """``objs`` as it is now: ``Collector`` reads it at once. (It keeps the objects of a field update.)"""
    return objs if isinstance(objs, QuerySet) else list(objs)


def default_function(field: Any) -> Any:
    """The function a ``SET_DEFAULT`` field calls for its default; None for a plain value."""
    return field.default if field.has_default() and callable(field.default) else None


def refuse_own_get_default(field: Any) -> None:
    """:func:`default_value` stands in for ``ForeignKey.get_default()``, and for no other."""
    if type(field).get_default is not ForeignKey.get_default:
        raise NotImplementedError(
            f"adelete() sets the default of {field}, whose class {type(field).__name__} overrides get_default(),"
            " and asyncopation does not skip it; a default with an async version needs a plain ForeignKey"
        )


def default_value(field: Any, default: Any) -> Any:
    """``ForeignKey.get_default()`` of a ``default`` that is known: an object becomes its key."""
    if isinstance(default, field.remote_field.model):
        return getattr(default, field.target_field.attname)
    return default
