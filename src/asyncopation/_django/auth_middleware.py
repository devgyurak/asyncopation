"""``AuthenticationMiddleware`` on the event loop (ADR-0018 Decision 2): it only prepares ``request.user``
and ``request.auser``; the user is loaded when one of them is used."""

from __future__ import annotations

from django.contrib.auth.middleware import (
    AuthenticationMiddleware as DjangoAuthenticationMiddleware,
)

from asyncopation._django.middleware import OnTheLoop

__all__ = ["AuthenticationMiddleware"]


class AuthenticationMiddleware(OnTheLoop, DjangoAuthenticationMiddleware):
    pass
