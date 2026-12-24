"""The URLconf of the handler tests. ``SEEN`` records what ran, and whether it ran on the event loop."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import io
from typing import Any
from unittest import mock

from asgiref.sync import sync_to_async
from django.contrib import messages
from django.core.cache import caches
from django.core.files.uploadedfile import TemporaryUploadedFile
from django.db.utils import ConnectionHandler
from django.http import FileResponse, HttpResponse, JsonResponse, StreamingHttpResponse
from django.urls import get_urlconf, path
from django.views.decorators.csrf import csrf_exempt

SEEN: list[Any] = []
WAITING: list[asyncio.Event] = []  # the running request: set when the view waits


def where() -> str:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return "thread"
    return "loop"


def seen(name: str, *details: Any) -> None:
    SEEN.append((name, where(), *details))


async def plain(request: Any) -> HttpResponse:
    return HttpResponse(f"{request.method} {get_urlconf()}")


def sync_view(request: Any) -> HttpResponse:
    seen("sync view")
    return HttpResponse("sync")


async def broken(request: Any) -> HttpResponse:
    raise ValueError("broken view")


async def stream(request: Any) -> StreamingHttpResponse:
    async def parts() -> Any:
        yield b"one"
        yield b"two"

    return StreamingHttpResponse(parts())


async def file(request: Any) -> FileResponse:
    class Noted(io.BytesIO):
        def close(self) -> None:
            if not self.closed:
                seen("file closed")
            super().close()

    return FileResponse(Noted(b"content"), filename="a.txt")


class ClosingResponse(HttpResponse):
    def close(self) -> None:
        seen("response.close override")
        super().close()


async def closing_response(request: Any) -> HttpResponse:
    return ClosingResponse("closing")


async def patched_response(request: Any) -> HttpResponse:
    response: Any = HttpResponse("patched")
    close = response.close

    def noted() -> None:
        seen("response.close replaced")
        close()

    response.close = noted
    return response


async def with_closer(request: Any) -> HttpResponse:
    response: Any = HttpResponse("closer")
    response._resource_closers.append(lambda: seen("closer"))
    return response


def _query() -> None:
    """A statement on a connection of Django's."""
    handler = ConnectionHandler(
        {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
    )
    connection: Any = handler["default"]
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    _disconnect(connection)


def _disconnect(connection: Any) -> None:
    connection.connection.close()  # `connection.close()` keeps an in-memory database open


def _connect() -> None:
    """A connection of Django's that runs no statement."""
    handler = ConnectionHandler(
        {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
    )
    connection: Any = handler["default"]
    connection.ensure_connection()
    _disconnect(connection)


def _query_an_open_connection() -> None:
    """A statement on a connection that was opened before the request."""
    handler = ConnectionHandler(
        {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
    )
    connection: Any = handler["default"]
    contextvars.Context().run(connection.ensure_connection)
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    _disconnect(connection)


async def django_query(request: Any) -> HttpResponse:
    await sync_to_async(_query)()
    return HttpResponse("query")


async def django_query_in_a_task(request: Any) -> HttpResponse:
    await asyncio.gather(sync_to_async(_query)())
    return HttpResponse("query")


async def django_connect(request: Any) -> HttpResponse:
    await sync_to_async(_connect)()
    return HttpResponse("connected")


def _failed_connect() -> None:
    """A connection of Django's that is open although `connect()` failed: no signal, no statement."""
    handler = ConnectionHandler(
        {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
    )
    connection: Any = handler["default"]
    failing = mock.patch.object(connection, "init_connection_state", side_effect=RuntimeError)
    with failing, contextlib.suppress(RuntimeError):
        connection.ensure_connection()
    _disconnect(connection)


async def django_failed_connect(request: Any) -> HttpResponse:
    await sync_to_async(_failed_connect)()
    return HttpResponse("failed")


async def django_open_connection(request: Any) -> HttpResponse:
    await sync_to_async(_query_an_open_connection)()
    return HttpResponse("query")


async def cached(request: Any) -> HttpResponse:
    await caches["closing"].aget("key")
    return HttpResponse("cached")


async def open_cache(request: Any) -> HttpResponse:
    """A cache with a client of its own that was used without a thread, as an async client is."""
    return HttpResponse(type(caches["closing"]).__name__)


async def form(request: Any) -> JsonResponse:
    files = {name: value.read().decode() for name, value in request.FILES.items()}
    return JsonResponse({"post": request.POST.dict(), "files": files})


async def upload(request: Any) -> HttpResponse:
    uploaded: TemporaryUploadedFile = request.FILES["file"]
    close: Any = uploaded.close

    def noted() -> None:
        seen("upload closed")
        close()

    uploaded.close = noted
    return HttpResponse(uploaded.read())


async def wait_for_ever(request: Any) -> HttpResponse:
    WAITING[-1].set()
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        seen("cancelled")
        raise
    raise AssertionError("unreachable")


async def session_read(request: Any) -> HttpResponse:
    return HttpResponse(str(request.session.get("key")))


async def session_write(request: Any) -> HttpResponse:
    request.session["key"] = "value"
    return HttpResponse("written")


async def message_add(request: Any) -> HttpResponse:
    messages.info(request, "hello")
    return HttpResponse("added")


async def message_read(request: Any) -> HttpResponse:
    return HttpResponse(str([str(message) for message in messages.get_messages(request)]))


async def csrf_done(request: Any) -> HttpResponse:
    return HttpResponse(str(getattr(request, "csrf_processing_done", None)))


async def broken_request_close(request: Any) -> HttpResponse:
    request._stream = None  # `request.close()` raises, which `response.close()` ignores
    return HttpResponse("closed")


async def user(request: Any) -> HttpResponse:
    """With the authentication middleware: `request.user` is there, and is not loaded."""
    return HttpResponse(str("user" in vars(request)))


def csrf_failure(request: Any, reason: str = "") -> HttpResponse:
    seen("failure view")
    return HttpResponse(reason, status=403)


urlpatterns = [
    path("plain/", plain),
    path("sync/", sync_view),
    path("broken/", broken),
    path("stream/", stream),
    path("file/", file),
    path("closing-response/", closing_response),
    path("patched-response/", patched_response),
    path("with-closer/", with_closer),
    path("django-query/", django_query),
    path("django-query-in-a-task/", django_query_in_a_task),
    path("django-connect/", django_connect),
    path("django-failed-connect/", django_failed_connect),
    path("django-open-connection/", django_open_connection),
    path("cached/", cached),
    path("open-cache/", open_cache),
    path("form/", form),
    path("exempt-form/", csrf_exempt(form)),
    path("upload/", csrf_exempt(upload)),
    path("exempt/", csrf_exempt(plain)),
    path("csrf-done/", csrf_done),
    path("broken-request-close/", broken_request_close),
    path("wait/", wait_for_ever),
    path("session-read/", session_read),
    path("session-write/", session_write),
    path("message-add/", message_add),
    path("message-read/", message_read),
    path("user/", user),
]
