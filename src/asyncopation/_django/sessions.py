"""Django's session store under ours, and whether a store can be saved on the event loop (ADR-0026 Decision 7).

It is below ``asyncopation.sessions``, so that the middleware can ask without importing the query layer.
"""

from __future__ import annotations

import functools
import inspect
from typing import Any

from django.contrib.sessions.backends.base import CreateError, UpdateError
from django.contrib.sessions.backends.db import SessionStore
from django.db.models import signals
from django.utils import timezone

from asyncopation._django.save import own_asave, refuse_steps

__all__ = [
    "CreateError",
    "DjangoSessionStore",
    "UpdateError",
    "may_save_on_the_loop",
    "refuse_async_init_receivers",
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
_INIT_SIGNALS: dict[str, Any] = {"pre_init": signals.pre_init, "post_init": signals.post_init}
# A receiver may write with Django's ORM or call `transaction.on_commit()`, an async one too: it belongs in the
# transaction of Django's `save()`.
_SIGNALS: tuple[Any, ...] = (*_INIT_SIGNALS.values(), signals.pre_save, signals.post_save)
# What a class of a project may override, but for the async methods and what `_has_django_s_model()` looks at.
_METHODS = frozenset(
    name
    for name in dir(DjangoSessionStore)
    if not name.startswith("__")
    and hasattr(inspect.getattr_static(DjangoSessionStore, name), "__get__")
    and name not in {*_TWINS.values(), "model", "get_model_class"}
)


def may_save_on_the_loop(session: Any, *, in_a_test: bool = False) -> bool:
    """Whether the async methods of a session do all that ``save()`` would do, and block nothing. If not, it is saved
    by ``save()`` in the thread, as with Django's store: also when the project has a model of its own, whose manager,
    fields and ``get_model_class()`` may do anything. ``in_a_test`` that rolls back the thread may not write, so
    only what an ``asave()`` cannot do at all counts there."""
    if not _is_ours(type(session)):
        return False
    if in_a_test:
        return session.is_empty() or _is_saved_by_asave(session.model)
    return (
        _has_django_s_model(type(session))
        and _is_saved_by_asave(session.model)
        and not any(signal.has_listeners(session.model) for signal in _SIGNALS)
    )


def refuse_async_init_receivers(model: type[Any]) -> None:
    """Django calls an async receiver of the two signals of ``Model.__init__()`` with ``async_to_sync``, which cannot run
    on the event loop. Its own store builds the instances in a thread."""
    for name, signal in _INIT_SIGNALS.items():
        if signal._live_receivers(model)[1]:
            raise NotImplementedError(
                f"{model.__name__} has an async receiver of {name}, which cannot run while asyncopation loads or"
                " saves a session; make it synchronous, or use SESSION_ENGINE ="
                ' "django.contrib.sessions.backends.db"'
            )


@functools.cache
def _is_ours(store: type[Any]) -> bool:
    """Whether the store is ours and what a project overrides has an async method beside it, in the same class: one
    further in front calls only async methods of the classes behind it."""
    if not getattr(store, _MARK, False):
        return False
    ours: Any = {}
    for klass in store.__mro__:
        if klass in DjangoSessionStore.__mro__:
            continue
        methods = vars(klass)
        if _MARK in methods:
            ours = methods
            continue
        for name in methods.keys() & _METHODS:
            twin = _TWINS.get(name)
            # Behind our class its async methods hide those of the project. A method without a twin,
            # `get_session_cookie_age()` for example, may block.
            if twin is None or twin in ours or twin not in methods:
                return False
    return True


@functools.cache
def _has_django_s_model(store: type[Any]) -> bool:
    return all(
        inspect.getattr_static(store, name) is inspect.getattr_static(DjangoSessionStore, name)
        for name in ("model", "get_model_class")
    )


@functools.cache
def _is_saved_by_asave(model: type[Any]) -> bool:
    try:
        own_asave(model, "asave()")
        refuse_steps(model, "asave()")
    except NotImplementedError:
        return False
    return True
