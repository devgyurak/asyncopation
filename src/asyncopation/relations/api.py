"""Which write methods a manager has (ADR-0021 Decision 1)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from asyncopation._django import relations as dr
from asyncopation.relations import many, reverse
from asyncopation.relations.common import Write

__all__ = ["is_many", "relation_method"]

_MODULES: dict[tuple[str, str], Any] = {dr.MANY: many, dr.REVERSE: reverse, dr.GENERIC: reverse}


def is_many(manager: Any) -> bool:
    """Whether ``manager`` is a many-to-many manager: its rows are related by a through table."""
    return manager is not None and dr.manager_kind(manager) == dr.MANY


def relation_method(manager: Any, queryset: Any, name: str) -> Callable[..., Write[None]] | None:
    """The function of ``name`` (``aadd``, ``aremove``, ``aclear`` or ``aset``) for a related ``manager``,
    whose first argument is the manager; None when ``manager`` stands for no relation, or for ``queryset``
    whose own class has a method of that name."""
    if manager is None:
        return None
    module = _MODULES.get(dr.manager_kind(manager))
    if module is None:
        if hasattr(type(manager), name) and not hasattr(queryset, name):
            raise NotImplementedError(
                f"{name}() of a {type(manager).__qualname__}: only the related managers Django makes are"
                " supported, not another class with such a method"
            )
        return None
    # A foreign key that is not nullable gives its manager no `aremove()` and `aclear()`: AttributeError.
    getattr(manager, name)
    return getattr(module, name)
