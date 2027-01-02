"""What the manager-level ``aobjects`` object reads from Django's managers (ADR-0009 Decisions 4, 6).

``BaseManager._get_queryset_methods`` copies QuerySet methods onto a manager class as
``manager_method(self, *a, **kw): return getattr(self.get_queryset(), name)(*a, **kw)``. Every
copy shares that one code object, which nothing else (``functools.wraps``, a user decorator, a
new ``from_queryset`` class) changes, so it is how a copy is told from a method the manager class
defines itself. The code object is read once from ``Manager.filter``; if Django ever changes the
copies, ``MANAGER_METHOD_CODE`` is ``None`` and every name is taken from the manager, which is
always correct for `aobjects` (one QuerySet clone more); `is_django_copy` then takes no method for a
copy, and reads and writes through a manager are refused until the port is adapted. Nothing here runs I/O.
"""

from __future__ import annotations

import weakref
from types import CodeType, FunctionType
from typing import Any

from django.db.models import Manager, QuerySet
from django.db.models.manager import BaseManager

__all__ = [
    "DJANGO_QUERYSET_SOURCES",
    "MANAGER_METHOD_CODE",
    "BaseManager",
    "default_manager",
    "is_django_copy",
    "is_queryset_copy",
    "is_queryset_only",
    "manager_definitions",
    "queryset_class_of",
]

# `co_qualname` of the copies `_get_queryset_methods` makes (a drift test pins it).
_COPY_QUALNAME = f"{BaseManager._get_queryset_methods.__qualname__}.<locals>.create_method.<locals>.manager_method"


def _copy_code() -> CodeType | None:
    code = getattr(Manager.filter, "__code__", None)
    if isinstance(code, CodeType) and code.co_qualname == _COPY_QUALNAME:
        return code
    return None


MANAGER_METHOD_CODE: CodeType | None = _copy_code()

# Django's own manager methods that return a fresh ``get_queryset()`` result (``all()`` returns it
# unchained), whatever ``get_queryset`` override they call.
DJANGO_QUERYSET_SOURCES = frozenset({BaseManager.all, BaseManager.get_queryset})

# Per manager class: name -> copied by `_get_queryset_methods`. Weak keys, because `from_queryset`
# creates classes at run time; a class patched after its first lookup is not re-read.
_ROUTES: weakref.WeakKeyDictionary[type, dict[str, bool]] = weakref.WeakKeyDictionary()


def _resolve_copy(cls: type, name: str) -> bool:
    for klass in cls.__mro__:
        if name in vars(klass):
            value = vars(klass)[name]
            return (
                isinstance(value, FunctionType)
                and value.__code__ is MANAGER_METHOD_CODE
                and value.__name__ == name
            )
    return False


def is_queryset_copy(manager: Any, name: str) -> bool:
    """Whether ``name`` on ``manager`` is a QuerySet method Django copied, unchanged, onto its class.

    An attribute in the manager instance's ``__dict__``, a method the class (or a base) defines,
    an override, an alias (``published = Manager.filter``: same code, other name) and a decorated
    copy are not.
    """
    if MANAGER_METHOD_CODE is None or name in vars(manager):
        return False
    cls = type(manager)
    routes = _ROUTES.get(cls)
    if routes is None:
        routes = _ROUTES[cls] = {}
    copied = routes.get(name)
    if copied is None:
        copied = routes[name] = _resolve_copy(cls, name)
    return copied


def default_manager(model: Any) -> Any:
    """``model._default_manager``: the per-class manager copy whose ``model`` is ``model``."""
    return model._default_manager


def is_queryset_only(manager: Any, name: str) -> bool:
    """Whether Django keeps the QuerySet method ``name`` off ``manager`` (``queryset_only = True``
    on the manager's QuerySet class or a base: Django's ``delete``, ``adelete`` and
    ``resolve_expression``, plus any custom method a user marked)."""
    manager_class = type(manager)
    names = _QUERYSET_ONLY.get(manager_class)
    if names is None:
        queryset_class = getattr(manager_class, "_queryset_class", None) or QuerySet
        names = _QUERYSET_ONLY[manager_class] = _queryset_only_names(queryset_class)
    return name in names


_QUERYSET_ONLY: weakref.WeakKeyDictionary[type, frozenset[str]] = weakref.WeakKeyDictionary()
"""The ``queryset_only`` names of each manager class's QuerySet class (``AsyncObjects.__getattr__``
asks only for a name the manager lacks)."""


def _queryset_only_names(queryset_class: type) -> frozenset[str]:
    """The names whose nearest definition in ``queryset_class``'s MRO is marked ``queryset_only``."""
    names: dict[str, bool] = {}
    for klass in reversed(queryset_class.__mro__):
        for attribute, value in vars(klass).items():
            names[attribute] = bool(getattr(value, "queryset_only", False))
    return frozenset(attribute for attribute, only in names.items() if only)


def manager_definitions(manager: Any, name: str) -> list[Any]:
    """What the classes of ``manager``'s MRO define as ``name``, nearest first."""
    return [vars(klass)[name] for klass in type(manager).__mro__ if name in vars(klass)]


def is_django_copy(value: Any, name: str) -> bool:
    """Whether ``value`` is the QuerySet method ``name`` as Django copies it onto a manager class."""
    return (
        isinstance(value, FunctionType)
        and value.__code__ is MANAGER_METHOD_CODE
        and value.__name__ == name
    )


def queryset_class_of(manager: Any) -> Any:
    """The class of the QuerySets of ``manager``. A ``get_queryset()`` of the project is called for it."""
    declared = getattr(type(manager), "_queryset_class", None)  # only `from_queryset()` sets it
    # Django only calls it, so a function that makes the QuerySet works there too.
    if type(manager).get_queryset is BaseManager.get_queryset and isinstance(declared, type):
        return declared
    return type(manager.get_queryset())
