"""Loading the deferred fields a save reads (ADR-0014 Decision 6).

Django's save reads them with ``getattr`` while it builds a statement, which loads each one through the
instance's fetch mode. Here a save core loads them right before that stretch, for this instance only
(``DeferredAttribute.fetch_one``, what an instance in Django's default mode does).
"""

# Ported from django/db/models/query_utils.py::DeferredAttribute.__get__ @ 6.1.3
# Changes: the load is a core (`fetch.field`); its pure halves are in `_django.deferred`.

from __future__ import annotations

from collections.abc import Generator, Iterable
from typing import Any

from asyncopation._django import deferred, fetch
from asyncopation._django.save import deferred_among
from asyncopation.engine.runner import Core, Scopeless
from asyncopation.fetch.field import fetch_many_core, fetch_one_core

__all__ = ["load_core", "load_deferred"]


def load_deferred(obj: Any, attnames: Iterable[str]) -> Generator[Any, Any, None]:
    """In a core of ``run_core``: load the deferred ones of ``attnames``, which its next stretch reads."""
    missing = deferred_among(obj, attnames)
    if missing:
        yield Scopeless(load_core(obj, missing))


def load_core(obj: Any, attnames: Iterable[str]) -> Core[None]:
    """Load every deferred one of ``attnames`` on ``obj``, in this order, one query each. Raises what
    Django's ``getattr`` raises: ``DoesNotExist`` without a row."""
    for attname in attnames:
        while attname not in obj.__dict__:
            fetch.refuse_nested_target(fetch.LoadAttname(obj, attname), "save")
            fetcher = fetch.resolve(obj, attname)
            value = deferred.field_before_fetch(fetcher, obj)
            if isinstance(value, fetch.LoadAttname):  # the parent chain reads another deferred one
                yield from load_core(obj, [value.attname])
            elif value is fetch.FETCH:
                key = fetcher.key(obj)
                if fetch.has_dimension_fields(fetcher.descriptor):
                    # A new instance would read the deferred dimensions while it is built.
                    yield from fetch_many_core(fetcher, [obj], for_get=True)
                else:
                    yield from fetch_one_core(fetcher, obj)
                if fetcher.key(obj) == key:  # else another task changed it: load the new row
                    deferred.field_after_fetch(fetcher, obj)
