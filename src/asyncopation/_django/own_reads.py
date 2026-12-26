"""The read methods a project overrides in a QuerySet class (ADR-0023 Decision 11): which declared async version
runs, and what is refused because it would be skipped. No awaits and no I/O.

Django's ``acount()`` runs ``count()`` of the QuerySet class in a thread, so an override counts there. That of a
manager class does not: ``Manager.acount()`` is the QuerySet's. The manager is therefore asked for an ``acount()``
only, which Django would call.
"""

from __future__ import annotations

from typing import Any

from django.db.models import Manager, QuerySet

from asyncopation._django.create import (
    Base,
    inner_steps,
    queryset_version,
    version_layer,
    version_target,
)
from asyncopation._django.managers import BaseManager, is_django_copy
from asyncopation._django.versions import declares_version

__all__ = ["READS", "own_read", "read_version", "refuse_own_get", "refuse_own_reads"]

READS = (
    "get", "first", "last", "earliest", "latest", "count", "exists", "contains", "aggregate", "in_bulk", "explain",
)  # fmt: skip


# What has to be Django's own for the port to be right without another look: compared at every read, because a
# class may be patched, and cheaper than a cache that would have to notice.
_DJANGO_S = {
    name: tuple((one, vars(QuerySet)[one]) for one in (name, f"a{name}", *inner_steps(name)))
    for name in READS
}


def _is_django_s(queryset_class: type, name: str) -> bool:
    if queryset_class is QuerySet:
        return True
    for attribute, django_s in _DJANGO_S[name]:
        if getattr(queryset_class, attribute) is not django_s:
            return False
    return True


def read_version(manager: Any, queryset: Any, name: str, base: Base | None) -> Any:
    """The object whose ``a<name>()`` is the project's version of the read ``name``; None: the port runs.
    ``manager`` and ``base`` are what ``aq()`` and ``aq_base()`` were given. ``NotImplementedError`` for an
    override without a version."""
    if base is not None and isinstance(base.source, BaseManager):
        if _has_none(base.source, name):
            base = None
    elif manager is not None and _has_none(manager, name):
        manager = None
    if manager is None and base is None and _is_django_s(type(queryset), name):
        return None
    version = version_layer(manager, queryset, name, base=base)
    return None if version is None else version_target(manager, queryset, version, None)


def _has_none(manager: Any, name: str) -> bool:
    """Whether the class of ``manager`` has no ``a<name>()`` but Django's."""
    manager_class = type(manager)
    return manager_class is Manager or is_django_copy(
        getattr(manager_class, f"a{name}", None), f"a{name}"
    )


def own_read(queryset: Any, name: str, what: str) -> bool:
    """Whether the class of ``queryset`` has a declared version of the read ``name``, which ``what`` calls where
    Django calls ``name``. ``NotImplementedError`` for an override without one. (An unmarked ``a<name>()`` alone
    is not looked at: Django calls ``name`` there.)"""
    if _is_django_s(type(queryset), name):
        return False
    return queryset_version(queryset, name, f"{what} runs a{name}()", inner_read=True)


def refuse_own_reads(manager: Any, queryset: Any, name: str, what: str) -> None:
    """``NotImplementedError`` when ``what``, which cannot call it, would skip a ``name()`` or an ``a<name>()`` of
    the class of ``queryset``, or the ``a<name>()`` of that of ``manager`` (None: it comes from none)."""
    queryset_class = type(queryset)
    own = None
    if manager is not None and not _has_none(manager, name):
        own = type(manager)
    elif not _is_today_s(queryset_class, name) or not _is_today_s(queryset_class, f"a{name}"):
        own = queryset_class
    if own is not None:
        raise NotImplementedError(
            f"{what}: {own.__qualname__} has a {name}() or a{name}() of its own, which a query that"
            f" is compiled once cannot run; call aq(queryset).a{name}() (or aq(manager)) instead"
        )


def refuse_own_get(queryset: Any, attname: str) -> None:
    """``NotImplementedError`` for a class with a ``get()`` or a declared ``aget()`` of its own, before one query
    loads the deferred ``attname`` of several objects (a key that a prefetch, a delete or a save reads): Django
    would call ``get()`` for each object."""
    queryset_class = type(queryset)
    if not _is_today_s(queryset_class, "get") or declares_version(
        queryset_class.__mro__, "get", lambda value, name: value is vars(QuerySet)[name]
    ):
        raise NotImplementedError(
            f"the deferred field {attname!r} has to be loaded here, and {queryset_class.__qualname__} has a get()"
            " or aget() of its own, which Django calls for each object and this query would skip; select the"
            " field with the objects, or load it with afetch() before"
        )


def _is_today_s(queryset_class: Any, attribute: str) -> bool:
    """Whether the class has the ``attribute`` that ``QuerySet`` has now, which a library may have patched."""
    return getattr(queryset_class, attribute) is vars(QuerySet)[attribute]
