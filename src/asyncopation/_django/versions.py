"""The async versions a project declares of its own synchronous code (ADR-0023): methods of a model, a
QuerySet class or a manager class (:func:`async_override`), and functions that ``on_delete`` or a field's
``default`` name (:func:`async_version_of`). No awaits and no I/O.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Coroutine, Iterator
from dataclasses import dataclass
from types import CodeType, FrameType, FunctionType
from typing import Any
from weakref import WeakKeyDictionary

from django.core.exceptions import (
    FieldFetchBlocked,  # ty: ignore[missing-module-member] - missing from django-types
    SynchronousOnlyOperation,
)

from asyncopation._django.managers import is_django_copy

__all__ = [
    "Caller",
    "Place",
    "async_override",
    "async_version",
    "async_version_of",
    "call_own",
    "caller_of",
    "goes_on",
    "has_version",
    "is_marked",
    "next_version",
    "place_of",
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
        "aget",
        "afirst",
        "alast",
        "aearliest",
        "alatest",
        "acount",
        "aexists",
        "acontains",
        "aaggregate",
        "ain_bulk",
        "aexplain",
    }
)
type _Async = Callable[..., Coroutine[Any, Any, Any]]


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
    ``aq_base(self).a<name>()``: the async version of the next class behind this one that has one, or else
    Asyncopation's implementation. ``super().a<name>()`` ends in Django's own, which runs in a thread, on Django's own connection."""
    if not inspect.iscoroutinefunction(method):
        raise TypeError("async_override decorates an `async def` method")
    name = getattr(method, "__name__", None)
    if name not in _NAMES:
        raise TypeError(
            f"async_override does not know {name}(); it marks {', '.join(sorted(_NAMES))}"
        )
    setattr(method, _MARK, True)
    return method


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


def declares_version(classes: tuple[type, ...], name: str, stop: _Stop) -> bool:
    """Whether one of ``classes`` has a marked ``a<name>()``, also one that another class is in front of."""
    return any(is_marked(value) for _, _, value in _own(classes, f"a{name}", stop))


def has_version(
    classes: tuple[type, ...], name: str, stop: _Stop, what: str, *, inner_read: bool = False
) -> bool:
    """Whether ``classes``, the MRO of a QuerySet or manager class, have a marked ``a<name>()`` to call.
    ``NotImplementedError`` when they have a ``<name>()`` or an ``a<name>()`` that would be skipped.
    ``inner_read``: Django calls ``<name>()`` here from a method of its own, so an ``a<name>()`` that is not
    marked is none of its business, unless it hides a marked one."""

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
        if own is None and inner_read and not declares_version(classes, name, stop):
            return False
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


@dataclass(frozen=True, slots=True)
class Caller:
    """Who calls a base function: the code the call is written in, followed by the code of the methods of the same
    classes that wait for it, and the class the call names (``behind=``)."""

    codes: tuple[CodeType, ...]
    behind: type | None = None


def caller_of(
    frame: FrameType | None, classes: tuple[type, ...], behind: type | None = None
) -> Caller:
    """The caller, when ``frame`` is the frame of the call. (The code and not the frames: a frame holds the
    objects of its function.)"""
    if behind is not None and behind not in classes:
        raise TypeError(f"behind={behind.__qualname__} is no class of a {classes[0].__qualname__}")
    codes: list[CodeType] = []
    while frame is not None:
        if not str(frame.f_globals.get("__name__")).startswith("asyncopation."):
            if codes and not _holders(classes, frame.f_code):
                break
            codes.append(frame.f_code)
        frame = frame.f_back
    return Caller(tuple(codes), behind)


@dataclass(frozen=True, slots=True)
class Place:
    """Where a base function is called: the position of the class in the MRO (-1: in front of all of them), and the
    positions of the versions that run, when the caller is one: its own, and those in front that went on to it."""

    position: int
    running: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class _Found:
    """A code object, the id of its function (which refers to its class, so the cache does not hold it), and how
    many ``__wrapped__`` lie between the attribute of the class and that function."""

    code: CodeType
    function: int
    depth: int


type _Codes = dict[int, _Found]

_CODES: WeakKeyDictionary[type, _Codes] = WeakKeyDictionary()
"""Per class what :func:`_codes` finds."""


def _codes(klass: type) -> _Codes:
    """The code of every function in the body of ``klass``, that of the functions inside of it too. By the id of
    the code: two codes are equal when the same text stands in the same line of two files."""
    found: _Codes = {}
    for name, value in vars(klass).items():
        if is_django_copy(value, name):
            continue  # it refers to the QuerySet's method, whose `self` is a QuerySet
        for function, depth in _functions(value):
            waiting = [function.__code__]
            while waiting:
                code = waiting.pop()
                known = found.get(id(code))
                if known is None or depth < known.depth:
                    found[id(code)] = _Found(code, id(function), depth)
                waiting += [const for const in code.co_consts if isinstance(const, CodeType)]
    return found


def _functions(value: Any) -> Iterator[tuple[FunctionType, int]]:
    """The functions of a class attribute (a method, a decorated one, a property), each with the number of
    ``__wrapped__`` on the way to it."""
    seen: set[int] = set()
    waiting = [(value, 0)]
    while waiting:
        one, depth = waiting.pop()
        if id(one) in seen:
            continue
        seen.add(id(one))
        if isinstance(one, FunctionType):
            yield one, depth
            waiting.append((vars(one).get("__wrapped__"), depth + 1))
        elif isinstance(one, property):
            waiting += [(one.fget, depth), (one.fset, depth), (one.fdel, depth)]
        elif isinstance(one, (classmethod, staticmethod)):
            waiting.append((one.__func__, depth))


def place_of(
    classes: tuple[type, ...], name: str, caller: Caller, what: str, *, within: range | None = None
) -> Place | None:
    """The class the call stands in, as the compiler finds it for ``super()``; None: in none of them. ``within``:
    the positions it can only have; None then also for several."""
    code = caller.codes[0] if caller.codes else None
    holders = _holders(classes, code)
    if not holders:  # a class may have got the method after it was looked at
        for klass in classes:
            _CODES.pop(klass, None)
        holders = _holders(classes, code)
    if within is not None:
        holders = [(at, found) for at, found in holders if at in within]
    several = len({found.function for _, found in holders}) > 1
    if caller.behind is not None:
        position = classes.index(caller.behind)
    elif not holders or (several and within is not None):
        return None
    elif several:
        named = " and ".join(classes[at].__qualname__ for at, _ in holders)
        raise NotImplementedError(
            f"{what} of a {classes[0].__qualname__}: {named} have methods made by one function, and it is not known"
            " which of them calls; name the class, as in `behind=ThatClass`"
        )
    else:
        # One function in several classes was written in the last of them, and `super()` in it means that one. A
        # class that only wraps it (`functools.wraps(Other.method)`) did not write it.
        depth = min(found.depth for _, found in holders)
        position = [at for at, found in holders if found.depth == depth][-1]
    return Place(position, _running(classes, name, caller.codes, position))


def _running(
    classes: tuple[type, ...], name: str, codes: tuple[CodeType, ...], position: int
) -> tuple[int, ...]:
    """The position of the caller when it is the ``a<name>()`` of its class, and of each one in front that waits
    for the next. A method of another name ends the row: it goes on behind its class as ``super()`` does, and what
    stands in front of it did not run."""
    running: list[int] = []
    seen: set[int] = set()
    for code in codes:
        # The functions of one version share its class; the same code again is another class's (made by one function).
        nearest = position - 1 if id(code) in seen else position
        in_front = range(nearest, -1, -1) if running else (position,)
        at = next((at for at in in_front if _is_version(classes[at], name, code)), None)
        if at is None:
            break
        seen = {*seen, id(code)} if at == position else {id(code)}
        running.append(at)
        position = at
    return tuple(dict.fromkeys(running))


def _is_version(klass: type, name: str, code: CodeType) -> bool:
    found = _CODES[klass].get(id(code))
    version = vars(klass).get(f"a{name}")
    return found is not None and any(found.function == id(one) for one, _ in _functions(version))


def _holders(classes: tuple[type, ...], code: CodeType | None) -> list[tuple[int, _Found]]:
    found = []
    for position, klass in enumerate(classes):
        if klass not in _CODES:
            _CODES[klass] = _codes(klass)
        if id(code) in _CODES[klass]:
            found.append((position, _CODES[klass][id(code)]))
    return found


def goes_on(klass: Any, obj: Any) -> Any:
    """``super()`` of ``klass``, which :func:`next_version` answered, for ``obj``."""
    parent: Any = super
    return parent(klass, obj)


def _unversioned(
    classes: tuple[type, ...],
    overrides: list[tuple[int, type, Any]],
    versions: dict[int, Any],
    stands_for_all: Callable[[Any], bool],
) -> type | None:
    """The first class whose override none of ``versions`` (by position) stands for. One stands for the override of
    its own class or of one that class derives from; with ``stands_for_all`` for each that is not in front of it."""
    left = set(versions)
    for position, klass, _ in overrides:
        if any(at <= position and stands_for_all(versions[at]) for at in versions):
            continue
        # Every version that could be the one of this override is spent: which of them it is, nobody can tell.
        rest = {at for at in left if not issubclass(classes[at], klass)}
        if rest == left:
            return klass
        left = rest
    return None


def next_version(
    classes: tuple[type, ...],
    name: str,
    stop: _Stop,
    what: str,
    place: Place | None,
    *,
    ignored: Callable[[type], bool] = lambda klass: False,
    counts: Callable[[type, Any], bool] = lambda klass, version: is_marked(version),
    is_ported: Callable[[Any], bool] = lambda own: False,
    stands_for_all: Callable[[Any], bool] = lambda version: False,
    advice: Callable[[type], str],
    unmarked: str = "is not marked with `@asyncopation.async_override`",
) -> type | None:
    """Where ``what``, a base function, goes on in the MRO ``classes``: ``super()`` of the class that is returned
    has the next ``a<name>()`` behind the ``place`` of the call. None: there is none, the base implementation
    follows. ``NotImplementedError`` when a method in between would be skipped without a word:

    - an ``a<name>()`` that does not end in Asyncopation (``counts``);
    - a ``<name>()`` that ``super()`` would run and no running version stands for;
    - a ``<name>()`` in front of the caller that no version stands for: the synchronous call would have begun there;
    - any version, when the call is written in none of the classes.

    ``ignored`` classes have no version, ``is_ported`` is an override that the base implementation runs, and
    ``advice`` says what to do about an override without a version."""
    versions = [found for found in _own(classes, f"a{name}", stop) if not ignored(found[1])]
    overrides = [found for found in _own(classes, name, stop) if not is_ported(found[2])]
    called = f"{what} of a {classes[0].__qualname__}" if classes else what
    if place is None:
        if versions:
            nearest = versions[0][1].__qualname__
            raise NotImplementedError(
                f"{called}: {nearest} has an a{name}(), and the call is not written in a"
                f" method of these classes, so it is not known whether to skip it; call a{name}() to run it, or name"
                f" the class to go on behind, as in `behind={nearest}`"
            )
        place = Place(-1)
    following = next((found for found in versions if found[0] > place.position), None)
    if following is not None and not counts(following[1], following[2]):
        raise NotImplementedError(
            f"{called}: it would skip the a{name}() of {following[1].__qualname__}, which"
            f" {unmarked}"
        )
    end = len(classes) if following is None else following[0]
    counted = {at: version for at, klass, version in versions if counts(klass, version)}
    # Behind the caller a version stands for an override only while it runs. In front of it `obj.a<name>()` has gone
    # past every override up to the first version, and Python's `super()` past those up to the next, unseen.
    start = min(place.running) if place.running else place.position + 1
    front = [found for found in overrides if found[0] < place.position]
    behind = [found for found in overrides if start <= found[0] < end]
    passed = _unversioned(classes, front, counted, stands_for_all) or _unversioned(
        classes, behind, {at: counted[at] for at in place.running if at in counted}, stands_for_all
    )
    if passed is not None:
        raise NotImplementedError(
            f"{called}: {passed.__qualname__} overrides {name}(), and no async version stands for it here"
            f" (one counts while it runs: it calls the base implementation in its a{name}() itself); "
            + advice(passed)
        )
    return None if following is None else classes[following[0] - 1]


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
