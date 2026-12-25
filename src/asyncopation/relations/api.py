"""Which write methods a manager has (ADR-0021 Decision 1)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from asyncopation._django import relations as dr
from asyncopation.relations import many, reverse
from asyncopation.relations.common import Write

__all__ = ["related_writes", "relation_method"]

_MODULES: dict[tuple[str, str], Any] = {dr.MANY: many, dr.REVERSE: reverse, dr.GENERIC: reverse}


def related_writes(manager: Any) -> Any:
    """The module with the writes of a related ``manager`` of Django's; None for anything else."""
    return None if manager is None else _MODULES.get(dr.manager_kind(manager))


def relation_method(manager: Any, queryset: Any, name: str) -> Callable[..., Write[None]] | None:
    """The function of ``name`` (``aadd``, ``aremove``, ``aclear`` or ``aset``) for a related ``manager``,
    whose first argument is the manager; None when ``manager`` stands for no relation, or for ``queryset``
    whose own class has a method of that name."""
    if manager is None:
        return None
    module = related_writes(manager)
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
