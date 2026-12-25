"""Which write methods a manager has (ADR-0021 Decision 1)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from asyncopation._django import relations as dr
from asyncopation.relations import many, reverse
from asyncopation.relations.common import Write

__all__ = ["related_writes", "relation_method", "writes_relation"]

_MODULES: dict[tuple[str, str], Any] = {dr.MANY: many, dr.REVERSE: reverse, dr.GENERIC: reverse}


def related_writes(manager: Any) -> Any:
    """The module with the writes of a related ``manager`` of Django's; None for anything else."""
    return None if manager is None else _MODULES.get(dr.manager_kind(manager))


def writes_relation(manager: Any, name: str) -> bool:
    """Whether ``name`` of ``manager`` is a relation write of Django's, whatever its QuerySet class defines."""
    return related_writes(manager) is not None and dr.has_method(manager, name)


def relation_method(manager: Any, queryset: Any, name: str) -> Callable[..., Write[None]] | None:
    """The function of ``name`` (``aadd``, ``aremove``, ``aclear`` or ``aset``) for a related ``manager``,
    whose first argument is the manager; None when ``manager`` stands for no relation, or for ``queryset``
    whose own class has a method of that name."""
    if manager is None:
        return None
    if not writes_relation(manager, name):
        if hasattr(type(manager), name) and not hasattr(queryset, name):
            raise NotImplementedError(
                f"{name}() of a {type(manager).__qualname__} is not a relation write of Django's: asyncopation does"
                " not call a method that only a manager class defines"
            )
        return None
    return getattr(related_writes(manager), name)
