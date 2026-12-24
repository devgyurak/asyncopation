"""Django's own middlewares without a thread per call (ADR-0018 Decision 2).

``MiddlewareMixin.__acall__`` runs ``process_request`` and ``process_response`` of every middleware in a
thread, because it cannot know what they do. These do no I/O, except where a method below says so, and
run on the event loop. The handler puts them in the place of Django's classes; settings do not change.

``AuthenticationMiddleware`` is in ``auth_middleware``: its module needs ``django.contrib.auth`` installed.
"""

# Ported from django/utils/deprecation.py::MiddlewareMixin.__acall__ @ 6.1.3
# Changes: `process_request` and `process_response` are called directly unless `in_thread_before` or
# `in_thread_after` asks for the thread Django always uses.

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.contrib.messages.middleware import MessageMiddleware as DjangoMessageMiddleware
from django.contrib.messages.storage.base import BaseStorage
from django.contrib.sessions.middleware import SessionMiddleware as DjangoSessionMiddleware
from django.middleware.clickjacking import XFrameOptionsMiddleware as DjangoXFrameOptionsMiddleware
from django.middleware.common import CommonMiddleware as DjangoCommonMiddleware
from django.middleware.csp import (  # ty: ignore[import-not-found] - missing from django-types
    ContentSecurityPolicyMiddleware as DjangoContentSecurityPolicyMiddleware,
)
from django.middleware.csrf import CsrfViewMiddleware as DjangoCsrfViewMiddleware
from django.middleware.security import SecurityMiddleware as DjangoSecurityMiddleware

from asyncopation._django.threads import as_django_runs_it

__all__ = [
    "NATIVE",
    "CommonMiddleware",
    "ContentSecurityPolicyMiddleware",
    "CsrfViewMiddleware",
    "MessageMiddleware",
    "OnTheLoop",
    "SecurityMiddleware",
    "SessionMiddleware",
    "XFrameOptionsMiddleware",
]

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


class OnTheLoop:
    """Before a ``MiddlewareMixin`` in the bases: runs its two methods on the event loop."""

    get_response: Any

    def in_thread_before(self, request: Any) -> bool:
        """Whether ``process_request`` may block for this request."""
        return False

    def in_thread_after(self, request: Any, response: Any) -> bool:
        """Whether ``process_response`` may block for this response."""
        return False

    async def __acall__(self, request: Any) -> Any:
        response = None
        process_request = getattr(self, "process_request", None)
        if process_request is not None:
            if self.in_thread_before(request):
                process_request = as_django_runs_it(process_request)
                response = await process_request(request)
            else:
                response = process_request(request)
        response = response or await self.get_response(request)
        process_response = getattr(self, "process_response", None)
        if process_response is not None:
            if self.in_thread_after(request, response):
                process_response = as_django_runs_it(process_response)
                response = await process_response(request, response)
            else:
                response = process_response(request, response)
        return response


class SecurityMiddleware(OnTheLoop, DjangoSecurityMiddleware):
    pass


class CommonMiddleware(OnTheLoop, DjangoCommonMiddleware):
    pass


class XFrameOptionsMiddleware(OnTheLoop, DjangoXFrameOptionsMiddleware):
    pass


class ContentSecurityPolicyMiddleware(OnTheLoop, DjangoContentSecurityPolicyMiddleware):
    pass


class CsrfViewMiddleware(OnTheLoop, DjangoCsrfViewMiddleware):
    """In the thread: the check of an unsafe request, which reads the form (perhaps from a temporary
    file) and may call the project's failure view, and everything when the token is in the session."""

    def in_thread_before(self, request: Any) -> bool:
        return settings.CSRF_USE_SESSIONS

    def in_thread_after(self, request: Any, response: Any) -> bool:
        return settings.CSRF_USE_SESSIONS

    async def process_view(  # ty: ignore[incompatible-method-override] - the handler awaits it
        self, request: Any, callback: Any, callback_args: Any, callback_kwargs: Any
    ) -> Any:
        check: Any = super().process_view
        if request.method not in SAFE_METHODS or settings.CSRF_USE_SESSIONS:
            check = as_django_runs_it(check)
            return await check(request, callback, callback_args, callback_kwargs)
        return check(request, callback, callback_args, callback_kwargs)


class SessionMiddleware(OnTheLoop, DjangoSessionMiddleware):
    """In the thread: saving the session."""

    def in_thread_after(self, request: Any, response: Any) -> bool:
        return settings.SESSION_SAVE_EVERY_REQUEST or getattr(
            getattr(request, "session", None), "modified", False
        )


class MessageMiddleware(OnTheLoop, DjangoMessageMiddleware):
    """In the thread: storing messages that were added or read, which may use the session."""

    def in_thread_after(self, request: Any, response: Any) -> bool:
        messages = getattr(request, "_messages", None)
        if messages is None:
            return False
        own_update = type(messages).update is not BaseStorage.update
        return own_update or messages.used or messages.added_new


# Django's dotted path -> ours.
NATIVE: dict[str, str] = {
    "django.middleware.security.SecurityMiddleware": f"{__name__}.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware": f"{__name__}.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware": f"{__name__}.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware": f"{__name__}.XFrameOptionsMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware": (
        f"{__name__}.ContentSecurityPolicyMiddleware"
    ),
    "django.contrib.sessions.middleware.SessionMiddleware": f"{__name__}.SessionMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware": f"{__name__}.MessageMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware": (
        "asyncopation._django.auth_middleware.AuthenticationMiddleware"
    ),
}
