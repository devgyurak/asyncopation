"""``ASYNCOPATION["password"]``: call the project's password function safely (ADR-0027).

Vendor-neutral: no database library is imported here. The function is called once for every
connection that a driver tries to open; the returned string is checked, and an error it raises is
carried through the driver library in :class:`PasswordCallError` so that the library cannot
translate it (asyncmy turns ``OSError`` into ``OperationalError(2003)``, for example).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import types
from collections import UserDict, UserList, deque
from collections.abc import Callable, ItemsView, KeysView, Mapping, ValuesView
from types import MappingProxyType
from typing import Any, NoReturn

from django.core.exceptions import ImproperlyConfigured

__all__ = [
    "PasswordCallError",
    "PasswordFunction",
    "any_failure",
    "check_password_function",
    "contents",
    "interrupted_call",
    "is_generated_timeout",
    "is_password_error",
    "password_error",
    "password_error_summary",
    "raise_carried",
    "raise_password_error",
]

_MARKED = (
    object()
)  # the value of a mark: an exception that answers to every attribute has none of it
_MARK = "_asyncopation_password_error"
_TIMEOUT_MARK = "_asyncopation_password_generated_timeout"
_INTERRUPTED = "_asyncopation_password_interrupted"  # on the CancelledError of an outer deadline

_failures = False  # whether a call of any password function has failed in this process


def any_failure() -> bool:
    """Whether a password function has failed since the process started: before that no log record
    can carry such an error, and the log filter has nothing to look for."""
    return _failures


def _mark(error: BaseException, *marks: str) -> None:
    global _failures
    _failures = True
    with contextlib.suppress(AttributeError, TypeError):
        for mark in marks:
            object.__setattr__(error, mark, _MARKED)


def _has_mark(error: BaseException, mark: str = _MARK) -> bool:
    try:
        return getattr(error, mark, None) is _MARKED
    except Exception:
        return False


class PasswordCallError(Exception):
    """Private: carries the function's error through a driver library unchanged."""

    __slots__ = ("error",)

    error: BaseException | None

    def __init__(self, error: BaseException) -> None:
        super().__init__(f"the password function failed with {type(error).__name__}")
        self.error = error


def _function_name(function: Any) -> str:
    name = getattr(function, "__qualname__", None)
    if isinstance(name, str):
        return name
    return type(function).__qualname__


def _declared_async(value: Any) -> bool:
    """Whether ``value`` is a Python function declared with ``async def`` itself.

    Exact types are checked (not ``isinstance``) so that a proxy that reports a function's
    ``__class__`` or forwards its ``__code__`` is not accepted, nor is a synchronous function
    marked with ``inspect.markcoroutinefunction()``: their body runs inline on the event loop
    before returning an awaitable, which would bypass the timeout and could block the loop.
    """
    if type(value) is types.MethodType:
        value = value.__func__
    if type(value) is not types.FunctionType:
        return False
    return bool(value.__code__.co_flags & inspect.CO_COROUTINE)


def _is_async_callable(value: Any) -> bool:
    if not callable(value):
        return False
    value_type = type(value)
    if (
        issubclass(value_type, functools.partial)
        and value_type.__call__ is functools.partial.__call__
    ):
        return _is_async_callable(value.func)
    if _declared_async(value):
        return True
    try:
        call = value_type.__call__
    except AttributeError:
        return False
    return _declared_async(call)


def check_password_function(alias: str, value: Any) -> Callable[[str], Any]:
    """Validate the configured value; raises ``ImproperlyConfigured`` (ADR-0027 Decision 3)."""
    where = f"DATABASES[{alias!r}]['ASYNCOPATION']['password']"
    if isinstance(value, str):
        raise ImproperlyConfigured(
            f"{where} must be an async function, not a dotted path: import it in the settings"
            " and name the function itself."
        )
    if not callable(value) or not _is_async_callable(value):
        raise ImproperlyConfigured(
            f"{where} must be an async function (an async def or an object whose __call__ is one),"
            f" not {type(value).__name__}."
        )
    return value


class PasswordFunction:
    """One alias's password function: the timeout, last error and the private exception.

    Calls may overlap (pool workers, the probe), so only the last error and the success that
    clears it are kept; nothing else is stateful.
    """

    def __init__(
        self,
        alias: str,
        function: Callable[[str], Any],
        timeout: float,
        *,
        remember: bool = True,
        encoding: str | None = None,
    ) -> None:
        self.alias = alias
        self.function = function
        self.timeout = timeout
        self._remember_errors = remember
        self._encoding = encoding
        self._name = _function_name(function)
        self._last_error: BaseException | None = None
        self._generation = 0
        self._active: dict[int, int] = {}
        self._deadlines: set[asyncio.Timeout] = set()  # of the calls under way
        self._stopped = False

    @property
    def last_error(self) -> BaseException | None:
        """The error of the last failed call until a call succeeds or ``forget()``."""
        return self._last_error

    @property
    def in_call(self) -> bool:
        """Whether a call of the function of the current generation is under way."""
        return self._active.get(self._generation, 0) > 0

    def timeout_error(self, limit: float | None = None) -> TimeoutError:
        seconds = self.timeout if limit is None else limit
        error = TimeoutError(
            f"the password function {self._name} for {self.alias!r} was still running when the "
            f"timeout of {seconds:g} seconds expired"
        )
        _mark(error, _MARK, _TIMEOUT_MARK)
        return error

    def _stopped_error(self) -> Exception:
        from django.db import OperationalError

        error = OperationalError(
            f"the connection pool of {self.alias!r} is closed: it was before the password function "
            f"{self._name} gave a password"
        )
        _mark(error, _MARK)
        return error

    def borrow_timeout_cause(self) -> BaseException | None:
        """A borrow timeout chains to the last failure, else the active call's named timeout."""
        if self.last_error is not None:
            return self.last_error
        if self.in_call:
            return self.timeout_error()
        return None

    def startup_timeout_cause(self, limit: float) -> BaseException | None:
        """A startup timeout names the active call's timeout (with any previous failure as its cause)."""
        if self.in_call:
            error = self.timeout_error(limit)
            if self.last_error is not None:
                error.__cause__ = self.last_error
            return error
        return self.last_error

    def forget(self) -> None:
        """Drop the stored error (the driver's ``close()``) and ignore calls already under way."""
        self._last_error = None
        self._generation += 1

    def _remember(self, error: BaseException, generation: int) -> None:
        _mark(error, _MARK)
        if self._remember_errors:
            # The stored error keeps no frames (ADR-0027 Decision 5), nor do the errors it holds.
            pending: list[BaseException] = [error]
            seen: set[int] = set()
            while pending:
                current = pending.pop()
                if id(current) in seen:
                    continue
                seen.add(id(current))
                BaseException.with_traceback(current, None)
                pending.extend(
                    item
                    for item in (current.__cause__, current.__context__, *current.args)
                    if isinstance(item, BaseException)
                )
                if isinstance(current, BaseExceptionGroup):
                    pending.extend(current.exceptions)
            if generation == self._generation:
                self._last_error = error

    def stop(self) -> None:
        """Forget as :meth:`forget` does, end the calls under way and refuse new ones: the pool closes.

        A call ends as at its deadline, so it is the function that is cancelled and not the task
        that called it (a worker of the pool, which has to finish by itself).
        """
        self.forget()
        self._stopped = True
        now = asyncio.get_running_loop().time()
        for deadline in self._deadlines:
            if not deadline.expired():
                deadline.reschedule(now)

    def _failed(self, error: BaseException, generation: int) -> PasswordCallError:
        self._remember(error, generation)
        return PasswordCallError(error)

    async def __call__(self) -> str:
        generation = self._generation
        if self._stopped:
            raise PasswordCallError(self._stopped_error())
        task = asyncio.current_task()
        cancelled_before = task.cancelling() if task is not None else 0
        if cancelled_before:
            await asyncio.sleep(0)
        loop = asyncio.get_running_loop()
        limit = loop.time() + self.timeout
        deadline = asyncio.timeout_at(limit)
        result: Any = None
        failure: BaseException | None = None
        try:
            try:
                async with deadline:
                    self._active[generation] = self._active.get(generation, 0) + 1
                    self._deadlines.add(deadline)
                    try:
                        result = await self.function(self.alias)
                    finally:
                        self._deadlines.discard(deadline)
                        remaining = self._active[generation] - 1
                        if remaining:
                            self._active[generation] = remaining
                        else:
                            del self._active[generation]
            except (Exception, asyncio.CancelledError) as exc:
                failure = exc
            # First what happened to the call, then what the function made of it: it may catch the
            # cancellation and return a password, or raise an error of its own.
            if task is not None and task.cancelling() > cancelled_before:
                if not isinstance(failure, asyncio.CancelledError):
                    failure = asyncio.CancelledError()
                    try:
                        await asyncio.sleep(0)  # a cancel that was not delivered yet is raised here
                    except asyncio.CancelledError as exc:
                        failure = exc
                # It may be the function's own, with a text of its own: no log shows it.
                _mark(failure, _MARK)
                with contextlib.suppress(AttributeError, TypeError):
                    object.__setattr__(failure, _INTERRUPTED, self.timeout_error())
                raise failure
            # The event loop may resume the function before it runs the callback of the deadline.
            if self._stopped or deadline.expired() or loop.time() >= limit:
                failure = self._stopped_error() if self._stopped else self.timeout_error()
            elif failure is None:
                failure = self._refused(result)
            if failure is not None:
                raise self._failed(failure, generation) from None
            if generation == self._generation:
                self._last_error = None
            return result
        finally:
            del failure, result

    def _refused(self, result: Any) -> Exception | None:
        """What is wrong with a result of the function; never says the value."""
        if not isinstance(result, str):
            return TypeError(
                f"the password function {self._name} must return str, got {type(result).__name__}"
            )
        if self._encoding is not None:
            try:
                result.encode(self._encoding)
            except UnicodeEncodeError:
                return ValueError(
                    f"the password function {self._name} returned text that cannot be encoded as "
                    f"{self._encoding}"
                )
        return None


def password_error(exc: BaseException) -> BaseException | None:
    """The original error if ``exc`` is our private carrier, else ``None``; drops the carrier."""
    if not isinstance(exc, PasswordCallError):
        return None
    error = exc.error
    if error is None:
        return None
    exc.error = None
    exc.__traceback__ = None
    exc.__context__ = None
    exc.__cause__ = None
    return error


def raise_password_error(error: BaseException) -> NoReturn:
    """Raise ``error`` itself, keeping its cause, context, suppression flag and traceback.

    The attributes are restored in ``finally`` because raising inside an ``except`` block (of the
    driver, for the carrier, or of the caller) would otherwise replace the function's
    ``__context__`` with the exception that is being handled there.
    A ``CancelledError`` the function raised while the task was not cancelled is wrapped in an
    ``OperationalError`` so that it is an error, not a cancellation.
    """
    if isinstance(error, asyncio.CancelledError):
        from django.db import OperationalError

        wrapped = OperationalError(f"the password function failed with {type(error).__name__}")
        try:
            raise wrapped from error
        finally:
            del wrapped, error
    cause = error.__cause__
    context = error.__context__
    suppressed = error.__suppress_context__
    try:
        raise error
    finally:
        with contextlib.suppress(AttributeError, TypeError):
            error.__cause__ = cause
            error.__context__ = context
            error.__suppress_context__ = suppressed
        del error, cause, context, suppressed


def raise_carried(exc: BaseException) -> None:
    """Raise the function's own error if ``exc`` carries one."""
    error = password_error(exc)
    if error is not None:
        try:
            raise_password_error(error)
        finally:
            del exc, error


def interrupted_call(exc: BaseException) -> TimeoutError | None:
    """The named timeout of the password call that ``exc``, the ``TimeoutError`` of an outer deadline,
    interrupted. The ``CancelledError`` behind ``exc`` carries it, so a borrow pays nothing for it."""
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        error = getattr(current, _INTERRUPTED, None)
        if isinstance(error, TimeoutError):
            return error
        seen.add(id(current))
        current = current.__cause__  # `asyncio.timeout()` raises from the cancellation
    return None


def _password_failure(exc: BaseException) -> BaseException | None:
    pending: list[Any] = [exc]
    seen: set[int] = set()
    containers = (
        Mapping,
        dict,
        list,
        tuple,
        set,
        frozenset,
        deque,
        MappingProxyType,
        UserDict,
        UserList,
        KeysView,
        ItemsView,
        ValuesView,
    )
    while pending:
        current = pending.pop()
        kind = type(current)
        if current is None or issubclass(kind, (str, bytes, bytearray)):
            continue
        if not issubclass(kind, (BaseException, *containers)):
            continue
        if id(current) in seen:
            continue
        seen.add(id(current))
        if issubclass(kind, BaseException):
            if issubclass(kind, PasswordCallError):
                if current.error is not None:
                    return current.error
            elif _has_mark(current):
                return current
            with contextlib.suppress(Exception):
                for argument in getattr(current, "args", ()) or ():
                    pending.append(argument)
            if issubclass(kind, BaseExceptionGroup):
                pending.extend(current.exceptions)
            if current.__context__ is not None:
                pending.append(current.__context__)
            if current.__cause__ is not None:  # looked at first
                pending.append(current.__cause__)
        else:
            pending.extend(contents(current))
    return None


def contents(container: Any) -> list[Any]:
    """The items of ``container``, with the keys and values of a mapping; none when reading it fails.

    A subclass of a builtin type is read as that type, without the methods of the subclass: it may
    belong to a log record that has nothing to do with a password.
    """
    kind = type(container)
    with contextlib.suppress(Exception):
        if issubclass(kind, dict):
            return [*dict.keys(container), *dict.values(container)]
        for builtin in (list, tuple, set, frozenset, deque):
            if issubclass(kind, builtin):
                return list(builtin.__iter__(container))
        if issubclass(kind, Mapping):
            return [*container.keys(), *container.values()]
        return list(container)
    return []


def is_generated_timeout(exc: BaseException) -> bool:
    """Whether ``exc`` is the named timeout made by :meth:`PasswordFunction.timeout_error`."""
    return _has_mark(exc, _TIMEOUT_MARK)


def is_password_error(exc: BaseException) -> bool:
    """Whether ``exc`` (or its cause) came from the project's password function."""
    if issubclass(type(exc), PasswordCallError) or _has_mark(exc):
        return True
    try:
        cause = exc.__cause__
    except Exception:
        return False
    return cause is not None and _has_mark(cause)


def password_error_summary(exc: BaseException) -> str | None:
    """A safe description of a password-function failure wrapped by ``exc``, if there is one.

    It names only the error class, never the provider's message (which may hold a credential).
    """
    error = _password_failure(exc)
    if error is None:
        return None
    return f"the password function failed with {type(error).__name__}"
