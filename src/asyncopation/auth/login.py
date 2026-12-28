"""``alogin()``: Django's, with ``last_login`` written on our connection (ADR-0026 Decision 4)."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from typing import Any

from asyncopation._django.last_login import behind_lazy, django_s_alogin, left_to_us
from asyncopation.writes.api import asave, refuse_model

__all__ = ["alogin", "last_login_on_our_connection"]


async def alogin(request: Any, user: Any, backend: str | None = None) -> None:
    """``django.contrib.auth.alogin()``, whose write of ``last_login`` belongs to an open ``async_atomic()`` block and to
    a test that rolls back. It is the last step, after the receivers of ``user_logged_in``: when one of them raises, it is
    not written."""
    async with last_login_on_our_connection(user):
        await django_s_alogin(request, user, backend)


@contextlib.asynccontextmanager
async def last_login_on_our_connection(user: Any) -> AsyncGenerator[None]:
    """Around a login of ``user`` by Django. A user that ``asave()`` would refuse is refused before the login."""
    refuse_model(type(behind_lazy(user)), "alogin()")
    with left_to_us() as users:
        yield
    for logged_in in users:
        await asave(logged_in, update_fields=["last_login"])
