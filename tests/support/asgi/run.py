"""One request through an ASGI handler, called as a server calls it."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass, field
from typing import Any
from unittest import mock

from asgiref.sync import SyncToAsync, ThreadSensitiveContext, async_to_sync
from django.contrib.messages.storage.cookie import CookieStorage
from django.contrib.sessions.backends.signed_cookies import SessionStore as CookieSession
from django.core import signals
from django.core.cache.backends.locmem import LocMemCache
from django.core.handlers import base
from django.core.handlers.asgi import ASGIHandler as DjangoHandler
from django.http import HttpRequest
from django.middleware.clickjacking import XFrameOptionsMiddleware
from django.test import override_settings
from django.urls import get_urlconf
from django.utils.module_loading import import_string

from asyncopation._django.handler import ASGIHandler
from asyncopation._django.release import AFTER_6_1
from tests.support.asgi import site
from tests.support.lifecycle_scripts import _HEAD

MiddlewareMixin: Any = import_string(
    "django.middleware.MiddlewareMixin" if AFTER_6_1 else "django.utils.deprecation.MiddlewareMixin"
)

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
    query: bytes = b""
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
    "django-failed-connect": Request("/django-failed-connect/"),
    "django-open-connection": Request("/django-open-connection/"),
    "cached": Request("/cached/"),
    "open-cache": Request("/open-cache/"),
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
    "bad-query-string": Request("/plain/", query=b"\xff"),
    "large-body": Request("/plain/", "PUT", body=(b"x" * 100,)),
    "exempt-post": Request("/exempt/", "POST"),
    "csrf-done": Request("/csrf-done/"),
    "broken-request-close": Request("/broken-request-close/"),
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
    cookies: list[str] = field(default_factory=list)  # as they were sent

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
        sent = message.get("headers", ())
        answer.cookies += [value.decode() for name, value in sent if name == b"Set-Cookie"]
        answer.messages.append(_without_random_values(message))

    scope = {
        "type": "http",
        "method": request.method,
        "path": request.path,
        "query_string": request.query,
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


async def _twice(app: Any, request: Request) -> Answer:
    await send_to(app, request)
    return await send_to(app, REQUESTS["plain"])


async def _twice_in_one_context(app: Any, request: Request) -> Answer:
    async with ThreadSensitiveContext():
        return await _twice(app, request)


HOSTS: dict[str, Callable[[Any, Request], Awaitable[Answer]]] = {
    "a-context-around-all": _twice_in_one_context,
    "async-to-sync": lambda app, request: asyncio.to_thread(async_to_sync(_twice), app, request),
}


async def second_answers(host: str, name: str) -> tuple[Answer, Answer]:
    """(ours, Django's) to a plain request after the request ``name``, under a host that gives both one
    thread."""
    with override_settings(**SETTINGS, MIDDLEWARE=[]):
        ours = await HOSTS[host](HANDLERS["ours"](), REQUESTS[name])
        django_s = await HOSTS[host](HANDLERS["django"](), REQUESTS[name])
    return ours, django_s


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
def connected(name: str, sender: Any = None) -> Generator[None]:
    signal, receiver = RECEIVERS[name]
    signal.connect(receiver, sender=sender)
    try:
        yield
    finally:
        signal.disconnect(receiver, sender=sender)


def _wrapped(process_view: Any) -> Any:
    def wrapped(*args: Any) -> Any:
        return process_view(*args)

    return wrapped


@contextlib.contextmanager
def traced_middlewares() -> Generator[None]:
    """As a tracing package does it: the `process_view` of every loaded middleware is wrapped in a
    synchronous function."""
    import_string: Any = base.import_string  # ty: ignore[missing-attribute]

    def traced(path: str) -> Any:
        loaded = import_string(path)
        return type(loaded.__name__, (loaded,), {"process_view": _wrapped(loaded.process_view)})

    with mock.patch.object(base, "import_string", traced):
        yield


class ProjectView(MiddlewareMixin):
    """A project's middleware with a synchronous ``process_view``."""

    def process_view(self, request: Any, callback: Any, args: Any, kwargs: Any) -> None:
        site.seen("project process_view")


class SyncOnly:
    """A synchronous middleware: Django runs what is around it in the thread."""

    sync_capable = True
    async_capable = False

    def __init__(self, get_response: Any) -> None:
        self.get_response = get_response

    def __call__(self, request: Any) -> Any:
        site.seen("synchronous middleware")
        return self.get_response(request)


class ProjectMiddleware(XFrameOptionsMiddleware):
    """A project's own subclass of one of Django's middlewares."""

    def process_response(self, request: Any, response: Any) -> Any:
        site.seen("project middleware")
        return super().process_response(request, response)


class BlockingMessages(CookieStorage):
    """A message storage of the project."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        site.seen("own storage")
        super().__init__(*args, **kwargs)

    def update(self, response: Any) -> Any:
        site.seen("own update")
        return super().update(response)


class SessionStore(CookieSession):
    """The session engine ``tests.support.asgi.run``: something of its own when it is created."""

    def __init__(self, session_key: Any = None) -> None:
        site.seen("own session")
        super().__init__(session_key)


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
