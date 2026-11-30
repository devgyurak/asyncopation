"""``aprime_content_types``: fill Django's ContentType cache without a thread hop (ADR-0012).

A generic relation (``author.comments``) looks its ContentType up synchronously when the
descriptor builds the manager, before ``aq()`` runs; on a cold cache that is a query, so in a
coroutine it raises ``SynchronousOnlyOperation``. Awaiting this helper first makes Django's own
lookup a cache hit. It is not imported by ``asyncopation.query``: ``asyncopation`` re-exports it
lazily, so importing the package never loads ``django.contrib.contenttypes``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from asyncopation._django import contenttypes
from asyncopation.engine.evaluate import evaluate_list, resolve_alias

if TYPE_CHECKING:
    from django.db.models import Model

__all__ = ["aprime_content_types"]


async def aprime_content_types(
    *models: type[Model] | Model, using: str | None = None, for_concrete_models: bool = True
) -> None:
    """Load the ContentType rows Django's lookups need into its cache, on our executor.

    - With models (classes or instances): one query for the ones not cached yet under the alias
      (none when all are), keyed as ``get_for_models(*models, for_concrete_models=...)`` keys
      them; a model without a row raises ``ContentType.DoesNotExist`` after the rows found are
      cached (never created).
    - Without models (an empty unpacked sequence included): every ContentType row of the alias,
      one query; it cannot tell that a row is missing.

    ``using`` is the alias whose cache is filled: a generic relation's descriptor reads
    ``instance._state.db``; a join through a generic relation reads the router's default for
    ContentType (``using=None``). Passing an instance does not pick its alias: pass ``using``. The
    rows are loaded in Django's default fetch mode, as ``get_for_model`` loads them (the cache is
    process-global; ADR-0010 Decision 3).
    """
    content_types = contenttypes.manager()
    # `db_manager(using).db` is the alias Django's own lookup reads the cache under (the router's
    # choice for ContentType when `using` is None), resolved once (ADR-0006 Decision 2); an
    # unconfigured alias raises ConnectionDoesNotExist, as Django and `aq()` do.
    alias = resolve_alias(content_types.db_manager(using))
    if models:
        plan = contenttypes.plan_natural_keys(content_types, alias, models, for_concrete_models)
    else:
        plan = contenttypes.plan_all(content_types, alias)
    if plan.queryset is None:
        return
    rows = await evaluate_list(plan.queryset, alias=alias)
    contenttypes.fill(content_types, alias, rows, plan.keys)
