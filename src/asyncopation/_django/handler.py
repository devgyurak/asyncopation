"""Django's ASGI handler without a thread for a request that does not need one (ADR-0018).

Django's handler always runs the receivers of ``request_started`` and ``response.close()`` (which sends
``request_finished``) in the thread of the request, for the connections of Django that synchronous code
opened there. A request that never used its thread has none: when nobody else is connected, those
receivers have nothing to do, are not called, and no thread is started. In every other case Django's own
path runs.
"""

# Ported from django/core/handlers/asgi.py::ASGIHandler.handle @ 6.1.3
# Ported from django/http/response.py::HttpResponseBase.close @ 6.1.3
# Changes: `request_started.asend()` is `_started()`; the two `sync_to_async(response.close)()` are
# `_close()`, and `request_finished.asend()` is `_finished()`; the sender is Django's class. Otherwise
# identical. Of `HttpResponseBase.close()` (`_close_here`): without the signal,
# whose receivers have nothing to do, except `reset_urlconf`, which is `set_urlconf(None)`.

from __future__ import annotations

import asyncio
from collections.abc import Iterator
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
from django.http.response import HttpResponseBase
from django.urls import set_script_prefix, set_urlconf

from asyncopation._django.middleware import NATIVE, CsrfViewMiddleware, check_view
from asyncopation._django.threads import as_django_runs_it, request_has_a_thread

__all__ = ["ASGIHandler", "OurMiddlewares"]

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


_caches: Any = caches


# The handler of ours that loads its middlewares in this context, until Django has read the setting.
_loading: ContextVar[list[Any] | None] = ContextVar("asyncopation_loading", default=None)


class _Paths:
    """Before ``list`` or ``tuple`` in the bases: the setting ``MIDDLEWARE``, see ``load_middleware()``."""

    def __reversed__(self) -> Iterator[str]:
        paths: Any = self
        written = [paths[index] for index in range(len(paths) - 1, -1, -1)]
        if loading := _loading.get():
            loading.clear()  # a handler that one of the middlewares makes reads what the project wrote
            return iter([NATIVE.get(path, path) for path in written])
        return iter(written)


class _ListOfPaths(_Paths, list[str]):
    pass


class _TupleOfPaths(_Paths, tuple[str, ...]):
    pass


class OurMiddlewares:
    """Before a handler of Django in the bases: loads our classes in the place of the middlewares that need no
    thread. The server's handler and the one of the test client have it."""

    def load_middleware(self, is_async: bool = False) -> None:
        """Django's, with our classes in the place of the middlewares that need no thread.

        Django imports the classes itself, by the paths in the setting, which it reads once and in reverse. The
        setting becomes a list or tuple that answers this one read with our paths. For everybody else, a handler that
        loads at the same time or a system check, it is what the project wrote."""
        configured = settings.MIDDLEWARE
        if not isinstance(configured, _Paths):
            settings.MIDDLEWARE = (
                _TupleOfPaths(configured)
                if isinstance(configured, tuple)
                else _ListOfPaths(configured)
            )
        token = _loading.set([self])
        try:
            django_s: Any = super()
            django_s.load_middleware(is_async)
        finally:
            _loading.reset(token)

    def adapt_method_mode(self, is_async: bool, method: Any, *args: Any, **kwargs: Any) -> Any:
        """Django's; the ``process_view`` of our CSRF middleware goes to the thread only for a check.

        A package that wraps the methods of middlewares passes another function: it goes to the thread,
        as every synchronous one does."""
        if is_async and getattr(method, "__func__", None) is CsrfViewMiddleware.process_view:
            return check_view(method)
        django_s: Any = super()
        return django_s.adapt_method_mode(is_async, method, *args, **kwargs)


class ASGIHandler(OurMiddlewares, DjangoASGIHandler):
    """``ASGIHandler`` of Django; see the module docstring."""

    async def run_get_response(self, request: Any) -> Any:
        django_s: Any = super()
        response = await django_s.run_get_response(request)
        # The sender of `request_finished`: a receiver may be connected for Django's class.
        response._handler_class = DjangoASGIHandler
        return response

    async def handle(self: Any, scope: Any, receive: Any, send: Any) -> None:
        # Receive the HTTP request body as a stream object.
        try:
            body_file = await self.read_body(receive)
        except RequestAborted:
            return

        with closing(body_file):
            # Request is complete and can be served.
            set_script_prefix(get_script_prefix(scope))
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
        if request_has_a_thread() or not _only_known_receivers(
            signals.request_started, DjangoASGIHandler
        ):
            await signals.request_started.asend(sender=DjangoASGIHandler, scope=scope)

    async def _finished(self) -> None:
        if _nothing_to_release(DjangoASGIHandler):
            set_urlconf(None)
        else:
            await signals.request_finished.asend(sender=DjangoASGIHandler)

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
    return (
        not request_has_a_thread()
        and _only_known_receivers(signals.request_finished, sender)
        and all(
            type(cache).close is BaseCache.close for cache in _caches.all(initialized_only=True)
        )
    )


def _closes_without_blocking(response: Any, request: Any) -> bool:
    """Whether ``response.close()`` itself only closes a request that has no file on disk."""
    return (
        not response.streaming
        and getattr(response.close, "__func__", None) is HttpResponseBase.close
        and all(
            request is not None and closer == request.close for closer in response._resource_closers
        )
        and not getattr(request, "_files", None)
        and not getattr(getattr(request, "_stream", None), "_rolled", False)  # a large body
    )


def _close_here(response: Any) -> None:
    for closer in response._resource_closers:
        with suppress(Exception):
            closer()
    # Free resources that were still referenced.
    response._resource_closers.clear()
    response.closed = True
    set_urlconf(None)
