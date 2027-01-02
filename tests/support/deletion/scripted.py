"""Drive the collect core over the in-memory store, and Django's own ``Collector`` over the same
store as the oracle (ADR-0013 Validation, unit level; no database).

``drive_collect`` answers ``Evaluate`` with the store's rows (filling the QuerySet's result cache,
as the runner does) and ``BatchSize`` with ``batch_size`` (``None``: the object count, PostgreSQL's
answer without server-side binding). ``django_collect`` runs Django's ``Collector.collect`` with
``QuerySet._fetch_all`` answered by the same store and ``connections[using]`` replaced in
``django.db.models.deletion`` by a fake whose ``ops.bulk_batch_size`` gives the same answer and
whose ``features.can_defer_constraint_checks`` is the variant's; both record the same request
descriptions, so the two traces compare one to one. The plan and the collector are reduced to
comparable views (``plan_view`` / ``collector_view``: data in delete order, fast deletes, field
updates, dependencies). Nothing here evaluates a QuerySet against a database: a stray evaluation
in the core hits pytest-django's database blocker.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from functools import reduce
from operator import attrgetter, or_
from types import SimpleNamespace
from typing import Any

from django.db.models import PROTECT, RESTRICT, QuerySet, signals
from django.db.models import deletion as _deletion
from django.test import override_settings

from asyncopation.engine.runner import BatchSize, Evaluate
from harness.catalog.models import (
    Album,
    Artist,
    Book,
    DbHub,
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
from tests.support.deletion import own_code
from tests.support.deletion.models import (
    Bale,
    Branch,
    Composer,
    Crate,
    CustomTarget,
    Dock,
    Gate,
    Harbor,
    Jetty,
    LookalikeTarget,
    Node,
    Notice,
    Owner,
    OwnerProxy,
    Pier,
    Pontoon,
    Quay,
    Root,
    Shelf,
    Wharf,
)
from tests.support.deletion.store import (
    Store,
    UnsupportedFilter,
    deferred_shape,
    seeded_store,
    where_shape,
)
from tests.support.related_managers import isolated_content_type_cache

deletion: Any = _deletion


# -- cases ---------------------------------------------------------------------------------------
def _first_target(target: Any) -> Callable[[str], QuerySet[Any]]:
    return lambda alias: target.objects.using(alias).filter(pk=1)


COLLECT_CASES: dict[str, Callable[[str], QuerySet[Any]]] = {
    "hub-2": lambda alias: Hub.objects.using(alias).filter(name="hub-2"),
    "hub-3": lambda alias: Hub.objects.using(alias).filter(name="hub-3"),
    "hub-4": lambda alias: Hub.objects.using(alias).filter(name="hub-4"),
    "hub-5": lambda alias: Hub.objects.using(alias).filter(name="hub-5"),
    "hubs-2-to-5": lambda alias: Hub.objects.using(alias).filter(
        name__in=["hub-2", "hub-3", "hub-4", "hub-5"]
    ),
    "hub-0-protected": lambda alias: Hub.objects.using(alias).filter(name="hub-0"),
    "hubs-0-1-protected": lambda alias: Hub.objects.using(alias).filter(
        name__in=["hub-0", "hub-1", "hub-2"]
    ),
    "spokes-of-hub-2": lambda alias: Spoke.objects.using(alias).filter(hub_id=12),
    "spoke-without-hub": lambda alias: Spoke.objects.using(alias).filter(hub__isnull=True),
    "rims": lambda alias: Rim.objects.using(alias).all(),
    "guards": lambda alias: Guard.objects.using(alias).all(),
    "fallbacks": lambda alias: Fallback.objects.using(alias).all(),
    "loose": lambda alias: Loose.objects.using(alias).all(),
    "artist-0-restricted": lambda alias: Artist.objects.using(alias).filter(name="artist-0"),
    "artist-1": lambda alias: Artist.objects.using(alias).filter(name="artist-1"),
    "artist-2": lambda alias: Artist.objects.using(alias).filter(name="artist-2"),
    "all-artists": lambda alias: Artist.objects.using(alias).all(),
    "album-0-restricted": lambda alias: Album.objects.using(alias).filter(title="album-0"),
    "songs": lambda alias: Song.objects.using(alias).all(),
    "db-hub-0": lambda alias: DbHub.objects.using(alias).filter(name="db-hub-0"),
    "venue-plain": lambda alias: Venue.objects.using(alias).filter(name="venue-plain"),
    "market-without-kiosks": lambda alias: Market.objects.using(alias).filter(name="market-2"),
    "no-match": lambda alias: Hub.objects.using(alias).filter(name="nothing"),
    "empty": lambda alias: Hub.objects.using(alias).filter(pk__in=[]),
    "self-dependent": lambda alias: Node.objects.using(alias).filter(pk=2),
    # PROTECT reached through a CASCADE (review M5): the branches' ProtectedError is re-keyed by
    # the root's collect; root-1 also has a direct PROTECT (two relations in one message)
    "root-pinned-through-cascade": lambda alias: Root.objects.using(alias).filter(name="root-3"),
    "root-two-protecting-relations": lambda alias: Root.objects.using(alias).filter(name="root-1"),
    "root-unprotected": lambda alias: Root.objects.using(alias).filter(name="root-2"),
    "branches-pinned-and-clamped": lambda alias: Branch.objects.using(alias).filter(root_id=1),
    # RESTRICT of a referenced model (review m10): Django defers the latches to `id`
    "gate-latched": lambda alias: Gate.objects.using(alias).filter(name="gate-1"),
    # the RESTRICT diamond whose child is fast-deleted (kept in the data without instances)
    "composer-1": lambda alias: Composer.objects.using(alias).filter(name="composer-1"),
    # a FK with to_field and a proxy (review m23)
    "owner-a": lambda alias: Owner.objects.using(alias).filter(code="a"),
    "owner-proxy-a": lambda alias: OwnerProxy.objects.using(alias).filter(code="a"),
    "owners": lambda alias: Owner.objects.using(alias).all(),
    # collected through a base manager with prefetch_related lookups (review m9)
    "shelf-1": lambda alias: Shelf.objects.using(alias).filter(name="shelf-1"),
    # updated from evaluated instances: an update() override Django does not call
    "jetty-1": lambda alias: Jetty.objects.using(alias).filter(name="jetty-1"),
    # multi-table inheritance: the parents are built from whole children, loaded for deferred ones
    "kiosks": lambda alias: Kiosk.objects.using(alias).all(),
    "market-with-kiosks": lambda alias: Market.objects.using(alias).filter(name="market-0"),
    "harbor": lambda alias: Harbor.objects.using(alias).filter(name="harbor-1"),
    # a generic relation: the comments of a book
    "books": lambda alias: Book.objects.using(alias).all(),
    # a handler shaped like Django's SET(value), and one that ignores its rows' values
    "set-look-alike": lambda alias: LookalikeTarget.objects.using(alias).all(),
    "custom-handler": lambda alias: CustomTarget.objects.using(alias).all(),
    # code of the project (ADR-0023)
    **{case: _first_target(target) for case, (target, _) in own_code.PAIRS.items()},
}
"""QuerySets Django's collector and ours must collect alike (the store has their rows)."""

COLLECT_CASE_NAMES = sorted(COLLECT_CASES)
REFUSED_BY_DJANGO = [
    "album-0-restricted",
    "artist-0-restricted",
    "branches-pinned-and-clamped",
    "gate-latched",
    "hub-0-protected",
    "hubs-0-1-protected",
    *own_code.RAISING,
    "root-pinned-through-cascade",
    "root-two-protecting-relations",
]
"""The cases Django's collector refuses (``ProtectedError`` / ``RestrictedError``)."""
SAME_REQUESTS = sorted(set(COLLECT_CASES) - {"harbor"})
"""The cases whose requests are Django's one to one: the deferred parents of MTI children are loaded
with one query for the batch instead of one per child (ADR-0013 Decision 9)."""
PLANNED_CASE_NAMES = sorted(set(COLLECT_CASES) - set(REFUSED_BY_DJANGO))
FAST_DELETED = ["db-hub-0", "fallbacks", "loose", "rims"]
"""Cases whose QuerySet ``can_fast_delete`` (no receivers): collected without any request."""


@dataclass(frozen=True)
class Variant:
    """How the backend answers: ``can_defer_constraint_checks`` (PostgreSQL True, MySQL / MariaDB
    False), ``bulk_batch_size`` (``None``: the object count) and whether model signals have
    receivers (which turns fast deletes off and keeps every field loaded)."""

    can_defer: bool = True
    batch_size: int | None = None
    receivers: bool = False


VARIANTS: dict[str, Variant] = {
    "postgresql": Variant(),
    "mysql": Variant(can_defer=False),
    "batch-of-1": Variant(batch_size=1),
    "batch-of-2": Variant(batch_size=2),
    "with-receivers": Variant(receivers=True),
}
VARIANT_NAMES = sorted(VARIANTS)

REFUSED: dict[str, Callable[[str], QuerySet[Any]]] = {
    # a fast delete whose QuerySet class overrides _raw_delete (re-review r1): reached through a
    # CASCADE (Crate's base manager), or as the root QuerySet itself
    "raw-delete-fast-related": lambda alias: Dock.objects.using(alias).filter(name="dock-1"),
    "raw-delete-root": lambda alias: Crate.objects.using(alias).all(),
    # the same, with a QuerySet class that only inherits the override (third review t7)
    "inherited-raw-delete-fast-related": lambda alias: Wharf.objects.using(alias).filter(
        name="wharf-1"
    ),
    "inherited-raw-delete-root": lambda alias: Bale.objects.using(alias).all(),
    # a lazy field update whose QuerySet class overrides update(), or only inherits the override
    "update-set-null": lambda alias: Pier.objects.using(alias).filter(name="pier-1"),
    "update-beside-protect": lambda alias: Pontoon.objects.using(alias).filter(name="pontoon-1"),
    "own-generic-relation": lambda alias: Notice.objects.using(alias).all(),
    "inherited-update-set-value": lambda alias: Quay.objects.using(alias).filter(name="quay-1"),
}
"""QuerySets the collect core refuses with ``NotImplementedError`` (ADR-0013 Decisions 6, 9)."""


def django_del_query(queryset: QuerySet[Any]) -> QuerySet[Any]:
    """The QuerySet Django's ``QuerySet.delete`` hands its collector (its preamble, verbatim)."""
    del_query = queryset._chain()  # ty: ignore[missing-attribute] - missing from django-types
    del_query._for_write = True
    del_query.query.select_for_update = False
    del_query.query.select_related = False
    del_query.query.clear_ordering(force=True)
    return del_query


# -- request descriptions ------------------------------------------------------------------------
def describe_evaluate(queryset: Any) -> tuple[Any, ...]:
    """``("Evaluate", label, where shape, deferred shape, alias)``: the alias is the QuerySet's own
    ``_db`` (never the router's answer), so a lost ``.using()`` shows. ``only()`` of no field
    loads every field, as no deferral does: both are ``WHOLE``."""
    deferred = deferred_shape(queryset)
    return (
        "Evaluate",
        queryset.model._meta.label,
        where_shape(queryset.query.where),
        WHOLE if not deferred[0] else deferred,
        queryset._db,
    )


def describe_batch_size(alias: str, fields: Any, count: int) -> tuple[Any, ...]:
    return ("BatchSize", alias, tuple(f.name for f in fields), count)


def brief(trace: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    """A readable trace: ``("Evaluate", label)`` and ``("BatchSize", field names, count)``."""
    return [
        (entry[0], entry[1]) if entry[0] == "Evaluate" else (entry[0], entry[2], entry[3])
        for entry in trace
    ]


def _error_view(error: BaseException | None) -> tuple[Any, ...] | None:
    if error is None:
        return None
    objects = getattr(error, "protected_objects", None)
    if objects is None:
        objects = getattr(error, "restricted_objects", None)
    keys = None if objects is None else tuple(sorted((o._meta.label, o.pk) for o in objects))
    return type(error).__name__, str(error.args[0]) if error.args else "", keys


# -- whole rows for PROTECT / RESTRICT (review m10) --------------------------------------------------
WHOLE = ((), True)
"""``deferred_shape`` of a QuerySet that loads every field (no ``only()`` / ``defer()``)."""


def _model_of(label: str) -> Any:
    from django.apps import apps

    from tests.support.deletion.models import registry

    models = {model._meta.label: model for model in apps.get_models(include_auto_created=True)}
    models.update({model._meta.label: model for model in registry.get_models()})
    return models[label]


def _lookup_attnames(shape: Any) -> set[str]:
    """The attnames of every lookup in a ``where_shape``."""
    if len(shape) == 3 and isinstance(shape[2], tuple) and shape[0] in ("AND", "OR"):
        return set().union(*(_lookup_attnames(child) for child in shape[2]))
    if shape == ("nothing",):
        return set()
    return {shape[0]}


def over_protect_or_restrict(entry: tuple[Any, ...]) -> bool:
    """Whether a trace entry evaluates the rows of a PROTECT or RESTRICT relation (its filter is
    on such a foreign key of the model)."""
    if entry[0] != "Evaluate":
        return False
    model = _model_of(entry[1])
    fields = {field.attname: field for field in model._meta.concrete_fields}
    return any(
        getattr(getattr(fields.get(attname), "remote_field", None), "on_delete", None)
        in (PROTECT, RESTRICT)
        for attname in _lookup_attnames(entry[2])
    )


def over_own_handler(entry: tuple[Any, ...]) -> bool:
    """Whether a trace entry evaluates the rows of a relation whose ``on_delete`` is code of the project."""
    if entry[0] != "Evaluate":
        return False
    fields = {field.attname: field for field in _model_of(entry[1])._meta.concrete_fields}
    handlers = [
        getattr(getattr(fields.get(attname), "remote_field", None), "on_delete", None)
        for attname in _lookup_attnames(entry[2])
    ]
    return any(_is_own(handler) for handler in handlers)


def expected_trace(django_trace: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    """Django's trace with the one divergence of ADR-0013 Decision 10 (review m10): the rows of a
    PROTECT or RESTRICT relation end up in ``ProtectedError.protected_objects`` /
    ``RestrictedError.restricted_objects``, which the caller reads after the error, so they are
    loaded whole (Django defers their non-referenced fields and loads them lazily). So are the rows an
    ``on_delete`` handler of the project gets, which may read any field (ADR-0023 Decision 5)."""
    return [
        (*entry[:3], WHOLE, *entry[4:])
        if over_protect_or_restrict(entry) or over_own_handler(entry)
        else entry
        for entry in django_trace
    ]


def trace_deferrals(trace: list[tuple[Any, ...]], label: str) -> list[Any]:
    """The deferred shape of every ``Evaluate`` entry over ``label`` in ``trace``, in order."""
    return [entry[3] for entry in trace if entry[0] == "Evaluate" and entry[1] == label]


def protect_or_restrict_deferrals(run: CollectRun, label: str) -> set[Any]:
    """The deferred shape of every evaluation of a PROTECT / RESTRICT relation over ``label`` (a
    CASCADE evaluation of the same model is left out: it is deferred as Django does)."""
    return {
        entry[3] for entry in run.trace if over_protect_or_restrict(entry) and entry[1] == label
    }


def protect_or_restrict_labels(trace: list[tuple[Any, ...]]) -> list[str]:
    """The labels of the trace's evaluations of a PROTECT / RESTRICT relation, in order."""
    return [entry[1] for entry in trace if over_protect_or_restrict(entry)]


def evaluated_prefetch_lookups(run: CollectRun, label: str) -> set[tuple[Any, ...]]:
    """The ``prefetch_related`` lookups of every ``Evaluate`` request over ``label``."""
    return {
        tuple(request.queryset._prefetch_related_lookups)
        for request in run.requests
        if isinstance(request, Evaluate) and request.queryset.model._meta.label == label
    }


def evaluate_wheres(run: CollectRun, label: str) -> set[Any]:
    """The ``where_shape`` of every ``Evaluate`` over ``label``."""
    return {entry[2] for entry in run.trace if entry[0] == "Evaluate" and entry[1] == label}


def evaluated_aliases(run: CollectRun) -> set[Any]:
    """The ``_db`` of every QuerySet the run evaluated."""
    return {entry[4] for entry in run.trace if entry[0] == "Evaluate"}


@contextlib.contextmanager
def default_returning(field_name: str, value: Any) -> Generator[None]:
    """``Fallback.<field_name>``'s default becomes ``lambda: value`` (a callable that succeeds
    without I/O); Django's cached ``_get_default`` is dropped and restored afterwards."""
    model_field: Any = Fallback._meta.get_field(field_name)
    saved_default = model_field.default
    saved_cache = model_field.__dict__.pop("_get_default", None)
    model_field.default = lambda: value
    try:
        yield
    finally:
        model_field.default = saved_default
        model_field.__dict__.pop("_get_default", None)
        if saved_cache is not None:
            model_field.__dict__["_get_default"] = saved_cache


def collected_with_default(case: str, alias: str, value: Any, side: str) -> CollectRun:
    """``our_collect`` / ``django_collect`` of ``case`` while ``Fallback.defaulted``'s default is a
    callable returning ``value``."""
    with default_returning("defaulted", value):
        if side == "ours":
            return our_collect(case, alias)
        return django_collect(case, alias)


# -- our core --------------------------------------------------------------------------------------
@dataclass
class CollectRun:
    trace: list[tuple[Any, ...]] = field(default_factory=list)
    # QuerySets in a repr would be evaluated (pytest prints the run on a failure)
    requests: list[Any] = field(default_factory=list, repr=False)
    plan: Any = field(default=None, repr=False)
    collector: Any = field(default=None, repr=False)
    error: BaseException | None = None
    origin: Any = field(default=None, repr=False)

    @property
    def error_view(self) -> tuple[Any, ...] | None:
        return _error_view(self.error)

    @property
    def brief(self) -> list[tuple[Any, ...]]:
        return brief(self.trace)

    @property
    def error_objects(self) -> tuple[Any, ...] | None:
        """The protected / restricted objects of the error, as sorted ``(label, pk)``."""
        view = self.error_view
        return None if view is None else view[2]


def _batch_answer(variant: Variant, count: int) -> int:
    return count if variant.batch_size is None else variant.batch_size


@contextlib.contextmanager
def receivers_connected(connected: bool) -> Generator[None]:
    """No-op ``pre_delete`` / ``post_delete`` receivers for every sender while inside."""
    if not connected:
        yield
        return

    def receiver(**kwargs: Any) -> None:
        return None

    signals.pre_delete.connect(receiver, weak=False, dispatch_uid="deletion-unit-pre")
    signals.post_delete.connect(receiver, weak=False, dispatch_uid="deletion-unit-post")
    try:
        yield
    finally:
        signals.pre_delete.disconnect(dispatch_uid="deletion-unit-pre")
        signals.post_delete.disconnect(dispatch_uid="deletion-unit-post")


@contextlib.contextmanager
def post_init_on(model: Any) -> Generator[None]:
    """A no-op ``post_init`` receiver for ``model`` while inside."""

    def receiver(**kwargs: Any) -> None:
        return None

    signals.post_init.connect(receiver, sender=model, weak=False, dispatch_uid="deletion-unit-init")
    try:
        yield
    finally:
        signals.post_init.disconnect(sender=model, dispatch_uid="deletion-unit-init")


def drive_collect(core: Any, store: Store, variant: Variant) -> CollectRun:
    """Run the collect ``core`` to its end over ``store`` (errors are recorded)."""
    run = CollectRun()
    try:
        request = next(core)
        while True:
            run.requests.append(request)
            if isinstance(request, Evaluate):
                run.trace.append(describe_evaluate(request.queryset))
                rows = store.answer(request.queryset)
                request.queryset._result_cache = rows
                answer: Any = rows
            elif isinstance(request, BatchSize):
                run.trace.append(describe_batch_size(request.alias, request.fields, request.count))
                answer = _batch_answer(variant, request.count)
            else:
                raise TypeError(f"the collect core asked for {type(request).__name__}")
            request = core.send(answer)
    except StopIteration as stop:
        run.plan = stop.value
    except UnsupportedFilter:
        raise  # a broken case, never an outcome to compare
    except Exception as exc:
        run.error = exc
    return run


def our_collect(
    case: str, alias: str, variant_name: str = "postgresql", store: Store | None = None
) -> CollectRun:
    """``collect_core`` of ``COLLECT_CASES[case]`` (or ``REFUSED[case]``) under the variant."""
    from asyncopation.deletion.collect import collect_core

    variant = VARIANTS[variant_name]
    build = COLLECT_CASES.get(case) or REFUSED[case]
    queryset = build(alias)
    with receivers_connected(variant.receivers), isolated_content_type_cache():
        core = collect_core(
            django_del_query(queryset),
            using=alias,
            origin=queryset,
            can_defer_constraint_checks=variant.can_defer,
        )
        with _connections_answering(
            variant, []
        ):  # Django's CASCADE, called by a handler, reads them
            run = drive_collect(core, store or seeded_store(), variant)
    run.origin = queryset
    return run


# -- Django's collector over the same store ---------------------------------------------------------
class _FakeConnections:
    def __init__(self, variant: Variant, trace: list[tuple[Any, ...]]) -> None:
        self.variant = variant
        self.trace = trace

    def __getitem__(self, alias: str) -> Any:
        def bulk_batch_size(fields: Any, objs: Any) -> int:
            self.trace.append(describe_batch_size(alias, fields, len(objs)))
            return _batch_answer(self.variant, len(objs))

        return SimpleNamespace(
            ops=SimpleNamespace(bulk_batch_size=bulk_batch_size),
            features=SimpleNamespace(can_defer_constraint_checks=self.variant.can_defer),
        )


@contextlib.contextmanager
def _connections_answering(variant: Variant, trace: list[tuple[Any, ...]]) -> Generator[None]:
    original = deletion.connections
    deletion.connections = _FakeConnections(variant, trace)
    try:
        yield
    finally:
        deletion.connections = original


@contextlib.contextmanager
def _django_patched(
    store: Store, variant: Variant, trace: list[tuple[Any, ...]]
) -> Generator[None]:
    original_fetch_all = QuerySet._fetch_all
    original_connections = deletion.connections

    def fetch_all(self: Any) -> None:
        if self._result_cache is None:
            trace.append(describe_evaluate(self))
            self._result_cache = store.answer(self)

    QuerySet._fetch_all = fetch_all
    deletion.connections = _FakeConnections(variant, trace)
    try:
        yield
    finally:
        QuerySet._fetch_all = original_fetch_all
        deletion.connections = original_connections


def django_collect(case: str, alias: str, variant_name: str = "postgresql") -> CollectRun:
    """Django's ``Collector(using, origin).collect(del_query)`` of ``COLLECT_CASES[case]``."""
    variant = VARIANTS[variant_name]
    queryset = COLLECT_CASES[case](alias)
    run = CollectRun()
    collector = deletion.Collector(using=alias, origin=queryset)
    with (
        receivers_connected(variant.receivers),
        isolated_content_type_cache(),
        _django_patched(seeded_store(), variant, run.trace),
    ):
        try:
            collector.collect(django_del_query(queryset))
        except UnsupportedFilter:
            raise  # a broken case, never an outcome to compare
        except Exception as exc:
            run.error = exc
    run.collector = collector
    return run


# -- one instance -----------------------------------------------------------------------------------
def our_instance_collect(
    obj: Any, alias: str, *, keep_parents: bool = False, store: Store | None = None
) -> CollectRun:
    """``collect_instance_core`` of ``obj``."""
    from asyncopation.deletion.collect import collect_instance_core

    core = collect_instance_core(
        obj, using=alias, can_defer_constraint_checks=True, keep_parents=keep_parents
    )
    with isolated_content_type_cache():
        run = drive_collect(core, store or seeded_store(), Variant())
    run.origin = obj
    return run


def django_instance_collect(obj: Any, alias: str, *, keep_parents: bool = False) -> CollectRun:
    """What ``obj.delete(using=alias, keep_parents=keep_parents)`` collects."""
    run = CollectRun()
    collector = deletion.Collector(using=alias, origin=obj)
    with isolated_content_type_cache(), _django_patched(seeded_store(), Variant(), run.trace):
        try:
            collector.collect([obj], keep_parents=keep_parents)
        except Exception as exc:
            run.error = exc
    run.collector = collector
    return run


# -- views -------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class PlanView:
    data: tuple[tuple[str, tuple[Any, ...]], ...]
    fast_deletes: tuple[Any, ...]
    field_updates: tuple[Any, ...]
    dependencies: dict[str, frozenset[str]]


def queryset_view(queryset: Any) -> tuple[Any, ...] | None:
    if queryset is None:
        return None
    return (queryset.model._meta.label, where_shape(queryset.query.where), deferred_shape(queryset))


def _update_view(field_: Any, queryset: Any) -> Any:
    """A handler of the project gets rows that load every field (ADR-0023 Decision 5), which an UPDATE does not
    show: the deferral is left out for it."""
    view = queryset_view(queryset)
    return view[:2] if view and _is_own(field_.remote_field.on_delete) else view


def _fast_delete_view(queryset: Any) -> Any:
    """The same for a DELETE: the rows a handler was given may come back through ``collector.collect``."""
    view = queryset_view(queryset)
    return view[:2] if view and over_own_handler(describe_evaluate(queryset)) else view


def _is_own(handler: Any) -> bool:
    return getattr(handler, "__module__", "django.").startswith("tests.")


def _field_label(field_: Any) -> str:
    return f"{field_.model._meta.label}.{field_.name}"


def _dependencies(dependencies: Any) -> dict[str, frozenset[str]]:
    return {
        model._meta.label: frozenset(dep._meta.label for dep in deps)
        for model, deps in dependencies.items()
    }


def plan_view(plan: Any) -> PlanView:
    return PlanView(
        tuple((deletion_.model._meta.label, tuple(deletion_.pks)) for deletion_ in plan.data),
        tuple(_fast_delete_view(qs) for qs in plan.fast_deletes),
        tuple(
            (
                _field_label(update.field),
                update.value,
                None if update.queryset is None else _update_view(update.field, update.queryset),
                None if update.model is None else update.model._meta.label,
                tuple(sorted(update.pks)),
            )
            for update in plan.field_updates
        ),
        _dependencies(plan.dependencies),
    )


def collector_view(collector: Any) -> PlanView:
    """What ``Collector.delete`` would execute: instances sorted by pk, models in ``sort()`` order,
    each field update split into the combined lazy QuerySets and the evaluated objects' pks."""
    for model, instances in collector.data.items():
        collector.data[model] = sorted(instances, key=attrgetter("pk"))
    collector.sort()
    updates = []
    for (field_, value), instances_list in collector.field_updates.items():
        lazy = [
            qs for qs in instances_list if isinstance(qs, QuerySet) and qs._result_cache is None
        ]
        objs = [
            obj
            for qs in instances_list
            if not (isinstance(qs, QuerySet) and qs._result_cache is None)
            for obj in qs
        ]
        updates.append(
            (
                _field_label(field_),
                value,
                _update_view(field_, reduce(or_, lazy)) if lazy else None,
                type(objs[0])._meta.label if objs else None,
                tuple(sorted({obj.pk for obj in objs})),
            )
        )
    return PlanView(
        tuple(
            (model._meta.label, tuple(o.pk for o in insts))
            for model, insts in collector.data.items()
        ),
        tuple(_fast_delete_view(qs) for qs in collector.fast_deletes),
        tuple(updates),
        _dependencies(collector.dependencies),
    )


def instances_in_pk_order(plan: Any) -> bool:
    """Every ``ModelDeletion`` lists its instances pk ascending, and ``pks`` are their pks."""
    return all(
        tuple(obj.pk for obj in d.instances) == tuple(d.pks) == tuple(sorted(d.pks))
        for d in plan.data
    )


def evaluated_attnames(run: CollectRun, label: str) -> set[str]:
    """The columns the ``Evaluate`` requests over ``label`` filter on (top-level lookups)."""
    return {
        child[0]
        for entry in run.trace
        if entry[0] == "Evaluate" and entry[1] == label
        for child in entry[2][2]
    }


def evaluate_deferrals(run: CollectRun, label: str) -> set[Any]:
    """The ``deferred_shape`` of every ``Evaluate`` over ``label``."""
    return {entry[3] for entry in run.trace if entry[0] == "Evaluate" and entry[1] == label}


def collected_with_post_init(case: str, alias: str, model: Any, side: str) -> CollectRun:
    """``our_collect`` (``side="ours"``) or ``django_collect`` of ``case`` while ``model`` has a
    ``post_init`` receiver."""
    with post_init_on(model):
        if side == "ours":
            return our_collect(case, alias)
        return django_collect(case, alias)


def can_defer(model: Any, *, post_init: bool = False) -> bool:
    """``CollectorState.can_defer(model)``, optionally while ``model`` has a ``post_init``
    receiver."""
    from asyncopation._django.deletion import CollectorState

    state = CollectorState("default")
    if not post_init:
        return state.can_defer(model)
    with post_init_on(model):
        return state.can_defer(model)


def missing_words(error: BaseException | None, words: tuple[str, ...]) -> list[str]:
    """The ``words`` the error's message does not contain."""
    message = "" if error is None else str(error)
    return [word for word in words if word not in message]


def field_update_values(run: CollectRun) -> list[tuple[str, Any]]:
    """``(field label, value)`` of every planned field update, in order."""
    return [(_field_label(update.field), update.value) for update in run.plan.field_updates]


def fast_delete_labels(run: CollectRun) -> list[str]:
    return [qs.model._meta.label for qs in run.plan.fast_deletes]


def later_evaluate_fetch_modes(run: CollectRun) -> set[str]:
    """The fetch-mode class names of every ``Evaluate`` after the first (the root QuerySet)."""
    evaluated = [request.queryset for request in run.requests if isinstance(request, Evaluate)]
    return {type(qs._fetch_mode).__name__ for qs in evaluated[1:]}


__all__ = [
    "COLLECT_CASES",
    "COLLECT_CASE_NAMES",
    "FAST_DELETED",
    "PLANNED_CASE_NAMES",
    "REFUSED",
    "REFUSED_BY_DJANGO",
    "SAME_REQUESTS",
    "VARIANTS",
    "VARIANT_NAMES",
    "WHOLE",
    "CollectRun",
    "PlanView",
    "brief",
    "can_defer",
    "collected_with_default",
    "collected_with_post_init",
    "collector_view",
    "default_returning",
    "django_collect",
    "django_del_query",
    "evaluate_deferrals",
    "evaluate_wheres",
    "evaluated_aliases",
    "evaluated_attnames",
    "evaluated_prefetch_lookups",
    "expected_trace",
    "fast_delete_labels",
    "field_update_values",
    "instances_in_pk_order",
    "later_evaluate_fetch_modes",
    "missing_words",
    "our_collect",
    "over_protect_or_restrict",
    "plan_view",
    "post_init_on",
    "protect_or_restrict_deferrals",
    "protect_or_restrict_labels",
    "receivers_connected",
    "trace_deferrals",
]


# -- QuerySet.delete()'s checks --------------------------------------------------------------------
REFUSED_DELETES: dict[str, Callable[[], QuerySet[Any]]] = {
    "combined": lambda: Hub.objects.union(Hub.objects.all()),
    "sliced": lambda: Hub.objects.all()[:3],
    "offset": lambda: Hub.objects.all()[2:],
    "distinct-fields": lambda: Hub.objects.distinct("name"),
    "values": lambda: Hub.objects.values("name"),
    "values-list": lambda: Hub.objects.values_list("pk", flat=True),
    # several refusals at once: Django's order decides which error (the slice comes first)
    "sliced-values": lambda: Hub.objects.values("name")[:3],
    "distinct-values": lambda: Hub.objects.distinct("name").values("name"),
}
"""QuerySets ``delete()`` refuses before touching a connection (Django's checks, in its order)."""


def django_delete_error(name: str) -> tuple[str, str] | None:
    """The ``(type, message)`` Django's ``QuerySet.delete`` raises for ``REFUSED_DELETES[name]``."""
    try:
        REFUSED_DELETES[name]().delete()
    except Exception as exc:
        return type(exc).__name__, str(exc)
    return None


async def our_delete_error(name: str) -> tuple[str, str] | None:
    """The ``(type, message)`` ``aq(qs).adelete()`` raises for ``REFUSED_DELETES[name]``."""
    from asyncopation import aq

    try:
        await aq(REFUSED_DELETES[name]()).adelete()
    except Exception as exc:
        return type(exc).__name__, str(exc)
    return None


# -- the delete query (ADR-0013 Decision 1) ------------------------------------------------------
def queryset_state(queryset: QuerySet[Any]) -> tuple[Any, ...]:
    """What ``QuerySet.delete``'s preamble may change on a QuerySet: deferred loading, prefetch
    lookups, fetch mode, ``_for_write``, select_for_update, select_related, ordering."""
    query = queryset.query
    return (
        query.deferred_loading,
        tuple(queryset._prefetch_related_lookups),  # ty: ignore[missing-attribute] - missing from django-types
        type(queryset._fetch_mode).__name__,  # ty: ignore[missing-attribute] - missing from django-types
        queryset._for_write,  # ty: ignore[missing-attribute] - missing from django-types
        query.select_for_update,
        query.select_related,
        query.order_by,
        query.default_ordering,
    )


def decorated_spokes() -> QuerySet[Any]:
    """A Spoke QuerySet with everything the delete query drops or switches off."""
    return (
        Spoke.objects.only("pk", "hub")
        .prefetch_related("rims")
        .select_related("hub")
        .select_for_update()
        .order_by("-position")
        .filter(hub__name="hub-2")
    )


def delete_query_aliases(queryset: QuerySet[Any]) -> tuple[str, str]:
    """The alias ``queryset`` reads from and the one its delete query uses, under a router whose
    read and write answers differ."""
    from asyncopation._django.deletion import delete_query_of
    from tests.support.engine import routers

    with override_settings(DATABASE_ROUTERS=[routers.SPLIT_PATH]):
        return queryset.db, delete_query_of(queryset).db


def delete_query_state(queryset: QuerySet[Any]) -> tuple[Any, ...]:
    from asyncopation._django.deletion import delete_query_of

    return queryset_state(delete_query_of(queryset))
