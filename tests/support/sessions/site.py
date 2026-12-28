"""Views and stores for requests with a session (ADR-0026 Decision 7), served by both handlers."""

from __future__ import annotations

import contextlib
from typing import Any

from django.contrib import messages
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.db import SessionStore as DjangoStore
from django.contrib.sessions.backends.signed_cookies import SessionStore as CookieStore
from django.contrib.sessions.models import Session
from django.db.models import Model
from django.http import HttpResponse
from django.middleware.csrf import get_token
from django.urls import path

from asyncopation import async_atomic
from asyncopation.sessions.db import SessionStore as OurStore


async def nothing(request: Any) -> HttpResponse:
    return HttpResponse("nothing")


async def read(request: Any) -> HttpResponse:
    return HttpResponse(str(await request.session.aget("k")))


async def write(request: Any) -> HttpResponse:
    await request.session.aset("k", "written")
    return HttpResponse("written")


async def mark(request: Any) -> HttpResponse:
    """Modified, but never loaded."""
    request.session.modified = True
    return HttpResponse("marked")


async def write_and_fail(request: Any) -> HttpResponse:
    await request.session.aset("k", "not saved")
    return HttpResponse("failed", status=503)


async def expire_with_browser(request: Any) -> HttpResponse:
    await request.session.aset_expiry(0)
    return HttpResponse("until the browser closes")


async def expire_soon(request: Any) -> HttpResponse:
    await request.session.aset_expiry(300)
    return HttpResponse("300 seconds")


async def new_key(request: Any) -> HttpResponse:
    before = request.session.session_key
    await request.session.acycle_key()
    return HttpResponse(str(before != request.session.session_key))


async def flush(request: Any) -> HttpResponse:
    await request.session.aflush()
    return HttpResponse("flushed")


async def log_out_elsewhere(request: Any) -> HttpResponse:
    """The row is deleted by another request while this one runs."""
    await request.session.aset("k", "too late")
    other = type(request.session)(request.session.session_key)
    await other.adelete()
    return HttpResponse("never sent")


async def another_store(request: Any) -> HttpResponse:
    """A project may put a session of its own on the request."""
    request.session = CookieStore()
    request.session["k"] = "in the cookie"
    return HttpResponse("replaced")


def write_in_a_thread(request: Any) -> HttpResponse:
    request.session["k"] = "written by a synchronous view"
    return HttpResponse("written")


async def add_message(request: Any) -> HttpResponse:
    messages.info(request, "saved")
    return HttpResponse("added")


async def csrf_token(request: Any) -> HttpResponse:
    get_token(request)
    return HttpResponse("a token")


class Undone(Exception):
    pass


async def roll_back(request: Any) -> HttpResponse:
    """A block that gave the session a new row is rolled back: its key names a row that does not exist."""
    with contextlib.suppress(Undone):
        async with async_atomic():
            await request.session.acycle_key()
            raise Undone
    return HttpResponse("never sent")


async def roll_back_and_flush(request: Any) -> HttpResponse:
    await roll_back(request)
    await request.session.aflush()
    return HttpResponse("logged out")


urlpatterns = [
    path(f"{view.__name__}/", view)
    for view in (
        nothing, read, write, mark, write_and_fail, expire_with_browser, expire_soon, new_key, flush,
        log_out_elsewhere, another_store, roll_back, roll_back_and_flush,
        write_in_a_thread, add_message, csrf_token,
    )
]  # fmt: skip


# -- stores of a project -----------------------------------------------------------------------------
class SyncOverride:
    """Of a class of the project that knows only Django's synchronous store."""

    def create_model_instance(self, data: Any) -> Any:
        return super().create_model_instance({**data, "by": "sync"})  # ty: ignore[missing-attribute]


class AsyncOverride(SyncOverride):
    async def acreate_model_instance(self, data: Any) -> Any:
        return await super().acreate_model_instance({**data, "by": "async"})  # ty: ignore[missing-attribute]


class OwnSave(Session):
    """The session table with a ``save()`` of the project."""

    class Meta:
        proxy = True
        app_label = "sessions"

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.session_data = DjangoStore().encode({"by": "the model"})
        super().save(*args, **kwargs)


class ExistingStore(SyncOverride, DjangoStore):
    """The store of a project, before ours was put in front of it."""


class OwnModel:
    @classmethod
    def get_model_class(cls) -> type[Model]:
        return OwnSave


# `SESSION_ENGINE` names a module, so each of these is the `SessionStore` of one: see `engine()` in `requests.py`.
def _named(*bases: Any) -> type[SessionBase]:
    return type("SessionStore", bases, {})


STORES: dict[str, dict[str, type[SessionBase]]] = {
    "plain": {"ours": OurStore, "django": DjangoStore},
    "sync override": {
        "ours": _named(SyncOverride, OurStore),
        "django": _named(SyncOverride, DjangoStore),
    },
    "async override": {
        "ours": _named(AsyncOverride, OurStore),
        "django": _named(AsyncOverride, DjangoStore),
    },
    "in front of an existing store": {
        "ours": _named(OurStore, ExistingStore),
        "django": ExistingStore,
    },
    "model as an attribute": {
        "ours": type("SessionStore", (OurStore,), {"model": OwnSave}),
        "django": type("SessionStore", (DjangoStore,), {"model": OwnSave}),
    },
    "model with a save()": {
        "ours": _named(OwnModel, OurStore),
        "django": _named(OwnModel, DjangoStore),
    },
}
