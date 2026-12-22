"""The ContentType cache: pure halves of the async priming (ADR-0012) and of the generic foreign key
loads of ``afetch()`` (ADR-0010 Decisions 5 and 7).

Django's ``ContentTypeManager`` keeps ``_cache = {alias: {(app_label, model_name): ct, ct.id: ct}}``,
shared by ``ContentType.objects`` and every ``db_manager()`` copy. A cache miss in
``get_for_model`` / ``get_for_models`` runs a synchronous query (and creates a missing row), which a
generic relation's descriptor triggers before ``aq()`` is called. These functions plan the
lookup and fill the cache from rows read elsewhere (``engine.evaluate.evaluate_list``); none of
them does I/O.

``django.contrib.contenttypes.models`` is imported only inside ``manager()``, after checking that
the app is installed: importing it without the app raises ``RuntimeError``, and ``import
asyncopation`` must neither fail nor load it.

The generic foreign key loads of ``afetch()`` (ADR-0010 Decision 7) look one ContentType up at a
time, where Django calls ``get_for_id`` / ``get_for_model``: :func:`by_id` and :func:`for_model`
answer from the cache, or return the :class:`LoadContentType` whose query
``engine.content_types.content_type_core`` runs and :func:`store` caches.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.db.models import Q

from asyncopation._django.apps import is_installed
from asyncopation._django.query import does_not_exist

__all__ = [
    "LoadContentType",
    "NaturalKeyPlan",
    "by_id",
    "fill",
    "for_model",
    "manager",
    "missing_row",
    "plan_all",
    "plan_natural_keys",
    "store",
]

APP = "django.contrib.contenttypes"

type NaturalKey = tuple[str, str]  # (app_label, model_name)


def manager() -> Any:
    """``ContentType.objects``; ``ImproperlyConfigured`` when the app is not installed."""
    if not is_installed(APP):
        raise ImproperlyConfigured(
            f"aprime_content_types() needs {APP!r} in INSTALLED_APPS (generic relations use it)."
        )
    from django.contrib.contenttypes.models import ContentType

    return ContentType.objects


@dataclass(frozen=True)
class NaturalKeyPlan:
    """What to load: ``queryset`` is None when every key is cached; ``keys`` are the
    ``(app_label, model)`` pairs ``queryset`` must return (empty for ``plan_all``)."""

    queryset: Any
    keys: frozenset[NaturalKey]


# Ported from django/contrib/contenttypes/models.py::ContentTypeManager.get_for_models @ 6.1.3 -
# the grouping of uncached models into one condition only: no result dict, no creation of missing
# rows (a write; ADR-0012 Decision 5), the alias resolved once by the caller instead of
# `self.db` per call, and the cache read directly instead of through `_get_from_cache`, which
# would ask the router again.
def plan_natural_keys(
    content_types: Any, alias: str, models: Iterable[Any], for_concrete_models: bool
) -> NaturalKeyPlan:
    """The query for the models whose ContentType is not cached under ``alias`` (keys as
    ``get_for_models`` computes them: ``_get_opts`` follows proxies to the concrete model when
    ``for_concrete_models``)."""
    cached = content_types._cache.get(alias, {})
    # Models that aren't already in the cache grouped by app labels.
    needed_models: defaultdict[str, set[str]] = defaultdict(set)
    for model in models:
        opts = content_types._get_opts(model, for_concrete_models)
        if (opts.app_label, opts.model_name) not in cached:
            needed_models[opts.app_label].add(opts.model_name)
    if not needed_models:
        return NaturalKeyPlan(None, frozenset())
    condition = Q(
        *(
            Q(("app_label", app_label), ("model__in", names))
            for app_label, names in needed_models.items()
        ),
        _connector=Q.OR,
    )
    keys = frozenset((label, name) for label, names in needed_models.items() for name in names)
    return NaturalKeyPlan(content_types.db_manager(alias).filter(condition), keys)


def plan_all(content_types: Any, alias: str) -> NaturalKeyPlan:
    """Every ContentType row of ``alias`` (no expected keys: nothing can be reported missing)."""
    return NaturalKeyPlan(content_types.db_manager(alias).all(), frozenset())


def fill(content_types: Any, alias: str, rows: Iterable[Any], keys: frozenset[NaturalKey]) -> None:
    """Cache every row not cached yet under ``alias`` (both its natural key and its id, as Django's
    ``_add_to_cache`` does; a row already cached keeps its object, as with Django's lookups), then
    raise ``ContentType.DoesNotExist`` naming the ``keys`` no row matched. Django would create
    those rows; a write is out of reach here (Phase 5)."""
    found: set[NaturalKey] = set()
    cached = content_types._cache.get(alias, {})
    for ct in rows:
        key = (ct.app_label, ct.model)
        found.add(key)
        if key not in cached:  # as Django's lookups, never replace a cached object (`plan_all`)
            content_types._add_to_cache(alias, ct)
    missing = sorted(keys - found)
    if missing:
        names = ", ".join(f"{label}.{name}" for label, name in missing)
        raise content_types.model.DoesNotExist(
            f"No ContentType row on {alias!r} for {names}; aprime_content_types() never creates "
            "one (run `migrate`, whose post_migrate signal creates them)."
        )


@dataclass(frozen=True, slots=True)
class LoadContentType:
    """A ContentType lookup that missed the cache: the query Django runs there."""

    content_types: Any  # the `db_manager(alias)` copy of `ContentType.objects`
    alias: str
    lookup: dict[str, Any]  # the `get()` arguments
    key: int | NaturalKey  # the cache key looked up


def _alias_manager(alias: str | None) -> tuple[Any, str]:
    """``ContentType.objects.db_manager(alias)`` and its alias (``None``: the router's), resolved
    once: Django's ``self.db`` asks the router at every step."""
    content_types = manager().db_manager(alias)
    resolved = content_types.db
    return manager().db_manager(resolved), resolved


# Ported from django/contrib/contenttypes/models.py::ContentTypeManager.get_for_id, ContentTypeManager.get_for_model @ 6.1.3
# Changes: a cache miss returns the lookup to run (`LoadContentType`) instead of calling
# `self.get()`; the alias is resolved once per lookup; `get_for_model` never creates a missing row
# (a write; `missing_row` is raised instead: ADR-0010 Decision 7).
def by_id(alias: str | None, pk: int) -> Any:
    """``get_for_id(pk)`` on ``alias``: the cached ContentType, or the :class:`LoadContentType`."""
    content_types, alias = _alias_manager(alias)
    try:
        return content_types._cache[alias][pk]
    except KeyError:
        return LoadContentType(content_types, alias, {"pk": pk}, pk)


def for_model(alias: str | None, model: Any, for_concrete_model: bool) -> Any:
    """``get_for_model(model, for_concrete_model)`` on ``alias`` (``model``: a class or an
    instance): the cached ContentType, or the :class:`LoadContentType`."""
    content_types, alias = _alias_manager(alias)
    opts = content_types._get_opts(model, for_concrete_model)
    key = (opts.app_label, opts.model_name)
    try:
        return content_types._cache[alias][key]
    except KeyError:
        lookup = {"app_label": opts.app_label, "model": opts.model_name}
        return LoadContentType(content_types, alias, lookup, key)


def store(load: LoadContentType, ct: Any) -> Any:
    """Cache the row ``load`` found under its id and its natural key; the cached object, which is
    another one when another task cached it during the query (never replaced, as :func:`fill`)."""
    cached = load.content_types._cache.get(load.alias, {}).get(load.key)
    if cached is not None:
        return cached
    load.content_types._add_to_cache(load.alias, ct)
    if isinstance(load.key, tuple):
        # A case-insensitive collation may answer with a row spelled differently: without the key
        # looked up, `afetch()`'s next `__get__` pass would miss again, forever.
        load.content_types._cache[load.alias].setdefault(load.key, ct)
    return ct


def missing_row(load: LoadContentType) -> Exception:
    """``ContentType.DoesNotExist`` for a ``load`` that found no row: Django's own for an id; for a
    model Django would create the row, which asyncopation never does."""
    model = load.content_types.model
    if isinstance(load.key, tuple):
        label, name = load.key
        return model.DoesNotExist(
            f"No ContentType row on {load.alias!r} for {label}.{name}; afetch() never creates one"
            " (run `migrate`, whose post_migrate signal creates them)."
        )
    return does_not_exist(model)
