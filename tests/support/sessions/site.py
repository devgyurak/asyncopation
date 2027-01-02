"""Views and stores for requests with a session (ADR-0026 Decision 7), served by both handlers."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from asgiref.sync import sync_to_async
from django.contrib import messages
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.db import SessionStore as DjangoStore
from django.contrib.sessions.backends.signed_cookies import SessionStore as CookieStore
from django.contrib.sessions.models import Session
from django.core.signing import JSONSerializer
from django.db.models import Manager, Model
from django.http import HttpResponse
from django.middleware.csrf import get_token
from django.urls import path

from asyncopation import async_atomic, async_override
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


async def read_and_add_message(request: Any) -> HttpResponse:
    """The storage of the messages finds the session loaded."""
    await request.session.aget("k")
    messages.info(request, "saved")
    return HttpResponse("added")


def flush_in_a_thread(request: Any) -> HttpResponse:
    request.session.flush()
    return HttpResponse("flushed")


async def read_and_flush_in_a_thread(request: Any) -> HttpResponse:
    """As a synchronous logout after async code."""
    await request.session.aget("k")
    return await sync_to_async(flush_in_a_thread)(request)


def read_in_a_thread(request: Any) -> HttpResponse:
    return HttpResponse(str(request.session.get("k")))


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


async def roll_back_and_reopen(request: Any) -> HttpResponse:
    """The remedy of the guide."""
    key = request.session.session_key
    await roll_back(request)
    request.session = type(request.session)(key)
    request.session.accessed = True
    return HttpResponse("rolled back")


async def roll_back_a_change(request: Any) -> HttpResponse:
    """The row and its key stay, and so does the change in ``request.session``."""
    with contextlib.suppress(Undone):
        async with async_atomic():
            await request.session.aset("k", "changed")
            await request.session.asave()
            raise Undone
    return HttpResponse("rolled back")


urlpatterns = [
    path(f"{view.__name__}/", view)
    for view in (
        nothing, read, write, mark, write_and_fail, expire_with_browser, expire_soon, new_key, flush,
        log_out_elsewhere, another_store, roll_back, roll_back_and_reopen, roll_back_a_change,
        write_in_a_thread, read_in_a_thread, flush_in_a_thread, read_and_flush_in_a_thread, add_message, read_and_add_message, csrf_token,
    )
]  # fmt: skip


# -- stores of a project -----------------------------------------------------------------------------
class SyncOverride:
    """Of a class of the project that knows only Django's synchronous store."""

    def create_model_instance(self, data: Any) -> Any:
        return super().create_model_instance({**data, "by": "sync"})  # ty: ignore[missing-attribute]


class BothOverrides:
    def create_model_instance(self, data: Any) -> Any:
        return super().create_model_instance({**data, "by": "sync"})  # ty: ignore[missing-attribute]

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


class ExpiresInAMinute:
    def get_expiry_age(self, **kwargs: Any) -> int:
        return 60


class ExpiresLater(ExpiresInAMinute):
    """Both methods, but the async one does not reach the synchronous one of the parent."""

    def get_expiry_age(self, **kwargs: Any) -> int:
        return super().get_expiry_age(**kwargs) + 10

    async def aget_expiry_age(self, **kwargs: Any) -> int:
        return await super().aget_expiry_age(**kwargs) + 10  # ty: ignore[missing-attribute]


class AgeFromTheDatabase:
    def get_session_cookie_age(self) -> int:
        return 3600 + 100 * Session.objects.filter(session_key="no such key").count()


class OwnStep(Session):
    class Meta:
        proxy = True
        app_label = "sessions"

    def save_base(self, *args: Any, **kwargs: Any) -> None:
        self.session_data = DjangoStore().encode({"by": "save_base"})
        super().save_base(*args, **kwargs)


class OwnAsave(OwnStep):
    """Its ``asave()`` stands for all that the model overrides."""

    class Meta:
        proxy = True
        app_label = "sessions"

    @async_override
    async def asave(self, *args: Any, **kwargs: Any) -> None:
        pass


class ModelFromTheDatabase:
    @classmethod
    def get_model_class(cls) -> type[Model]:
        Session.objects.filter(session_key="no such key").count()
        return Session


class ModelNotOnTheLoop:
    """Its ``get_model_class()`` may do what must not run on the event loop."""

    @classmethod
    def get_model_class(cls) -> type[Model]:
        if asyncio._get_running_loop() is not None:
            raise RuntimeError("on the event loop")
        return Session


class ShortManager(Manager[Session]):
    """The rows it gives expire in a minute."""

    def get(self, *args: Any, **kwargs: Any) -> Any:
        row = super().get(*args, **kwargs)
        row.session_data = DjangoStore().encode({"_session_expiry": 60})
        return row


class ShortLived(Session):
    objects = ShortManager()  # ty: ignore[invalid-assignment] - the test's simpler manager

    class Meta:
        proxy = True
        app_label = "sessions"


class ModelOnTheInstance:
    """``model`` is a cached property of Django's store, so that it can be set."""

    def __init__(self, session_key: str | None = None) -> None:
        super().__init__(session_key)  # ty: ignore[too-many-positional-arguments]
        self.model = ShortLived


class NotOnTheLoop(JSONSerializer):
    """A serializer of the project that needs a thread. Django reads a session whose ``loads()`` fails as empty."""

    def loads(self, data: bytes) -> Any:
        if asyncio._get_running_loop() is not None:
            raise RuntimeError("on the event loop")
        return super().loads(data)


class AskedInTheThread(CookieStore):
    """An engine of the project that needs a thread also for a session that did not change."""

    def is_empty(self) -> bool:
        if asyncio._get_running_loop() is not None:
            raise RuntimeError("on the event loop")
        return super().is_empty()


class WithoutDjangosInit(SessionBase):
    """Django answers without a session cookie when a session has no ``modified``."""

    def __init__(self, session_key: str | None = None) -> None:
        self._session_key = session_key


class ModelOfAFunction:
    @staticmethod
    def get_model_class() -> type[Model]:
        return Session


class ModelOfTheInstance:
    def get_model_class(self) -> type[Model]:
        return Session


class ModelOfTheClass:
    """As in the guide."""

    @classmethod
    def get_model_class(cls) -> type[Model]:
        return Session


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
        "ours": _named(BothOverrides, OurStore),
        "django": _named(BothOverrides, DjangoStore),
    },
    "in front of an existing store": {
        "ours": _named(OurStore, ExistingStore),
        "django": ExistingStore,
    },
    "model as an attribute": {
        "ours": type("SessionStore", (OurStore,), {"model": OwnSave}),
        "django": type("SessionStore", (DjangoStore,), {"model": OwnSave}),
    },
    "expiry in two classes": {
        "ours": _named(ExpiresLater, OurStore),
        "django": _named(ExpiresLater, DjangoStore),
    },
    "age from the database": {
        "ours": _named(AgeFromTheDatabase, OurStore),
        "django": _named(AgeFromTheDatabase, DjangoStore),
    },
    "model with a save_base()": {
        "ours": type("SessionStore", (OurStore,), {"model": OwnStep}),
        "django": type("SessionStore", (DjangoStore,), {"model": OwnStep}),
    },
    "model not on the loop": {
        "ours": _named(ModelNotOnTheLoop, OurStore),
        "django": _named(ModelNotOnTheLoop, DjangoStore),
    },
    "model with a manager": {
        "ours": type("SessionStore", (OurStore,), {"model": ShortLived}),
        "django": type("SessionStore", (DjangoStore,), {"model": ShortLived}),
    },
    "model on the instance": {
        "ours": _named(ModelOnTheInstance, OurStore),
        "django": _named(ModelOnTheInstance, DjangoStore),
    },
    "without django's init": {
        "ours": type("SessionStore", (WithoutDjangosInit,), {}),
        "django": type("SessionStore", (WithoutDjangosInit,), {}),
    },
    "asked in the thread": {
        "ours": type("SessionStore", (AskedInTheThread,), {}),
        "django": type("SessionStore", (AskedInTheThread,), {}),
    },
    "model of a function": {
        "ours": _named(ModelOfAFunction, OurStore),
        "django": _named(ModelOfAFunction, DjangoStore),
    },
    "model of the instance": {
        "ours": _named(ModelOfTheInstance, OurStore),
        "django": _named(ModelOfTheInstance, DjangoStore),
    },
    "model of the class": {
        "ours": _named(ModelOfTheClass, OurStore),
        "django": _named(ModelOfTheClass, DjangoStore),
    },
    "model from the database": {
        "ours": _named(ModelFromTheDatabase, OurStore),
        "django": _named(ModelFromTheDatabase, DjangoStore),
    },
    "model with a save()": {
        "ours": _named(OwnModel, OurStore),
        "django": _named(OwnModel, DjangoStore),
    },
}
