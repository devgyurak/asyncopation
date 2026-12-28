"""``AsyncClient`` with logins that roll back (ADR-0026 Decision 4)."""

from __future__ import annotations

from typing import Any

from asyncopation._django.client import AsyncClient as OurMiddlewaresClient
from asyncopation.auth.login import last_login_on_our_connection

__all__ = ["AsyncClient"]


class AsyncClient(OurMiddlewaresClient):
    """``django.test.AsyncClient`` for tests that roll back: a session of ``asyncopation.sessions.db`` that a request
    changes, and the ``last_login`` of ``alogin()`` and ``aforce_login()``, are written in the transaction of the test.
    ``RollbackTestCase.async_client`` is one."""

    async def _alogin(self, user: Any, backend: str | None = None) -> None:
        async with last_login_on_our_connection(user):
            django_s: Any = super()
            await django_s._alogin(user, backend)
