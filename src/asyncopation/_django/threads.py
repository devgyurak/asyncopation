"""The one place where a call goes to the worker thread of the request (ADR-0018 Decision 4).

Not a thread hop of ours: it asks Django's request handler to adapt a synchronous callable, which is
what the handler does with every synchronous middleware and with ``response.close()``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from django.core.handlers.base import BaseHandler

__all__ = ["as_django_runs_it"]

_HANDLER: Any = BaseHandler()


def as_django_runs_it(function: Callable[..., Any]) -> Callable[..., Awaitable[Any]]:
    """``function`` as Django's ASGI handler calls it: in the thread of the request."""
    adapted: Any = _HANDLER.adapt_method_mode(True, function, False)
    return adapted
