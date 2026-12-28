"""What the unit tests of the session engine look at (ADR-0026)."""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import Generator
from typing import Any
from unittest import mock

from django.contrib.sessions.backends.db import SessionStore as DjangoStore
from django.core.handlers import base

from asyncopation.sessions.db import SessionStore as OurStore
from tests.support.asgi import site
from tests.support.asgi.run import SESSIONS, Answer, answer
from tests.support.lifecycle_scripts import _HEAD
from tests.support.sessions.requests import ENGINE, engine
from tests.support.sessions.site import STORES


def coroutines_with_a_thread(store: Any) -> list[str]:
    """The async methods of ``store``, its base classes' included, that name ``sync_to_async``."""
    functions = {
        name: inspect.unwrap(getattr(store, name)) for name in dir(store) if name != "model"
    }
    return [
        name
        for name, function in functions.items()
        if inspect.iscoroutinefunction(function) and "sync_to_async" in function.__code__.co_names
    ]


class InMemory(OurStore):
    """Both halves of the methods that a request with a new session calls."""

    def exists(self, session_key: str) -> bool:
        return False

    async def aexists(self, session_key: str) -> bool:
        return False

    def save(self, must_create: bool = False) -> None:
        self._get_or_create_session_key()
        site.seen("save")

    async def asave(self, must_create: bool = False) -> None:
        await self._aget_or_create_session_key()
        site.seen("asave")


class InheritsBoth(InMemory):
    pass


class SyncBelow(InMemory):
    def save(self, must_create: bool = False) -> None:
        super().save(must_create)


class PrivateSync(OurStore):
    def _get_session_from_db(self) -> Any:
        return super()._get_session_from_db()


class AsyncInFront(InMemory):
    async def asave(self, must_create: bool = False) -> None:
        await super().asave(must_create)


class Unrelated(OurStore):
    def get_session_cookie_age(self) -> int:
        return 60


# (name, whether it is saved on the loop) -> the class
PROJECT_STORES: dict[tuple[str, bool], Any] = {
    ("our store", True): OurStore,
    ("both methods", True): InMemory,
    ("both methods inherited", True): InheritsBoth,
    ("the async method in front", True): AsyncInFront,
    ("a method without a twin", True): Unrelated,
    ("a mixin with both", True): STORES["async override"]["ours"],
    ("the synchronous method in front", False): SyncBelow,
    ("a private synchronous method", False): PrivateSync,
    ("a synchronous mixin", False): STORES["sync override"]["ours"],
    ("a model with a save()", False): STORES["model with a save()"]["ours"],
    ("Django's store", False): DjangoStore,
    ("no session", False): type(None),
}


@contextlib.contextmanager
def _traced() -> Generator[None]:
    """As a tracing package does it: ``process_response`` of every loaded middleware is wrapped."""
    import_string: Any = base.import_string  # ty: ignore[missing-attribute]

    def traced(path: str) -> Any:
        loaded = import_string(path)

        def process_response(self: Any, request: Any, response: Any) -> Any:
            site.seen("traced")
            return loaded.process_response(self, request, response)

        return type(loaded.__name__, (loaded,), {"process_response": process_response})

    with mock.patch.object(base, "import_string", traced):
        yield


async def new_session(*, traced: bool) -> Answer:
    """The answer of our handler to a request that writes into a new session of :class:`InMemory`."""
    with engine(InMemory), _traced() if traced else contextlib.nullcontext():
        return await answer("ours", "session-write", [SESSIONS], SESSION_ENGINE=ENGINE)


ENGINE_WITHOUT_THE_APP = (
    _HEAD
    + """
from django.conf import settings
settings.configure(INSTALLED_APPS=[], SECRET_KEY="x")
import django
django.setup()
from asyncopation.sessions.db import SessionStore
print(SessionStore.__name__, SessionStore.__qualname__, "django.contrib.sessions.models" in sys.modules)
"""
)
