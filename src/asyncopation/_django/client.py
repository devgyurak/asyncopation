"""Django's ``AsyncClient`` with the middlewares of our handler (ADR-0026 Decision 4).

Django's saves a session in a thread, on Django's connection, whatever its store. A test that rolls back
refuses that.
"""

# Ported from django/test/client.py::ClientMixin._alogin @ 6.1.4
# Changes: the caller gives the ``alogin()`` that it calls; no branch for a false session, which has neither
# a key nor data (the cookie was no key), and is as good as the new one that Django makes then.

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from django.http import HttpRequest
from django.test.client import (
    AsyncClient as DjangoAsyncClient,
)
from django.test.client import (
    AsyncClientHandler as DjangoHandler,
)

from asyncopation._django.handler import OurMiddlewares
from asyncopation._django.middleware import IN_A_TEST

__all__ = ["AsyncClient", "log_in"]


class _Handler(OurMiddlewares, DjangoHandler):
    @property
    def __class__(self) -> Any:
        """The sender of ``request_started``: a receiver may be connected for Django's class."""
        return DjangoHandler

    async def get_response_async(self, request: Any) -> Any:
        setattr(request, IN_A_TEST, True)
        django_s: Any = super()
        return await django_s.get_response_async(request)


class AsyncClient(DjangoAsyncClient):
    """``django.test.AsyncClient`` for tests that roll back: a session of ``asyncopation.sessions.db`` that a request
    changes is saved in the transaction of the test. ``RollbackTestCase.async_client`` is one."""

    def __init__(self, enforce_csrf_checks: bool = False, *args: Any, **kwargs: Any) -> None:
        super().__init__(enforce_csrf_checks, *args, **kwargs)
        self.handler = _Handler(enforce_csrf_checks)


async def log_in(
    client: Any, alogin: Callable[..., Awaitable[None]], user: Any, backend: Any
) -> None:
    # Create a fake request to store login details.
    request: Any = HttpRequest()
    request.session = await client.asession()
    await alogin(request, user, backend)
    # Save the session values.
    await request.session.asave()
    client._set_login_cookies(request)
