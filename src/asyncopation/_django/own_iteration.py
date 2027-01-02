"""The methods a project overrides to change the rows of a QuerySet class, which Django calls when it reads rows and
Asyncopation does not (ADR-0023 Decision 11). Nothing is refused for them: ``manage.py check`` names them
(``asyncopation.W004``). No awaits and no I/O of ours.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from django.db.models import QuerySet

from asyncopation._django.managers import (
    MANAGER_METHOD_CODE,
    is_django_copy,
    queryset_class_of,
)

__all__ = ["ITERATION", "skipped_iteration"]

ITERATION = ("_fetch_all", "_prefetch_related_objects", "__iter__", "aiterator", "__aiter__")


def skipped_iteration(model: Any) -> Iterator[tuple[Any, type, str]]:
    """``(manager, class, method)`` for each such method of the managers of ``model`` and their QuerySet classes, once
    for a class that several managers have. The class is the one that defines the method."""
    seen: set[tuple[type, str]] = set()
    for manager in model._meta.managers:
        for found in (*_of_the_queryset_class(_queryset_class(manager)), *_of_the_manager(manager)):
            if found not in seen:
                seen.add(found)
                yield manager, *found


def _queryset_class(manager: Any) -> type:
    """A ``get_queryset()`` of the project may need what a check has not: a table, a tenant. The class that
    ``from_queryset()`` was given is then all there is to see."""
    try:
        found = queryset_class_of(manager)
    except Exception:
        found = None
    if isinstance(found, type) and issubclass(found, QuerySet):
        return found
    return getattr(manager, "_queryset_class", None) or QuerySet


def _of_the_queryset_class(queryset_class: type) -> Iterator[tuple[type, str]]:
    for name in ITERATION:
        owner = next(klass for klass in queryset_class.__mro__ if name in vars(klass))
        if vars(owner)[name] is not vars(QuerySet)[name]:
            yield owner, name


def _of_the_manager(manager: Any) -> Iterator[tuple[type, str]]:
    """``Manager.aiterator()`` is the QuerySet's. One that the manager class defines itself is called by Django."""
    owner = next((klass for klass in type(manager).__mro__ if "aiterator" in vars(klass)), None)
    if MANAGER_METHOD_CODE is None or owner is None:
        return
    if not is_django_copy(vars(owner)["aiterator"], "aiterator"):
        yield owner, "aiterator"
