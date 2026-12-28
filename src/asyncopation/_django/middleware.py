"""Django's own middlewares without a thread per call (ADR-0018 Decision 2).

``MiddlewareMixin.__acall__`` runs ``process_request`` and ``process_response`` of every middleware in a
thread, because it cannot know what they do. These do no I/O, except where a method below says so, and
run on the event loop. The handler puts them in the place of Django's classes; settings do not change.

``AuthenticationMiddleware`` is in ``auth_middleware``: its module needs ``django.contrib.auth`` installed.
"""

# Ported from django/utils/deprecation.py::MiddlewareMixin.__acall__ @ 6.1.3
# Changes: `process_request` and `process_response` are called directly unless `in_thread_before` or
# `in_thread_after` asks for the thread Django always uses.
# Ported from django/contrib/sessions/middleware.py::SessionMiddleware.process_response @ 6.1.4
# Changes: the async methods of the session, for a store that saves on our connections.

from __future__ import annotations

import inspect
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import FunctionType
from typing import Any

from django.conf import settings
from django.contrib.messages.middleware import MessageMiddleware as DjangoMessageMiddleware
from django.contrib.sessions.exceptions import (
    SessionInterrupted,  # ty: ignore[missing-module-member] - missing from django-types
)
from django.contrib.sessions.middleware import SessionMiddleware as DjangoSessionMiddleware
from django.middleware.clickjacking import XFrameOptionsMiddleware as DjangoXFrameOptionsMiddleware
from django.middleware.common import CommonMiddleware as DjangoCommonMiddleware
from django.middleware.csp import (  # ty: ignore[import-not-found] - missing from django-types
    ContentSecurityPolicyMiddleware as DjangoContentSecurityPolicyMiddleware,
)
from django.middleware.csrf import CsrfViewMiddleware as DjangoCsrfViewMiddleware
from django.middleware.security import SecurityMiddleware as DjangoSecurityMiddleware
from django.utils.cache import patch_vary_headers
from django.utils.http import http_date

from asyncopation._django.sessions import (
    UpdateError,
    is_asked_without_blocking,
    may_save_on_the_loop,
)
from asyncopation._django.threads import as_django_runs_it

__all__ = [
    "IN_A_TEST",
    "NATIVE",
    "CommonMiddleware",
    "ContentSecurityPolicyMiddleware",
    "CsrfViewMiddleware",
    "MessageMiddleware",
    "OnTheLoop",
    "SecurityMiddleware",
    "SessionMiddleware",
    "XFrameOptionsMiddleware",
    "check_view",
    "is_code_of_django",
]

# An attribute of the requests of our test client.
IN_A_TEST = "_asyncopation_in_a_test"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


class OnTheLoop:
    """Before a ``MiddlewareMixin`` in the bases: runs its two methods on the event loop."""

    get_response: Any
    process_response: Any
    # Django's own classes are False after 6.1, so that a chain of them needs one thread and not one per method.
    async_capable = True

    def in_thread_before(self, request: Any) -> bool:
        """Whether ``process_request`` may block for this request."""
        return False

    def in_thread_after(self, request: Any, response: Any) -> bool:
        """Whether ``process_response`` may block for this response."""
        return False

    async def respond_without_blocking(self, request: Any, response: Any) -> Any:
        """The answer of a ``process_response`` that may block: from the thread of the request."""
        return await as_django_runs_it(self.process_response)(request, response)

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
                response = await self.respond_without_blocking(request, response)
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

    def process_view(
        self, request: Any, callback: Any, callback_args: Any, callback_kwargs: Any
    ) -> Any:
        # Not `async`: a package may wrap it in a synchronous function. The handler knows it by identity.
        return super().process_view(request, callback, callback_args, callback_kwargs)


def check_view(process_view: Callable[..., Any]) -> Callable[..., Awaitable[Any]]:
    """The ``process_view`` of :class:`CsrfViewMiddleware` as the handler awaits it."""

    async def checked(request: Any, callback: Any, *args: Any) -> Any:
        if request.method in SAFE_METHODS or getattr(callback, "csrf_exempt", False):
            return process_view(request, callback, *args)  # marks the request, or returns None
        check = as_django_runs_it(process_view)
        return await check(request, callback, *args)

    return checked


class SessionMiddleware(OnTheLoop, DjangoSessionMiddleware):
    """In the thread: saving the session, unless its store does that on our connections (``asyncopation.sessions.db``),
    and creating it when the engine has an ``__init__`` of its own."""

    # Outside of a synchronous middleware Django would load it as a synchronous one, which saves in the thread.
    sync_capable = False

    def in_thread_before(self, request: Any) -> bool:
        store: Any = self.SessionStore
        return not getattr(store.__init__, "__module__", "").startswith("django.")

    def in_thread_after(self, request: Any, response: Any) -> bool:
        session = getattr(request, "session", None)
        if session is None:
            return False
        return (
            settings.SESSION_SAVE_EVERY_REQUEST
            or not is_asked_without_blocking(session)
            or getattr(session, "modified", False)
        )

    async def respond_without_blocking(self, request: Any, response: Any) -> Any:
        # The session of this request, which need not be of the engine in the settings.
        session = getattr(request, "session", None)
        in_a_test = getattr(request, IN_A_TEST, False)
        if not (
            _is_django_s_own(self, "process_response")
            and may_save_on_the_loop(session, in_a_test=in_a_test)
        ):
            return await super().respond_without_blocking(request, response)
        return await self._save_on_the_loop(request, response)

    async def _save_on_the_loop(self, request: Any, response: Any) -> Any:
        """``process_response`` with the async methods of the session."""
        try:
            accessed = request.session.accessed
            modified = request.session.modified
            empty = request.session.is_empty()
        except AttributeError:
            return response
        # First check if we need to delete this cookie.
        # The session should be deleted only if the session is entirely empty.
        if settings.SESSION_COOKIE_NAME in request.COOKIES and empty:
            response.delete_cookie(
                settings.SESSION_COOKIE_NAME,
                path=settings.SESSION_COOKIE_PATH,
                domain=settings.SESSION_COOKIE_DOMAIN,
                samesite=settings.SESSION_COOKIE_SAMESITE,
            )
            need_vary_cookie = True
        else:
            # If the session was accessed, it must be varied on, regardless of
            # whether it was modified or will be saved.
            need_vary_cookie = accessed
            if (modified or settings.SESSION_SAVE_EVERY_REQUEST) and not empty:
                if await request.session.aget_expire_at_browser_close():
                    max_age = None
                    expires = None
                else:
                    max_age = await request.session.aget_expiry_age()
                    expires_time = time.time() + max_age
                    expires = http_date(expires_time)
                # Save the session data and refresh the client cookie.
                # Skip session save for 5xx responses.
                if response.status_code < 500:
                    try:
                        await request.session.asave()
                    except UpdateError as e:
                        raise SessionInterrupted(
                            "The request's session was deleted before the "
                            "request completed. The user may have logged "
                            "out in a concurrent request, for example."
                        ) from e
                    response.set_cookie(
                        settings.SESSION_COOKIE_NAME,
                        request.session.session_key,
                        max_age=max_age,
                        expires=expires,
                        domain=settings.SESSION_COOKIE_DOMAIN,
                        path=settings.SESSION_COOKIE_PATH,
                        secure=settings.SESSION_COOKIE_SECURE or None,
                        httponly=settings.SESSION_COOKIE_HTTPONLY or None,
                        samesite=settings.SESSION_COOKIE_SAMESITE,
                    )
                    # With a session cookie set, it must be varied on.
                    need_vary_cookie = True
        if need_vary_cookie:
            patch_vary_headers(response, ("Cookie",))
        return response


def is_code_of_django(code: Any, path: str) -> bool:
    """By the end of its file name, which it keeps in an installation without source files, and wherever it was
    compiled."""
    return f"/{Path(code.co_filename).as_posix()}".endswith(f"/django/{path}")


def _is_django_s_own(middleware: Any, name: str) -> bool:
    """False when a package put something of its own in the place of the method, to trace it for example; then that runs.
    It may have done so before this module was imported, and may pretend to be the function that it wraps: hence the
    raw attribute, its real type and the file that its code is from."""
    method: Any = inspect.getattr_static(middleware, name)
    return type(method) is FunctionType and is_code_of_django(
        method.__code__, "contrib/sessions/middleware.py"
    )


class MessageMiddleware(OnTheLoop, DjangoMessageMiddleware):
    """In the thread: storing messages that were added or read, which may use the session, and everything
    with a storage that is not Django's."""

    def in_thread_before(self, request: Any) -> bool:
        return not settings.MESSAGE_STORAGE.startswith("django.")

    def in_thread_after(self, request: Any, response: Any) -> bool:
        messages = getattr(request, "_messages", None)
        if messages is None:
            return False
        return self.in_thread_before(request) or messages.used or messages.added_new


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
