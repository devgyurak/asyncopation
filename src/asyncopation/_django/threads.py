"""The thread of the request: how a call goes there, and whether there is one (ADR-0018 Decision 4).

``as_django_runs_it`` is a thread hop: Django's request handler wraps the function in asgiref's
``sync_to_async``, as it does with every synchronous middleware. Django's handler makes the same hop for
the same calls; ours makes it only for some of them. Only ``_django.handler``, ``_django.middleware`` and
``_django.passwords`` (ADR-0026 Decision 3) may import this module (import-linter), and nothing else may use ``adapt_method_mode`` (guard A106).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import asgiref
from django.core.handlers.base import BaseHandler

__all__ = ["as_django_runs_it", "request_has_a_thread"]

_HANDLER: Any = BaseHandler()
# The series whose `SyncToAsync.__call__` was read. Another one may look for the thread somewhere else.
_READ = ("3.13.", "3.14.")


def as_django_runs_it(function: Callable[..., Any]) -> Callable[..., Awaitable[Any]]:
    """``function`` as Django's ASGI handler calls it: in the thread of the request."""
    adapted: Any = _HANDLER.adapt_method_mode(True, function, False)
    return adapted


def _nothing() -> None:
    pass


async def _nothing_async() -> None:
    pass


# What asgiref knows about the threads is in the classes of these two; none of them is ever called.
_to_the_thread: Any = as_django_runs_it(_nothing)
_from_a_thread: Any = _HANDLER.adapt_method_mode(False, _nothing_async, True)


def request_has_a_thread() -> bool:
    """Whether synchronous code of this request ran in its thread, so that a connection of Django's may be
    open there: as ``SyncToAsync.__call__`` looks for the thread. Also when a host (``async_to_sync``)
    gave all its requests one thread, and when asgiref does not tell or is a release we have not read."""
    if not asgiref.__version__.startswith(_READ):
        return True
    try:
        if getattr(_from_a_thread.executors, "current", None) is not None:
            return True
        context = _to_the_thread.thread_sensitive_context.get(None)
        return context is None or context in _to_the_thread.context_to_thread_executor
    except AttributeError:
        return True
