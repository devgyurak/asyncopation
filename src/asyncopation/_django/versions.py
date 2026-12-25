"""The async versions a project declares of its own synchronous code (ADR-0023): methods of a model, a
QuerySet class or a manager class (:func:`async_override`), and functions that ``on_delete`` or a field's
``default`` name (:func:`async_version_of`). No awaits and no I/O.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Coroutine, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, cast

from django.core.exceptions import (
    FieldFetchBlocked,  # ty: ignore[missing-module-member] - missing from django-types
    SynchronousOnlyOperation,
)

__all__ = [
    "async_override",
    "async_version",
    "async_version_of",
    "call_own",
    "goes_on",
    "has_version",
    "is_marked",
    "next_version",
    "refuse_unversioned",
]

_MARK = "_asyncopation_async_override"
_NAMES = frozenset(
    {
        "asave",
        "adelete",
        "acreate",
        "abulk_create",
        "aupdate",
        "abulk_update",
        "aget_or_create",
        "aupdate_or_create",
    }
)
type _Async = Callable[..., Coroutine[Any, Any, Any]]


@dataclass(frozen=True, slots=True)
class _Running:
    """A marked version while it runs, and the one it runs inside of."""

    method: Any
    name: str
    outer: _Running | None


_RUNNING: ContextVar[_Running | None] = ContextVar("asyncopation_running_version", default=None)
"""Tells the base functions which class calls them, as the class body tells ``super()``."""


# -- methods -----------------------------------------------------------------------------------------------
def async_override[F: _Async](method: F) -> F:
    """Mark an ``async def a<name>()`` of a model, a QuerySet class or a manager class as the async version of
    its ``<name>()``::

        class Article(models.Model):
            def save(self, **kwargs):
                self.slug = slugify(self.title)
                super().save(**kwargs)

            @asyncopation.async_override
            async def asave(self, **kwargs):
                self.slug = slugify(self.title)
                await asyncopation.asave_base(self, **kwargs)

    Asyncopation calls it where Django calls ``<name>()``. Where that one calls ``super().<name>()``, the async
    version calls ``asave_base(self)``, ``adelete_base(self)`` or, in a QuerySet or manager class,
    ``aq_base(self).a<name>()``: the marked version of the next class that has one, or else Asyncopation's
    implementation. ``super().a<name>()`` ends in Django's own, which runs in a thread, on Django's own connection."""
    if not inspect.iscoroutinefunction(method):
        raise TypeError("async_override decorates an `async def` method")
    name = getattr(method, "__name__", None)
    if name not in _NAMES:
        raise TypeError(
            f"async_override does not know {name}(); it marks {', '.join(sorted(_NAMES))}"
        )

    @functools.wraps(method)
    async def version(self: Any, /, *args: Any, **kwargs: Any) -> Any:
        token = _RUNNING.set(_Running(version, name, _RUNNING.get()))
        try:
            return await method(self, *args, **kwargs)
        finally:
            _RUNNING.reset(token)

    setattr(version, _MARK, True)
    return cast("F", version)


def is_marked(method: Any) -> bool:
    return getattr(method, _MARK, False) is True


type _Stop = Callable[[Any, str], bool]
"""Whether a class attribute is Django's own method of that name: what is behind it does not run."""


def _own(classes: tuple[type, ...], name: str, stop: _Stop) -> Iterator[tuple[int, type, Any]]:
    for position, klass in enumerate(classes):
        if name in vars(klass):
            value = vars(klass)[name]
            if stop(value, name):
                return
            yield position, klass, value


def has_version(classes: tuple[type, ...], name: str, stop: _Stop, what: str) -> bool:
    """Whether ``classes``, the MRO of a QuerySet or manager class, have a marked ``a<name>()`` to call.
    ``NotImplementedError`` when they have a ``<name>()`` or an ``a<name>()`` that would be skipped."""

    def owner(klass: type) -> str:
        given = classes[0].__qualname__
        return given if klass is classes[0] else f"{given} (through {klass.__qualname__})"

    own = next(_own(classes, name, stop), None)
    version = next(_own(classes, f"a{name}", stop), None)
    if version is None:
        if own is None:
            return False
        problem = f"{owner(own[1])} overrides {name}()"
    elif not is_marked(version[2]):
        problem = f"{owner(version[1])} defines an a{name}() that is not marked"
    elif own is not None and own[0] < version[0]:
        problem = f"{owner(own[1])} overrides {name}() below the class whose a{name}() it inherits"
    else:
        return True
    raise NotImplementedError(
        f"{what}: {problem}, and asyncopation does not skip it; define `async def a{name}(self, ...)` there,"
        " decorated with `@asyncopation.async_override`, that calls"
        f" `await asyncopation.aq_base(self).a{name}(...)` for the base implementation"
    )


def refuse_unversioned(classes: tuple[type, ...], name: str, stop: _Stop) -> None:
    """``NotImplementedError`` when the base implementation of ``a<name>()`` would skip a ``<name>()`` that no
    marked version stands for. A version stands for one override, of its own class or of one that class derives
    from, as ``super()`` goes on to the next."""
    free: list[type] = []
    for klass in classes:
        value, version = vars(klass).get(name), vars(klass).get(f"a{name}")
        if name in vars(klass) and stop(value, name):
            return
        if is_marked(version):
            free.append(klass)
        if name in vars(klass):
            left = [known for known in free if not issubclass(known, klass)]
            if left == free:
                raise NotImplementedError(
                    f"aq_base(...).a{name}() would skip the {name}() of {klass.__qualname__}, which has no async"
                    f" version; define `async def a{name}(self, ...)` there, decorated with"
                    " `@asyncopation.async_override`, and call it with `super()`, or do its work in yours"
                    " without the base implementation"
                )
            free = left


def _caller(classes: tuple[type, ...]) -> int | None:
    """The position of the class among ``classes`` whose marked version runs, the innermost one."""
    running = _RUNNING.get()
    while running is not None:
        for position, klass in enumerate(classes):
            if vars(klass).get(running.name) is running.method:
                return position
        running = running.outer
    return None


def goes_on(klass: Any, obj: Any) -> Any:
    """``super()`` of ``klass``, which :func:`next_version` answered, for ``obj``."""
    parent: Any = super
    return parent(klass, obj)


def next_version(
    classes: tuple[type, ...],
    name: str,
    stop: _Stop,
    what: str,
    *,
    ignored: Callable[[type], bool] = lambda klass: False,
) -> type | None:
    """Where ``what``, a base function, goes on in the MRO ``classes``: ``super()`` of the class that is returned
    has the next marked ``a<name>()``. None: no other version is left, the base implementation follows.

    The class that calls is the one whose version runs. Outside of every version there is none: the one version
    the classes have is left out then, and with several ``NotImplementedError`` says that it is not known which."""
    versions = [
        position for position, klass, _ in _own(classes, f"a{name}", stop) if not ignored(klass)
    ]
    caller = _caller(classes)
    if caller is None:
        if len(versions) > 1:
            named = " and ".join(classes[position].__qualname__ for position in versions)
            raise NotImplementedError(
                f"{what} of a {classes[0].__qualname__}: {named} each have an a{name}(), and it is not known which"
                f" of them calls; call it in a method marked with `@asyncopation.async_override`, or, in a class"
                f" that derives from AsyncModel, call `super().a{name}()`"
            )
        return None
    # The same function in two classes runs once: `super()` in it means the class it was written in.
    calling = vars(classes[caller]).get(f"a{name}")
    for position in versions:
        version = vars(classes[position])[f"a{name}"]
        if position <= caller or version is calling:
            continue
        if not is_marked(version):
            raise NotImplementedError(
                f"{what} of a {classes[0].__qualname__}: it would skip the a{name}() of"
                f" {classes[position].__qualname__}, which is not marked with `@asyncopation.async_override`; mark"
                f" it, or, in a class that derives from AsyncModel, call `super().a{name}()`"
            )
        return classes[position - 1]
    return None


# -- functions ---------------------------------------------------------------------------------------------
_VERSIONS: dict[Any, _Async] = {}


def async_version_of[F: _Async](function: Callable[..., Any]) -> Callable[[F], F]:
    """Declare the async version of a function that Django calls while it deletes: that of
    ``on_delete=SET(function)``, an ``on_delete`` handler, or the ``default`` of a ``SET_DEFAULT`` field::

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
        known = _VERSIONS.get(function, version)
        if known is not version and _place(known) != _place(
            version
        ):  # else: the module was reloaded
            raise TypeError(f"{_name(function)} has an async version already: {_name(known)}")
        _VERSIONS[function] = version
        return version

    if not callable(function) or inspect.iscoroutinefunction(function):
        raise TypeError("async_version_of() takes the synchronous function that Django calls")
    if str(getattr(function, "__module__", "")).startswith("django."):
        raise TypeError(
            f"async_version_of() takes a function of your own, not Django's {_name(function)}: for SET(function)"
            " the function in it, for a method of a model or QuerySet class use `@async_override`"
        )
    return declare


def _place(function: Any) -> tuple[Any, Any]:
    return getattr(function, "__module__", None), getattr(function, "__qualname__", None)


def _name(function: Any) -> str:
    module, name = _place(function)
    return f"{module}.{name}" if module and name else repr(function)


def async_version(function: Any) -> _Async | None:
    """The declared async version of ``function``."""
    try:
        return _VERSIONS.get(function)
    except TypeError:  # not hashable, so it cannot have been declared
        return None


def call_own(function: Any, *args: Any, name: Any = None) -> Any:
    """``function(*args)``, code of the project (``name``, when another function calls it) without an async
    version, on the event loop. Its first query raises Django's ``SynchronousOnlyOperation``, here with a note
    that names the way out."""
    named = _name(name or function)
    try:
        result = function(*args)
    except (SynchronousOnlyOperation, FieldFetchBlocked) as error:
        error.add_note(
            f"{named} queries the database. Declare its async version with"
            " `@asyncopation.async_version_of(...)`, and adelete() awaits that instead."
        )
        raise
    if inspect.isawaitable(result):
        if inspect.iscoroutine(result):
            result.close()
        raise NotImplementedError(
            f"{named} answered an awaitable, and Django never awaits it; name a synchronous function in the"
            " model and declare this one with `@asyncopation.async_version_of(...)`"
        )
    return result
