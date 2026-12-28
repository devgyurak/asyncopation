"""What the unit tests of the session engine look at (ADR-0026)."""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import Generator
from typing import Any
from unittest import mock

from django.contrib.sessions.backends.db import SessionStore as DjangoStore
from django.core.handlers import base

from asyncopation._django.sessions import DjangoSessionStore, saves_on_the_loop
from asyncopation.sessions.db import SessionStore as OurStore
from tests.support.asgi import site
from tests.support.asgi.run import SESSIONS, Answer, answer
from tests.support.lifecycle_scripts import _HEAD, run_isolated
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


@saves_on_the_loop
class InMemory(OurStore):
    """In the place of our store: both halves of the methods that a request with a new session calls."""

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


class ModifiedIsAProperty(OurStore):
    """What Django's store has as an attribute of the instance, the project computes."""

    @property
    def modified(self) -> bool:
        return True

    @modified.setter
    def modified(self, value: bool) -> None:
        pass


class PrivateSync(OurStore):
    def _get_session_from_db(self) -> Any:
        return super()._get_session_from_db()


class AsyncInFront(InMemory):
    async def asave(self, must_create: bool = False) -> None:
        await super().asave(must_create)


class Unrelated(OurStore):
    def get_session_cookie_age(self) -> int:
        return 60


class Constant(OurStore):
    TEST_COOKIE_NAME = "mine"


class Existing(DjangoSessionStore):
    def save(self, must_create: bool = False) -> None:
        super().save(must_create)

    async def asave(self, must_create: bool = False) -> None:
        await super().asave(must_create)


class InFrontOfBoth(OurStore, Existing):
    """Our ``asave()`` hides the one of the project."""


class ExistingModel(DjangoSessionStore):
    def create_model_instance(self, data: Any) -> Any:
        return super().create_model_instance(data)

    async def acreate_model_instance(self, data: Any) -> Any:
        return await super().acreate_model_instance(data)


class ExistingCreate(DjangoSessionStore):
    def create(self) -> None:
        super().create()

    async def acreate(self) -> None:
        await super().acreate()


class InFrontOfCreate(OurStore, ExistingCreate):
    """Our ``acreate()`` calls the one of the project."""


class InFrontOfAModel(OurStore, ExistingModel):
    """Our class does not define ``acreate_model_instance()``, so the one of the project runs."""


# (name, whether a test that rolls back saves it with its async methods) -> the class
PROJECT_STORES: dict[tuple[str, bool], Any] = {
    ("our store", True): OurStore,
    ("both methods", True): InMemory,
    ("both methods inherited", True): InheritsBoth,
    ("the async method in front", True): AsyncInFront,
    ("a method without a twin", False): Unrelated,
    ("a constant", True): Constant,
    ("two layers, one without a twin", False): STORES["expiry in two classes"]["ours"],
    ("a model with a save_base()", True): STORES["model with a save_base()"]["ours"],
    ("both behind ours", True): InFrontOfAModel,
    ("create() behind ours", True): InFrontOfCreate,
    ("both behind ours, hidden", False): InFrontOfBoth,
    ("a synchronous method behind ours", False): STORES["in front of an existing store"]["ours"],
    ("a model as an attribute", True): STORES["model as an attribute"]["ours"],
    ("a model of the class", True): STORES["model of the class"]["ours"],
    ("a model with a manager", True): STORES["model with a manager"]["ours"],
    ("a mixin with both", True): STORES["async override"]["ours"],
    ("the synchronous method in front", False): SyncBelow,
    ("a private synchronous method", False): PrivateSync,
    ("a synchronous mixin", False): STORES["sync override"]["ours"],
    ("a model with a save()", True): STORES["model with a save()"]["ours"],
    ("an attribute as a property", False): ModifiedIsAProperty,
    ("Django's store", False): DjangoStore,
    ("no session", False): type(None),
}


def in_use(store: Any) -> Any:
    """A session with a key, so that it is not empty."""
    return store() if store is type(None) else store("k" * 32)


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


PATCHED = (
    _HEAD
    + """
import asyncio, functools, types
from django.conf import settings
settings.configure(
    SECRET_KEY="x" * 50, ALLOWED_HOSTS=["*"], ROOT_URLCONF="tests.support.asgi.site",
    INSTALLED_APPS=["django.contrib.contenttypes", "django.contrib.sessions", "asyncopation", "harness.catalog"],
    MIDDLEWARE=["django.contrib.sessions.middleware.SessionMiddleware"], SESSION_ENGINE="patched_engine",
    DATABASES={"default": {"ENGINE": "django.db.backends.postgresql", "NAME": "x"}},
)
import django
django.setup()
from django.contrib.sessions.middleware import SessionMiddleware

original = SessionMiddleware.process_response

@functools.wraps(original)
def traced(self, request, response):
    print("traced", end=" ")
    return original(self, request, response)

class Proxy:
    # As those of `wrapt`: every attribute, the type too, is the one of what it wraps.
    def __init__(self, wrapped, called):
        self.wrapped, self.called = wrapped, called
    @property
    def __class__(self):
        return type(self.wrapped)
    def __getattr__(self, name):
        return getattr(self.wrapped, name)
    def __get__(self, instance, owner=None):
        return Proxy(self.wrapped.__get__(instance, owner), self.called)
    def __call__(self, *args):
        print(self.called, end=" ")
        return self.wrapped(*args)

class Replaced(SessionMiddleware):
    def process_response(self, request, response):
        print("traced", end=" ")
        return super().process_response(request, response)

class Unrelated(SessionMiddleware):
    def process_request(self, request):
        return super().process_request(request)

def patch():
    if isinstance(WITH, type):
        django.contrib.sessions.middleware.SessionMiddleware = WITH
    else:
        SessionMiddleware.process_response = WITH

WITH = {"function": traced, "proxy": Proxy(original, "traced"), "nothing": original, "class": Replaced, "unrelated class": Unrelated}[HOW]
if WHEN == "before":
    patch()
from tests.support.sessions.engine import InMemory
sys.modules["patched_engine"] = types.ModuleType("patched_engine")
sys.modules["patched_engine"].SessionStore = InMemory
from asyncopation.asgi import get_asgi_application
application = get_asgi_application()
if WHEN == "after":
    patch()
from tests.support.asgi.run import REQUESTS, send_to
answer = asyncio.run(send_to(application, REQUESTS["session-write"]))
print(answer.messages[0]["status"], *answer.seen[-1])
"""
)


def patched(how: str, when: str) -> str:
    """What a request in a new interpreter prints, where a package patched Django's middleware ``before`` or ``after``
    our handler was imported."""
    ran = run_isolated(PATCHED.replace("[HOW]", f"[{how!r}]").replace("WHEN", repr(when)))
    return ran.stdout or ran.stderr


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
