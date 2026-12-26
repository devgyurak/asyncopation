"""``arefresh_from_db(obj)`` (ADR-0019): ``Model.refresh_from_db`` around one ``get()``."""

from __future__ import annotations

from collections.abc import Coroutine, Iterable
from typing import Any

from asyncopation._django import overrides, refresh
from asyncopation._django.own_reads import own_read
from asyncopation._django.save import refuse_not_a_model
from asyncopation.engine.read import evaluate_get
from asyncopation.query.queryset import AsyncQuerySet

__all__ = ["arefresh_from_db", "refresh_base"]


def arefresh_from_db(
    obj: Any,
    *,
    using: str | None = None,
    fields: Iterable[str] | None = None,
    from_queryset: Any = None,
) -> Coroutine[Any, Any, None]:
    """Reload the model instance ``obj``, as ``obj.refresh_from_db()`` with the same arguments: all fields
    that are not deferred, or ``fields``; ``from_queryset`` may also be an ``aq()`` QuerySet or an
    ``aobjects`` (its declared ``aget()`` is called, as with ``aq(qs).aget()``). Not to be
    confused with Django's ``obj.arefresh_from_db()``, which reads on Django's own connection.

    A model that overrides ``refresh_from_db()`` or ``arefresh_from_db()`` raises ``NotImplementedError``
    when this is called, before the coroutine exists: its own method would be bypassed."""
    refuse_not_a_model(obj, "arefresh_from_db()")
    overrides.refuse_own(
        type(obj), "refresh_from_db", "call the model's own arefresh_from_db() instead"
    )
    return refresh_base(obj, using, fields, from_queryset)


async def refresh_base(
    obj: Any, using: str | None, fields: Iterable[str] | None, from_queryset: Any
) -> None:
    """``Model.refresh_from_db`` of Django."""
    queryset, left = refresh.refresh_queryset(obj, using, fields, from_queryset)
    if isinstance(queryset, AsyncQuerySet):  # of an `aq()` QuerySet or an `aobjects`
        queryset = queryset.queryset
    if queryset is not None:
        if own_read(queryset, "get", "arefresh_from_db()"):
            loaded = await queryset.aget()
        else:
            loaded = await evaluate_get(queryset, (), {})
        refresh.write_back(obj, loaded, left)
