"""Which code of its own a model has for ``save``, ``delete`` and ``refresh_from_db`` (ADR-0014 Decision 2,
ADR-0013 Decision 1, ADR-0019).

``AsyncModel``'s own methods are ours, not the model's. A class that derives from it says so with
:data:`ASYNC_MODEL`: an ``async def`` method it defines ends in ``AsyncModel``'s, never in Django's thread hop.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from django.core.exceptions import SynchronousOnlyOperation
from django.db.models import Model

__all__ = [
    "ASYNC_MODEL",
    "Own",
    "async_version",
    "async_version_of",
    "bypassed",
    "call_own",
    "is_async_model",
    "nearest",
    "refuse_bypassed",
    "refuse_own",
]

ASYNC_MODEL = "_asyncopation_async_model"
_DJANGO_S = {
    name: vars(Model)[name]
    for sync in ("save", "delete", "refresh_from_db")
    for name in (sync, f"a{sync}")
}


@dataclass(frozen=True, slots=True)
class Own:
    """What a class of a model's MRO defines, and the position of that class. ``value`` is ``None`` when the class
    switches the method off (``delete = None``): Django's call of it raises, so ours must not run."""

    position: int
    klass: type
    value: Any


def is_async_model(klass: type) -> bool:
    """Whether ``klass`` derives from ``AsyncModel``."""
    return getattr(klass, ASYNC_MODEL, False)


def _is_the_mixin(klass: type) -> bool:
    return ASYNC_MODEL in vars(klass)


def nearest(model: Any, name: str, *, behind_the_mixin: bool = False) -> Own | None:
    """The first class of ``model``'s MRO (of the part after ``AsyncModel``) that defines ``name`` itself.
    ``AsyncModel``'s method does not count; behind Django's own nothing runs."""
    behind = not behind_the_mixin
    for position, klass in enumerate(model.__mro__):
        if _is_the_mixin(klass):
            behind = True
            continue
        if not behind or name not in vars(klass):
            continue
        value = vars(klass)[name]
        return None if value is _DJANGO_S[name] else Own(position, klass, value)
    return None


def bypassed(
    model: Any,
    sync: str,
    *,
    stands_for_all: Callable[[Any], bool] = lambda twin: False,
    is_ported: Callable[[Any], bool] = lambda own: False,
) -> Own | None:
    """The nearest override of ``sync()`` that no ``a<sync>()`` stands for: ``super().a<sync>()`` would pass it
    without a word. An ``async def`` method stands for one override, of its own class or of one that class derives
    from: a mixin beside the override knows nothing of it. Django's own ``a<sync>`` stands for none."""
    free: list[type] = []
    for position, klass in enumerate(model.__mro__):
        twin, own = vars(klass).get(f"a{sync}"), vars(klass).get(sync)
        if own is _DJANGO_S[sync]:
            return None
        if twin not in (None, _DJANGO_S[f"a{sync}"]) and not _is_the_mixin(klass):
            if stands_for_all(twin):
                return None
            if is_async_model(klass):
                free.append(klass)
        if sync in vars(klass) and not is_ported(own):
            # Every twin that could be the one of this override is spent: which of them it is, nobody can tell.
            left = [known for known in free if not issubclass(known, klass)]
            if left == free:
                return Own(position, klass, own)
            free = left
    return None


def refuse_own(model: Any, sync: str, advice: str) -> None:
    """``NotImplementedError`` when the model overrides ``sync()`` or its ``a``-twin, which the port of
    Django's method would bypass."""
    for name in (sync, f"a{sync}"):
        if nearest(model, name) is not None:
            raise NotImplementedError(
                f"a{sync}() of a {model.__name__}: the model overrides {name}(), which"
                f" asyncopation's port of Django's Model.{sync} would bypass; {advice}"
            )


def refuse_bypassed(model: Any, sync: str) -> None:
    """``NotImplementedError`` when ``AsyncModel.a<sync>()`` would leave out code of the model: a
    ``sync()`` without an ``a<sync>()`` that stands for it, or an ``a<sync>()`` of a class behind the mixin."""
    twin = f"a{sync}"
    behind = nearest(model, twin, behind_the_mixin=True)
    if behind is not None:
        raise NotImplementedError(
            f"{twin}() of a {model.__name__}: {behind.klass.__name__}, which does not derive from"
            f" AsyncModel, overrides {twin}(), and asyncopation does not skip it; derive it from AsyncModel"
        )
    own = bypassed(model, sync)
    if own is None:
        return
    name = own.klass.__name__
    if twin in vars(own.klass):
        advice = f"derive {name} from AsyncModel, so that its {twin}() counts"
    else:
        advice = (
            f"define `async def {twin}(self, ...)` in {name}, which calls `await super().{twin}(...)` for the"
            " base implementation"
        )
    raise NotImplementedError(
        f"{twin}() of a {model.__name__}: {name} overrides {sync}(), which asyncopation cannot run on the event"
        f" loop, and asyncopation does not skip it; {advice}"
    )


# -- functions of the project that Django calls while it deletes (ADR-0023 Decisions 4 to 7) ----------------
_ASYNC_VERSIONS: dict[Any, Callable[..., Coroutine[Any, Any, Any]]] = {}


def async_version_of[F: Callable[..., Coroutine[Any, Any, Any]]](
    function: Callable[..., Any],
) -> Callable[[F], F]:
    """Declare the async version of a function that ``on_delete=SET(function)`` calls, or of an ``on_delete``
    handler::

        def get_sentinel_user():
            return User.objects.get_or_create(username="deleted")[0]

        @async_version_of(get_sentinel_user)
        async def aget_sentinel_user():
            user, _ = await User.aobjects.aget_or_create(username="deleted")
            return user

    ``adelete()`` awaits it, with the same arguments, where Django calls ``function``. The model keeps
    ``function``, so migrations and the synchronous ORM do not change. A function that does not query needs
    no async version."""

    def declare(version: F) -> F:
        if not inspect.iscoroutinefunction(version):
            raise TypeError("async_version_of() decorates an `async def` function")
        known = _ASYNC_VERSIONS.setdefault(function, version)
        if known is not version and _place(known) != _place(
            version
        ):  # else: the module was reloaded
            raise TypeError(f"{_name(function)} has an async version already: {_name(known)}")
        _ASYNC_VERSIONS[function] = version
        return version

    if not callable(function) or inspect.iscoroutinefunction(function):
        raise TypeError("async_version_of() takes the synchronous function that Django calls")
    return declare


def _place(function: Any) -> tuple[Any, Any]:
    return getattr(function, "__module__", None), getattr(function, "__qualname__", None)


def _name(function: Any) -> str:
    module, name = _place(function)
    return f"{module}.{name}" if module and name else repr(function)


def async_version(function: Any) -> Callable[..., Coroutine[Any, Any, Any]] | None:
    """The declared async version of ``function``."""
    try:
        return _ASYNC_VERSIONS.get(function)
    except TypeError:  # not hashable, so it cannot have been declared
        return None


def call_own(function: Any, *args: Any) -> Any:
    """``function(*args)``, code of the project without an async version, on the event loop. Its first query
    raises Django's ``SynchronousOnlyOperation``, here with a note that names the way out."""
    if inspect.iscoroutinefunction(function):
        raise NotImplementedError(
            f"{_name(function)} is `async def`, and Django never awaits what on_delete calls; give on_delete a"
            " synchronous function and declare this one with `@asyncopation.async_version_of(...)`"
        )
    try:
        return function(*args)
    except SynchronousOnlyOperation as error:
        error.add_note(
            f"{_name(function)} queries the database. Declare its async version with"
            " `@asyncopation.async_version_of(...)`, and adelete() awaits that instead."
        )
        raise
