"""Django's session store under ours, and whether a store can be saved on the event loop (ADR-0026 Decision 7).

It is below ``asyncopation.sessions``, so that the middleware can ask without importing the query layer.
"""

from __future__ import annotations

import functools
from typing import Any

from django.contrib.sessions.backends.base import CreateError, UpdateError
from django.contrib.sessions.backends.db import SessionStore
from django.utils.timezone import now

from asyncopation._django.save import own_asave

__all__ = [
    "CreateError",
    "DjangoSessionStore",
    "UpdateError",
    "may_save_on_the_loop",
    "now",
    "saves_on_the_loop",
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


@functools.cache
def may_save_on_the_loop(store: type[Any]) -> bool:
    """Whether the async methods of a session class are ours and leave nothing out. A subclass that overrides a
    synchronous method without its async twin, or whose model has a ``save()`` without an ``asave()``, is saved by
    ``save()`` in the thread, as with Django's store."""
    if not getattr(store, _MARK, False):
        return False
    # What the classes in front define: an async method there stands for the synchronous one behind it.
    twins: set[str] = set()
    for klass in store.__mro__:
        if _MARK in vars(klass):
            break
        twins.update(vars(klass))
        if any(name in vars(klass) and twin not in twins for name, twin in _TWINS.items()):
            return False
    try:
        own_asave(store.get_model_class(), "asave()")
    except NotImplementedError:
        return False
    return True
