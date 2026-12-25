"""The collect core: Django's ``Collector.collect`` as a sans-I/O generator (ADR-0013 Decision 4).

Driven by ``engine.runner.run_scopeless_core``: its synchronous stretches build QuerySets through
the models' ``_base_manager``, run routers, ``field.get_default()`` and model code, so they run
outside ``compile_scope``. Every QuerySet truthiness or iteration is an ``Evaluate`` request (which
fills the result cache, so the handlers see the cached rows as in Django), ``get_del_batches``
asks ``BatchSize``, the RESTRICT check evaluates its filtered QuerySet with ``Evaluate`` and CASCADE
recurses with ``yield from``. The result is an immutable ``DeletionPlan``; every error of the
collect phase (``ProtectedError``, ``RestrictedError``, an error of the project's handler, a refused model) is
raised before the delete core writes anything.
"""

# Ported from django/db/models/deletion.py::Collector.collect, Collector.get_del_batches, Collector.clear_restricted_objects_from_queryset, CASCADE, PROTECT, RESTRICT, SET, SET_NULL, SET_DEFAULT @ 6.1.3
# Changes: each QuerySet truthiness is preceded by an `Evaluate`, `bulk_batch_size` is a `BatchSize`
# request, the RESTRICT check's QuerySet is an `Evaluate`; the built-in handlers are recognised
# (`classify_on_delete`) and run inline instead of being called; the function of `SET(callable)` and a
# handler of the project are called, or their declared async version is awaited, and what such a handler asks of
# the collector is done when it returned (ADR-0023); `getattr(obj, ptr.name)` never runs the parent link's descriptor: a cached
# parent is used, a parent whose fields are all loaded is built from the child's columns, and the
# others are loaded with one `Evaluate` per batch (Decision 9); `bulk_related_objects` is split at its
# ContentType lookup, and one that is not Django's raises NotImplementedError; the deferred fields the
# relations of a given instance read are loaded before `collect` (one query per field);
# CASCADE reads `can_defer_constraint_checks` from the argument the entry function read from the
# compile-only wrapper; the related objects of a PROTECT / RESTRICT relation are not deferred (they
# end up in the error); a fast-delete QuerySet whose class overrides `_raw_delete`, and a SET_NULL /
# SET(value) relation whose QuerySet class overrides `update`, raise NotImplementedError (Django
# would call the override); `force_collection` is not ported.

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from django.db.models import ProtectedError

from asyncopation._django import create as dc
from asyncopation._django import deletion as dd
from asyncopation._django import fetch
from asyncopation._django.deletion import OnDelete
from asyncopation._django.versions import async_version, call_own
from asyncopation.deletion.plan import DeletionPlan, FieldUpdate, ModelDeletion
from asyncopation.engine.content_types import content_type_core
from asyncopation.engine.deferred import load_keys_core
from asyncopation.engine.runner import Await, BatchSize, Core, Evaluate

__all__ = ["collect_core", "collect_instance_core"]


def collect_core(
    objs: Any,
    *,
    using: str,
    origin: Any,
    can_defer_constraint_checks: bool,
    keep_parents: bool = False,
) -> Core[DeletionPlan]:
    """``Collector(using, origin).collect(objs, keep_parents=keep_parents)`` and the plan
    ``Collector.delete`` would execute."""
    state = dd.CollectorState(using, origin)
    collector = _Collect(state, can_defer_constraint_checks)
    yield from collector.collect(objs, keep_parents=keep_parents)
    return _plan(state)


def collect_instance_core(
    obj: Any, *, using: str, can_defer_constraint_checks: bool, keep_parents: bool
) -> Core[DeletionPlan]:
    """The same for one instance of the caller, ``Collector(using, obj).collect([obj])``. The
    deferred fields its relations read are loaded first (Django loads each one through the instance's
    fetch mode when it filters on it)."""
    fields = dd.read_fields(type(obj), keep_parents)
    yield from load_keys_core([obj], lambda instance: fetch.deferred_read(fields, instance), "pk")
    return (
        yield from collect_core(
            [obj],
            using=using,
            origin=obj,
            can_defer_constraint_checks=can_defer_constraint_checks,
            keep_parents=keep_parents,
        )
    )


def _plan(state: dd.CollectorState) -> DeletionPlan:
    data = tuple(
        ModelDeletion(model, tuple(instances), tuple(obj.pk for obj in instances))
        for model, instances in state.sorted_data()
    )
    updates = tuple(
        FieldUpdate(field, value, queryset, model, pks)
        for field, value, queryset, model, pks in state.split_field_updates()
    )
    dependencies = {model: frozenset(deps) for model, deps in state.dependencies.items()}
    return DeletionPlan(
        state.using, state.origin, data, tuple(state.fast_deletes), updates, dependencies
    )


class _Collect:
    """The recursive ``collect`` over one ``CollectorState``."""

    def __init__(self, state: dd.CollectorState, can_defer_constraint_checks: bool) -> None:
        self.state = state
        self.can_defer_constraint_checks = can_defer_constraint_checks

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
    ) -> Core[None]:
        state = self.state
        if state.can_fast_delete(objs):
            _add_fast_delete(state, objs)
            return
        if dd.is_unevaluated(objs):
            yield Evaluate(objs)  # `if not objs` of Collector.add
        new_objs = state.add(objs, source, nullable, reverse_dependency=reverse_dependency)
        if not new_objs:
            return

        model = new_objs[0].__class__

        if not keep_parents:
            # Recursively collect concrete model's parent models, but not their
            # related objects. These will be found by meta.get_fields()
            concrete_model = model._meta.concrete_model
            for ptr in concrete_model._meta.parents.values():
                if ptr:
                    parent_objs = yield from self.parents(new_objs, ptr)
                    yield from self.collect(
                        parent_objs,
                        source=model,
                        source_attr=ptr.remote_field.related_name,
                        collect_related=False,
                        reverse_dependency=True,
                        fail_on_restricted=False,
                    )
        if not collect_related:
            return

        model_fast_deletes: defaultdict[Any, list[Any]] = defaultdict(list)
        protected_objects: defaultdict[str, list[Any]] = defaultdict(list)
        for related in dd.candidate_relations(model._meta):
            # Preserve parent reverse relationships if keep_parents=True.
            if keep_parents and related.model._meta.concrete_model in model._meta.all_parents:
                continue
            field = related.field
            on_delete = field.remote_field.on_delete
            kind, value = dd.classify_on_delete(on_delete)
            if kind is OnDelete.SKIP:
                continue
            related_model = related.related_model
            if state.can_fast_delete(related_model, from_field=field):
                model_fast_deletes[related_model].append(field)
                continue
            batches = yield from self.get_del_batches(new_objs, [field])
            for batch in batches:
                sub_objs = state.related_objects(related_model, [field], batch)
                # Non-referenced fields can be deferred if no signal receivers
                # are connected for the related model as they'll never be
                # exposed to the user. Skip field deferring when some
                # relationships are select_related as interactions between both
                # features are hard to get right. This should only happen in
                # the rare cases where .related_objects is overridden anyway.
                if not (
                    sub_objs.query.select_related
                    or state._has_signal_listeners(related_model)
                    or not state.can_defer(related_model)
                    # Their objects end up in ProtectedError / RestrictedError, read by the caller.
                    or kind is OnDelete.PROTECT
                    or kind is OnDelete.RESTRICT
                    # Code of the project, which may read any field.
                    or kind is OnDelete.UNKNOWN
                ):
                    sub_objs = sub_objs.only(*state.referenced_fields(related_model))
                lazy = getattr(on_delete, "lazy_sub_objs", False)
                if not lazy:
                    yield Evaluate(sub_objs)  # the truthiness below
                if lazy or sub_objs:
                    try:
                        yield from self.on_delete(kind, value, field, sub_objs)
                    except ProtectedError as error:
                        key = f"'{field.model.__name__}.{field.name}'"
                        protected_objects[key] += error.protected_objects
        if protected_objects:
            raise state.protected_error(model, protected_objects)
        for related_model, related_fields in model_fast_deletes.items():
            batches = yield from self.get_del_batches(new_objs, related_fields)
            for batch in batches:
                sub_objs = state.related_objects(related_model, related_fields, batch)
                _add_fast_delete(state, sub_objs)
        for field in model._meta.private_fields:
            if hasattr(field, "bulk_related_objects"):
                # It's something like generic foreign key.
                sub_objs = yield from self.generic_targets(field, new_objs)
                yield from self.collect(
                    sub_objs, source=model, nullable=True, fail_on_restricted=False
                )

        if fail_on_restricted:
            # Raise an error if collected restricted objects (RESTRICT) aren't
            # candidates for deletion also collected via CASCADE.
            for related_model, instances in state.data.items():
                state.clear_restricted_objects_from_set(related_model, instances)
            for qs in state.fast_deletes:
                restricted = state.restricted_queryset(qs.model, qs)
                if restricted is not None:
                    objs = yield Evaluate(restricted)
                    state.clear_restricted_objects_from_set(qs.model, set(objs))
            error = state.restricted_error(model)
            if error is not None:
                raise error

    def get_del_batches(self, objs: Sequence[Any], fields: list[Any]) -> Core[list[Sequence[Any]]]:
        """``Collector.get_del_batches``: ``bulk_batch_size`` is a ``BatchSize`` request."""
        size = yield BatchSize(self.state.using, tuple(fields), len(objs))
        return self.state.get_del_batches(objs, size)

    def parents(self, objs: list[Any], ptr: Any) -> Core[list[Any]]:
        """``[getattr(obj, ptr.name) for obj in objs]``: the multi-table inheritance parents."""
        links = ptr.local_related_fields
        # A child whose link is no primary key may have it deferred (`only()` of the referenced fields).
        yield from load_keys_core(objs, lambda obj: fetch.deferred_read(links, obj), ptr.name)
        fetcher = fetch.resolve(objs[0], ptr.name)
        parents: dict[int, Any] = {}
        unloaded = []
        for obj in objs:
            parent = fetch.forward_before_fetch(fetcher, obj)
            if parent is fetch.FETCH:
                parent = fetch.parent_from_columns(fetcher, obj)
                if parent is None:
                    unloaded.append(obj)
                    continue
                fetch.forward_fetch_one_assign(fetcher, obj, fetcher.key(obj), parent)
            parents[id(obj)] = parent
        if unloaded:
            yield from self.load_parents(fetcher, ptr, unloaded, parents)
        return [parents[id(obj)] for obj in objs]

    def load_parents(
        self, fetcher: Any, ptr: Any, objs: list[Any], parents: dict[int, Any]
    ) -> Core[None]:
        """Load the parents of children with a deferred parent field, where Django runs one query per
        child."""
        (target,) = ptr.foreign_related_fields
        batches = yield from self.get_del_batches(objs, [target])
        for batch in batches:
            keys = [fetcher.key(obj) for obj in batch]
            rows = yield Evaluate(self.state.parents_queryset(ptr, batch))
            loaded = dd.parents_by_key(rows, target)
            for obj, key in zip(batch, keys, strict=True):
                parent = loaded.get(getattr(obj, ptr.attname))
                if parent is None:
                    raise dd.missing_parent(ptr)
                fetch.forward_fetch_one_assign(fetcher, obj, key, parent)
                parents[id(obj)] = parent

    def generic_targets(self, field: Any, objs: list[Any]) -> Core[Any]:
        """``field.bulk_related_objects(objs, using)``: the rows of a ``GenericRelation``."""
        if not dd.is_django_generic_relation(field):
            raise NotImplementedError(
                f"adelete(): {field.model.__name__}.{field.name} ({type(field).__name__}) has its "
                "own bulk_related_objects(), which may query the database synchronously"
            )
        using = self.state.using
        content_type = yield from content_type_core(dd.content_type_of(field, using))
        return dd.generic_targets(field, objs, using, content_type)

    def on_delete(self, kind: OnDelete, value: Any, field: Any, sub_objs: Any) -> Core[None]:
        """The built-in handler ``kind``, as Django's handler function would run it."""
        state = self.state
        if kind is OnDelete.CASCADE:
            yield from self.collect(
                sub_objs,
                source=field.remote_field.model,
                source_attr=field.name,
                nullable=field.null,
                fail_on_restricted=False,
            )
            if field.null and not self.can_defer_constraint_checks:
                state.add_field_update(field, None, sub_objs)
        elif kind is OnDelete.PROTECT:
            raise dd.protect_error(field, sub_objs)
        elif kind is OnDelete.RESTRICT:
            state.add_restricted_objects(field, sub_objs)
            state.add_dependency(field.remote_field.model, field.model)
        elif kind is OnDelete.SET_NULL:
            _add_lazy_update(state, field, None, sub_objs)
        elif kind is OnDelete.SET_DEFAULT:
            state.add_field_update(field, (yield from _default(field)), sub_objs)
        elif kind is OnDelete.SET_VALUE:
            _add_lazy_update(state, field, value, sub_objs)
        elif kind is OnDelete.SET_CALLABLE:
            _add_own_update(state, field, (yield from _own_code(value)), sub_objs)
        else:
            yield from self.own_handler(field.remote_field.on_delete, field, sub_objs)

    def own_handler(self, handler: Any, field: Any, sub_objs: Any) -> Core[None]:
        """A handler of the project: its calls of the collector are carried out when it is done, also when it
        raised (ADR-0023 Decision 5)."""
        collector = dd.RecordingCollector(self.state)
        try:
            yield from _own_code(handler, collector, field, sub_objs, self.state.using)
        except Exception:
            yield from self.replay(collector)
            raise
        yield from self.replay(collector)

    def replay(self, collector: dd.RecordingCollector) -> Core[None]:
        for name, arguments in collector.seal():
            if name == "collect":
                yield from self.collect(**arguments)
            elif name == "add_field_update":
                _add_own_update(self.state, **arguments)
            elif name == "add_restricted_objects":
                if dd.is_unevaluated(arguments["objs"]):
                    yield Evaluate(
                        arguments["objs"]
                    )  # `if objs` of Collector.add_restricted_objects
                self.state.add_restricted_objects(**arguments)
            else:
                self.state.add_dependency(**arguments)


def _own_code(function: Any, *args: Any) -> Core[Any]:
    """Call ``function(*args)``, or await its declared async version."""
    version = async_version(function)
    if version is None:
        return call_own(function, *args)
    return (yield Await(lambda: version(*args)))


def _default(field: Any) -> Core[Any]:
    """``field.get_default()``, whose function is code of the project."""
    function = dd.default_function(field)
    version = async_version(function)
    if version is not None:
        dd.refuse_own_get_default(field)
        return dd.default_value(field, (yield Await(version)))
    return call_own(field.get_default, name=function) if function else field.get_default()


def _add_own_update(state: Any, field: Any, value: Any, objs: Any) -> None:
    if dd.is_unevaluated(objs):
        _add_lazy_update(state, field, value, objs)
    else:
        state.add_field_update(field, value, objs)


def _add_fast_delete(state: Any, queryset: Any) -> None:
    """Record a fast delete; a QuerySet class overriding ``_raw_delete`` (which Django would call
    for it) is refused in the collect phase, before any write (ADR-0013 Decision 1)."""
    if dd.overrides_raw_delete(queryset):
        raise NotImplementedError(
            f"adelete() reaches a {type(queryset).__qualname__} of "
            f"{queryset.model._meta.label} to fast-delete: the class overrides _raw_delete(), "
            "which asyncopation's port of Collector.delete would bypass; call delete() instead "
            "(#22)"
        )
    state.fast_deletes.append(queryset)


def _add_lazy_update(state: Any, field: Any, value: Any, queryset: Any) -> None:
    """Record the update of an unevaluated QuerySet (SET_NULL, ``SET(value)``), for which Django calls
    ``update()``; a class that overrides it without an async version is refused in the collect phase, before any
    write (ADR-0013 Decision 1, ADR-0023 Decision 8)."""
    label = queryset.model._meta.label
    dc.queryset_version(queryset, "update", f"adelete() reaches {label} to set {field.name}")
    state.add_field_update(field, value, queryset)
