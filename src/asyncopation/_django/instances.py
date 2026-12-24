"""Building the instances of a plain model without ``Model.__init__`` (ADR-0017).

``Model.from_db`` calls the model class with every value, and ``Model.__init__`` sends two signals and
runs one ``setattr`` per field. For a model on which none of that can be observed the result is a
``_state`` and one ``__dict__`` entry per loaded field, which is what the function returned here writes.
"""

# Ported from django/db/models/base.py::Model.__init__, Model.from_db @ 6.1.3
# Changes: only the path of an instance built from a row (positional values, no keyword arguments),
# for a model that `_is_plain` accepts. The signals have no receiver, so they are not sent; the values
# go to `__dict__` in one update, which is what `setattr` does with a `DeferredAttribute` and with a
# `ForeignKeyDeferredAttribute` whose relation is not cached yet. The latter asks the state whether it is,
# for a value that is not None, and that creates the empty `fields_cache`: created here too, first, so
# that `vars(_state)` and a pickle of the instance are Django's. A deferred field is left out instead of
# being passed as `DEFERRED`. The names are worked out once per evaluation, not per row.

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from django.db.models import Model
from django.db.models.base import ModelState
from django.db.models.fields.related_descriptors import ForeignKeyDeferredAttribute  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.query_utils import DeferredAttribute
from django.db.models.signals import post_init, pre_init

__all__ = ["plain_from_db"]

# What `Model` has when this module is first imported: a later replacement on `Model` is noticed too.
_INIT: Any = Model.__init__
_FROM_DB: Any = Model.from_db.__func__
_PLAIN_DESCRIPTORS = frozenset({DeferredAttribute, ForeignKeyDeferredAttribute})


def plain_from_db(
    model_cls: Any, fetch_mode: Any, init_list: list[str]
) -> Callable[[str, Any, Any], Any] | None:
    """A replacement for ``model_cls.from_db`` bound to ``fetch_mode``, for rows that hold the
    fields ``init_list``; None when the model needs Django's."""
    if not _is_plain(model_cls):
        return None
    names = [field.attname for field in model_cls._meta.concrete_fields]
    if len(init_list) != len(names):
        # As from_db() reads a row with deferred fields: the loaded ones, in the model's order.
        names = [name for name in names if name in init_list]
        if len(names) != len(init_list):
            return None
    keys = [
        position
        for position, name in enumerate(names)
        if type(getattr(model_cls, name)) is ForeignKeyDeferredAttribute
    ]
    new = object.__new__

    def from_db(db: str, field_names: Any, values: Any) -> Any:
        state: Any = ModelState()
        for position in keys:
            if values[position] is not None:
                state.fields_cache = {}
                break
        state.adding = False
        state.db = db
        state.fetch_mode = fetch_mode
        instance = new(model_cls)
        attributes = instance.__dict__
        attributes["_state"] = state
        attributes.update(zip(names, values, strict=True))
        return instance

    return from_db


def _is_plain(model_cls: Any) -> bool:
    """Whether nothing can observe that ``Model.__init__`` and ``from_db`` did not run.

    Asked once per evaluation and model: a receiver may be connected, and a method replaced, between
    two evaluations.
    """
    return (
        getattr(model_cls.from_db, "__func__", None) is _FROM_DB
        and model_cls.__init__ is _INIT
        # A base class after Model in the MRO: `Model.__init__` calls it.
        and super(Model, model_cls).__init__ is object.__init__
        and model_cls.__new__ is object.__new__
        and model_cls.__setattr__ is object.__setattr__
        and model_cls.__getattribute__ is object.__getattribute__
        and not hasattr(model_cls, "_state")  # a descriptor of that name would see the state
        and type(model_cls).__call__ is type.__call__
        and all(
            type(getattr(model_cls, field.attname, None)) in _PLAIN_DESCRIPTORS
            for field in model_cls._meta.concrete_fields
        )
        and not pre_init.has_listeners(model_cls)
        and not post_init.has_listeners(model_cls)
    )
