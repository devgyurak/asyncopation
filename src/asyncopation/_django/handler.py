"""Django's ASGI handler without a thread for a request that does not need one (ADR-0018).

Django's handler always runs the receivers of ``request_started`` and ``response.close()`` (which sends
``request_finished``) in a thread, for the connections and caches of Django that the request opened
there. When it opened none and nobody else is connected, those receivers have nothing to do: they are
not called and no thread is started. In every other case Django's own path runs.
"""

# Ported from django/core/handlers/asgi.py::ASGIHandler.handle @ 6.1.3
# Ported from django/http/response.py::HttpResponseBase.close @ 6.1.3
# Changes: `request_started.asend()` is `_started()`; the two `sync_to_async(response.close)()` are
# `_close()`, and `request_finished.asend()` is `_finished()`; the request notes the use of Django's
# connections. Otherwise identical. Of `HttpResponseBase.close()` (`_close_here`): without the signal,
# whose receivers have nothing to do, except `reset_urlconf`, which is `set_urlconf(None)`.

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import closing, suppress
from contextvars import ContextVar
from typing import Any

from django.conf import settings
from django.core import signals
from django.core.cache import caches
from django.core.cache.backends.base import BaseCache
from django.core.exceptions import RequestAborted
from django.core.handlers.asgi import ASGIHandler as DjangoASGIHandler
from django.core.handlers.asgi import get_script_prefix  # ty: ignore[missing-module-member] - missing from django-types
from django.db.backends.signals import connection_created
from django.http.response import HttpResponseBase
from django.urls import set_script_prefix, set_urlconf

from asyncopation._django.guard import wrap_statements
from asyncopation._django.middleware import NATIVE
from asyncopation._django.threads import as_django_runs_it

__all__ = ["ASGIHandler"]

# (module, name) of the receivers Django connects itself. By name: they belong to the synchronous
# connections, which nothing here may touch.
_KNOWN_RECEIVERS = frozenset(
    {
        ("django.db", "reset_queries"),
        ("django.db", "close_old_connections"),
        ("django.core.cache", "close_caches"),
        ("django.core.handlers.base", "reset_urlconf"),
    }
)


class _Use:
    """Whether the request used a connection of Django's; shared by its tasks and threads."""

    __slots__ = ("connection",)

    def __init__(self) -> None:
        self.connection = False


_caches: Any = caches
_use: ContextVar[_Use | None] = ContextVar("asyncopation_request_use", default=None)


def _note_use() -> None:
    use = _use.get()
    if use is not None:
        use.connection = True


def _connected(**kwargs: Any) -> None:
    _note_use()


def _statement(execute: Callable[..., Any], sql: Any, params: Any, many: Any, context: Any) -> Any:
    _note_use()
    return execute(sql, params, many, context)


class ASGIHandler(DjangoASGIHandler):
    """``ASGIHandler`` of Django; see the module docstring."""

    def __init__(self) -> None:
        connection_created.connect(_connected, dispatch_uid=_connected)
        wrap_statements(_statement)  # a connection that was already open sends no signal
        super().__init__()

    def load_middleware(self, is_async: bool = False) -> None:
        """Django's, with our classes in the place of the middlewares that need no thread.

        Django imports the classes itself, by the paths in the setting; it is put back at once, so
        that system checks and everybody else see what the project wrote."""
        configured = settings.MIDDLEWARE
        settings.MIDDLEWARE = [NATIVE.get(path, path) for path in configured]
        try:
            django_s: Any = super()
            django_s.load_middleware(is_async)
        finally:
            settings.MIDDLEWARE = configured

    async def handle(self: Any, scope: Any, receive: Any, send: Any) -> None:
        # Receive the HTTP request body as a stream object.
        try:
            body_file = await self.read_body(receive)
        except RequestAborted:
            return

        with closing(body_file):
            # Request is complete and can be served.
            set_script_prefix(get_script_prefix(scope))
            _use.set(_Use())
            await self._started(scope)
            # Get the request and check for basic issues.
            request, error_response = self.create_request(scope, body_file)
            if request is None:
                body_file.close()
                await self.send_response(error_response, send)
                await self._close(error_response, None)
                return

            class RequestProcessed(Exception):
                pass

            response = None
            try:
                try:
                    async with asyncio.TaskGroup() as tg:
                        tg.create_task(self.listen_for_disconnect(receive))
                        response = await self.run_get_response(request)
                        await self.send_response(response, send)
                        raise RequestProcessed
                except* (RequestProcessed, RequestAborted):
                    pass
            except BaseExceptionGroup as exception_group:
                if len(exception_group.exceptions) == 1:
                    raise exception_group.exceptions[0]  # noqa: B904 - as Django
                raise

            if response is None:
                await self._finished()
            else:
                await self._close(response, request)

    async def _started(self, scope: Any) -> None:
        # Django's receivers look after the connections of the thread, and it would be a new one.
        if not _only_known_receivers(signals.request_started, self.__class__):
            await signals.request_started.asend(sender=self.__class__, scope=scope)

    async def _finished(self) -> None:
        if _nothing_to_release(self.__class__):
            set_urlconf(None)
        else:
            await signals.request_finished.asend(sender=self.__class__)

    async def _close(self, response: Any, request: Any) -> None:
        if _closes_without_blocking(response, request) and _nothing_to_release(
            response._handler_class
        ):
            _close_here(response)
        else:
            await as_django_runs_it(response.close)()


def _only_known_receivers(signal: Any, sender: Any) -> bool:
    receivers, async_receivers = signal._live_receivers(sender)
    return not async_receivers and all(
        (getattr(receiver, "__module__", None), getattr(receiver, "__qualname__", None))
        in _KNOWN_RECEIVERS
        for receiver in receivers
    )


def _nothing_to_release(sender: Any) -> bool:
    """Whether the receivers of ``request_finished`` have nothing to do but reset the URLconf."""
    use = _use.get()
    return (
        (use is None or not use.connection)
        and _only_known_receivers(signals.request_finished, sender)
        and all(
            type(cache).close is BaseCache.close for cache in _caches.all(initialized_only=True)
        )
    )


def _closes_without_blocking(response: Any, request: Any) -> bool:
    """Whether ``response.close()`` itself only closes a request without uploaded files."""
    return (
        not response.streaming
        and getattr(response.close, "__func__", None) is HttpResponseBase.close
        and all(
            request is not None and closer == request.close for closer in response._resource_closers
        )
        and not getattr(request, "_files", None)
    )


def _close_here(response: Any) -> None:
    for closer in response._resource_closers:
        with suppress(Exception):
            closer()
    # Free resources that were still referenced.
    response._resource_closers.clear()
    response.closed = True
    set_urlconf(None)
