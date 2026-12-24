"""One request through an ASGI handler, called as a server calls it."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Generator
from dataclasses import dataclass, field
from typing import Any
from unittest import mock

from asgiref.sync import SyncToAsync
from django.contrib.messages.storage.cookie import CookieStorage
from django.core import signals
from django.core.cache.backends.locmem import LocMemCache
from django.core.handlers.asgi import ASGIHandler as DjangoHandler
from django.db.backends.signals import connection_created
from django.http import HttpRequest
from django.middleware.clickjacking import XFrameOptionsMiddleware
from django.test import override_settings
from django.urls import get_urlconf

from asyncopation._django import handler
from asyncopation._django.handler import ASGIHandler
from tests.support.asgi import site
from tests.support.lifecycle_scripts import _HEAD

HANDLERS: dict[str, Any] = {"django": DjangoHandler, "ours": ASGIHandler}

SESSIONS = "django.contrib.sessions.middleware.SessionMiddleware"
MIDDLEWARES = [
    "django.middleware.security.SecurityMiddleware",
    SESSIONS,
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
]


def forget_the_handler() -> None:
    signal: Any = connection_created
    signal.disconnect(dispatch_uid=handler._connected)
    signal.disconnect(dispatch_uid=handler._statement)


class ClosingCache(LocMemCache):
    def close(self, **kwargs: Any) -> None:
        site.seen("cache closed")


SETTINGS: dict[str, Any] = {
    "ROOT_URLCONF": "tests.support.asgi.site",
    "SECRET_KEY": "x" * 50,
    "SESSION_ENGINE": "django.contrib.sessions.backends.signed_cookies",
    "MESSAGE_STORAGE": "django.contrib.messages.storage.cookie.CookieStorage",
    "SECURE_CSP": {"default-src": ["'self'"]},
    "CSRF_FAILURE_VIEW": "tests.support.asgi.site.csrf_failure",
    "CACHES": {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
        "closing": {"BACKEND": "tests.support.asgi.run.ClosingCache", "LOCATION": "closing"},
    },
}

FORM = b"application/x-www-form-urlencoded"
SECRET = "a" * 32
COOKIE = (b"cookie", f"csrftoken={SECRET}".encode())
MULTIPART = (
    b"--b\r\n"
    b'Content-Disposition: form-data; name="file"; filename="a.txt"\r\n'
    b"Content-Type: text/plain\r\n\r\nuploaded\r\n--b--\r\n"
)


@dataclass(frozen=True)
class Request:
    path: str
    method: str = "GET"
    headers: tuple[tuple[bytes, bytes], ...] = ()
    body: tuple[bytes, ...] = (b"",)
    disconnect: str = ""  # "early": before the body; "later": while the view runs


REQUESTS: dict[str, Request] = {
    "plain": Request("/plain/"),
    "head": Request("/plain/", "HEAD"),
    "options": Request("/plain/", "OPTIONS"),
    "sync-view": Request("/sync/"),
    "missing": Request("/missing/"),
    "append-slash": Request("/plain"),
    "broken": Request("/broken/"),
    "stream": Request("/stream/"),
    "file": Request("/file/"),
    "closing-response": Request("/closing-response/"),
    "patched-response": Request("/patched-response/"),
    "with-closer": Request("/with-closer/"),
    "django-query": Request("/django-query/"),
    "django-query-in-a-task": Request("/django-query-in-a-task/"),
    "django-connect": Request("/django-connect/"),
    "django-open-connection": Request("/django-open-connection/"),
    "cached": Request("/cached/"),
    "form": Request("/exempt-form/", "POST", ((b"content-type", FORM),), (b"a=1&", b"b=2")),
    "form-without-token": Request("/form/", "POST", ((b"content-type", FORM),), (b"a=1",)),
    "form-with-token": Request(
        "/form/",
        "POST",
        ((b"content-type", FORM), COOKIE),
        (f"a=1&csrfmiddlewaretoken={SECRET}".encode(),),
    ),
    "json-with-token": Request(
        "/form/",
        "POST",
        ((b"content-type", b"application/json"), COOKIE, (b"x-csrftoken", SECRET.encode())),
        (b"{}",),
    ),
    "csrf-cookie": Request("/plain/", headers=(COOKIE,)),
    "bad-csrf-cookie": Request("/plain/", headers=((b"cookie", b"csrftoken=short"),)),
    "upload": Request(
        "/upload/",
        "POST",
        (
            (b"content-type", b"multipart/form-data; boundary=b"),
            (b"content-length", str(len(MULTIPART)).encode()),
        ),
        (MULTIPART,),
    ),
    "bad-query-string": Request("/plain/", headers=((b"cookie", b"\xff"),)),
    "disconnect-early": Request("/plain/", disconnect="early"),
    "disconnect-later": Request("/wait/", disconnect="later"),
    "session-read": Request("/session-read/"),
    "session-write": Request("/session-write/"),
    "unknown-session": Request("/session-read/", headers=((b"cookie", b"sessionid=unknown"),)),
    "message-add": Request("/message-add/"),
    "message-read": Request("/message-read/"),
    "user": Request("/user/"),
}


@dataclass
class Answer:
    messages: list[Any] = field(default_factory=list)
    error: str = ""
    seen: list[Any] = field(default_factory=list)
    urlconf: Any = "not read"
    closed: list[Any] = field(default_factory=list)
    hops: int = 0

    @property
    def visible(self) -> tuple[Any, ...]:
        """What the client and the project can see: the messages, the error, what ran where, the
        URLconf after the request, and the state of the closed response."""
        return self.messages, self.error, self.seen, self.urlconf, self.closed


@contextlib.contextmanager
def _counting_hops(answer: Answer) -> Generator[None]:
    call = SyncToAsync.__call__

    async def counted(self: Any, *args: Any, **kwargs: Any) -> Any:
        answer.hops += 1
        return await call(self, *args, **kwargs)

    with mock.patch.object(SyncToAsync, "__call__", counted):
        yield


def _without_random_values(message: dict[str, Any]) -> dict[str, Any]:
    """The values of cookies hold a time and a signature: keep the names and the attributes."""
    if "headers" not in message:
        return message
    headers = [
        (name, re.sub(rb"(^[^=]+=)[^;]*|(expires=)[^;]*", rb"\1\2", value))
        if name == b"Set-Cookie"
        else (name, value)
        for name, value in message["headers"]
    ]
    return {**message, "headers": headers}


async def _serve(app: Any, scope: Any, receive: Any, send: Any, answer: Answer) -> None:
    get_response = app.run_get_response
    close = HttpRequest.close

    async def kept(request: Any) -> Any:
        response = await get_response(request)
        responses.append(response)
        return response

    def noted(self: Any) -> None:
        answer.closed.append("request")
        close(self)

    responses: list[Any] = []
    with (
        mock.patch.object(app, "run_get_response", kept),
        mock.patch.object(HttpRequest, "close", noted),
    ):
        await app(scope, receive, send)
    answer.urlconf = get_urlconf()
    answer.closed += [(response.closed, response._resource_closers) for response in responses]


async def send_to(app: Any, request: Request) -> Answer:
    answer = Answer()
    site.SEEN.clear()
    site.WAITING[:] = [asyncio.Event()]
    parts = list(request.body)

    async def receive() -> dict[str, Any]:
        if request.disconnect == "early":
            return {"type": "http.disconnect"}
        if parts:
            return {"type": "http.request", "body": parts.pop(0), "more_body": bool(parts)}
        if request.disconnect == "later":
            await site.WAITING[-1].wait()
            return {"type": "http.disconnect"}
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def send(message: dict[str, Any]) -> None:
        answer.messages.append(_without_random_values(message))

    scope = {
        "type": "http",
        "method": request.method,
        "path": request.path,
        "query_string": b"",
        "headers": [(b"host", b"localhost"), *request.headers],
        "server": ("localhost", 80),
    }
    with _counting_hops(answer):
        try:
            # A server runs each request in a task of its own.
            await asyncio.create_task(_serve(app, scope, receive, send, answer))
        except Exception as exc:
            answer.error = repr(exc)
    answer.seen = list(site.SEEN)
    return answer


async def answer(
    whose: str, name: str, middleware: list[str] | None = None, **settings: Any
) -> Answer:
    """The answer of a new ``"django"`` or ``"ours"`` handler to a request of ``REQUESTS``."""
    with override_settings(**{**SETTINGS, "MIDDLEWARE": middleware or [], **settings}):
        return await send_to(HANDLERS[whose](), REQUESTS[name])


async def answers(
    name: str, middleware: list[str] | None = None, **settings: Any
) -> tuple[Answer, Answer]:
    """(ours, Django's)."""
    return (
        await answer("ours", name, middleware, **settings),
        await answer("django", name, middleware, **settings),
    )


def _sync_receiver(**kwargs: Any) -> None:
    site.seen("sync receiver", sorted(kwargs))


async def _async_receiver(**kwargs: Any) -> None:
    site.seen("async receiver", sorted(kwargs))


RECEIVERS: dict[str, tuple[Any, Any]] = {
    "started-sync": (signals.request_started, _sync_receiver),
    "started-async": (signals.request_started, _async_receiver),
    "finished-sync": (signals.request_finished, _sync_receiver),
}


@contextlib.contextmanager
def connected(name: str) -> Generator[None]:
    signal, receiver = RECEIVERS[name]
    signal.connect(receiver)
    try:
        yield
    finally:
        signal.disconnect(receiver)


class ProjectMiddleware(XFrameOptionsMiddleware):
    """A project's own subclass of one of Django's middlewares."""

    def process_response(self, request: Any, response: Any) -> Any:
        site.seen("project middleware")
        return super().process_response(request, response)


class BlockingMessages(CookieStorage):
    """A message storage whose ``update`` does something of its own."""

    def update(self, response: Any) -> Any:
        site.seen("own update")
        return super().update(response)


# `django.contrib.auth` cannot be imported in the test process, whose settings do not install it.
DEFAULT_PROJECT = (
    _HEAD
    + """
import asyncio
from django.conf import settings
settings.configure(
    ALLOWED_HOSTS=["*"], SECRET_KEY="x" * 50, ROOT_URLCONF="tests.support.asgi.site",
    SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies", LOGGING_CONFIG=None,
    DATABASES={"default": {"ENGINE": "django.db.backends.postgresql", "NAME": "x"}},
    INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes",
                    "django.contrib.sessions", "django.contrib.messages", "asyncopation"],
    MIDDLEWARE=[
        "django.middleware.security.SecurityMiddleware",
        "django.contrib.sessions.middleware.SessionMiddleware",
        "django.middleware.common.CommonMiddleware",
        "django.middleware.csrf.CsrfViewMiddleware",
        "django.contrib.auth.middleware.AuthenticationMiddleware",
        "django.contrib.messages.middleware.MessageMiddleware",
        "django.middleware.clickjacking.XFrameOptionsMiddleware",
    ],
)
from asyncopation.asgi import get_asgi_application
from django.core.asgi import get_asgi_application as django_s
from django.core.checks import run_checks
applications = [get_asgi_application(), django_s()]
from tests.support.asgi.run import REQUESTS, send_to
ours, theirs = [asyncio.run(send_to(app, REQUESTS["user"])) for app in applications]
print(ours.messages[0]["status"], ours.visible == theirs.visible, ours.hops, theirs.hops > 0)
print(sorted(message.id for message in run_checks(include_deployment_checks=True)))
"""
)
