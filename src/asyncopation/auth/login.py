"""``alogin()``: Django's, with ``last_login`` written on our connection (ADR-0026 Decision 4)."""

from __future__ import annotations

from typing import Any

from asyncopation._django.last_login import (
    behind_lazy,
    django_s_alogin,
    is_a_model,
    left_to_us,
    take_the_place_of_django_s,
)
from asyncopation.writes.api import asave, refuse_model

__all__ = ["alogin"]


async def alogin(request: Any, user: Any, backend: str | None = None) -> None:
    """``django.contrib.auth.alogin()``, whose write of ``last_login`` belongs to an open ``async_atomic()`` block and to
    a test that rolls back. It is the last step, after the receivers of ``user_logged_in``: when one of them raises, it is
    not written."""
    model = behind_lazy(user)
    if is_a_model(model):
        refuse_model(type(model), "alogin()")  # before the login
    take_the_place_of_django_s()
    with left_to_us(user, request) as users:
        await django_s_alogin(request, user, backend)
    for logged_in in users:
        await asave(logged_in, update_fields=["last_login"])
