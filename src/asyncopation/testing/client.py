"""``AsyncClient`` with logins that roll back (ADR-0026 Decision 4)."""

from __future__ import annotations

from typing import Any

from asyncopation._django.client import AsyncClient as OurMiddlewaresClient
from asyncopation._django.client import log_in
from asyncopation.auth.login import alogin

__all__ = ["AsyncClient"]


class AsyncClient(OurMiddlewaresClient):
    """``django.test.AsyncClient`` for tests that roll back: a session of ``asyncopation.sessions.db`` that a request
    changes, and the ``last_login`` of ``alogin()`` and ``aforce_login()``, are written in the transaction of the test.
    ``RollbackTestCase.async_client`` is one."""

    async def _alogin(self, user: Any, backend: str | None = None) -> None:
        await log_in(self, alogin, user, backend)
