"""Django's session store under ours, and whether a store can be saved on the event loop (ADR-0026 Decision 7).

It is below ``asyncopation.sessions``, so that the middleware can ask without importing the query layer.
"""

from __future__ import annotations

import functools
from typing import Any

from django.contrib.sessions.backends.base import CreateError, UpdateError
from django.contrib.sessions.backends.db import SessionStore
from django.utils import timezone

from asyncopation._django.save import own_asave

__all__ = [
    "CreateError",
    "DjangoSessionStore",
    "UpdateError",
    "may_save_on_the_loop",
    "saves_on_the_loop",
    "timezone",
]

# `Any`: django-types knows none of the async methods.
DjangoSessionStore: Any = SessionStore

_MARK = "_asyncopation_saves_on_the_loop"


def saves_on_the_loop[T: type](store: T) -> T:
    """Marks the class whose async methods run on our connections."""
    setattr(store, _MARK, True)
    return store


def _twins() -> dict[str, str]:
    """The synchronous methods of Django's store that have an async one: ``{"save": "asave", ...}``."""
    names = {}
    for name in dir(DjangoSessionStore):
        bare = name.lstrip("_")
        twin = f"{name[: len(name) - len(bare)]}a{bare}"
        if not name.startswith("__") and hasattr(DjangoSessionStore, twin):
            names[name] = twin
    return names


_TWINS = _twins()


def may_save_on_the_loop(session: Any) -> bool:
    """Whether the async methods of a session are ours and leave nothing out. When its class overrides a synchronous
    method without its async twin, or its model a ``save()`` without an ``asave()``, it is saved by ``save()`` in the
    thread, as with Django's store."""
    return _has_every_twin(type(session)) and _has_asave(session.model)


@functools.cache
def _has_every_twin(store: type[Any]) -> bool:
    if not getattr(store, _MARK, False):
        return False
    # What the classes in front define: an async method there stands for the synchronous one behind it.
    in_front: set[str] = set()
    ours: Any = {}
    for klass in store.__mro__:
        if klass in DjangoSessionStore.__mro__:
            continue
        methods = vars(klass)
        if _MARK in methods:
            ours = methods
            continue
        in_front.update(methods)
        for name, twin in _TWINS.items():
            # Behind our class its async methods hide those of the project.
            if name in methods and (twin in ours or twin not in in_front):
                return False
    return True


@functools.cache
def _has_asave(model: type[Any]) -> bool:
    try:
        own_asave(model, "asave()")
    except NotImplementedError:
        return False
    return True
