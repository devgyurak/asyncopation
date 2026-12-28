"""Which classes a handler loads for ``MIDDLEWARE``, and what everybody else reads there meanwhile (ADR-0018)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar
from unittest import mock

from django.conf import settings
from django.core.handlers import base
from django.core.handlers.asgi import ASGIHandler as DjangoASGIHandler
from django.test import override_settings

from asyncopation._django.handler import OurMiddlewares
from asyncopation._django.middleware import NATIVE
from tests.support.asgi.run import HANDLERS, MIDDLEWARES

FACTORY = f"{__name__}.factory"


@dataclass
class Loading:
    written: Any
    inside: str
    by: dict[str, list[str]] = field(default_factory=dict)
    inner: list[str] = field(default_factory=list)
    setting_meanwhile: Any = None
    setting_afterwards: Any = None

    @property
    def expected(self) -> list[str]:
        return [NATIVE.get(path, path) for path in reversed(self.written)]

    @property
    def expected_inner(self) -> list[str]:
        inner = {"nothing": [], "django": MIDDLEWARES[::-1], "ours": self.expected}[self.inside]
        return [path for path in inner if path != FACTORY]


_running: list[Loading] = []


def factory(get_response: Callable[..., Any]) -> Callable[..., Any]:
    """A middleware of the project that makes a handler of its own, once."""
    loading = _running[-1]
    if loading.setting_meanwhile is None:
        loading.setting_meanwhile = settings.MIDDLEWARE
        if loading.inside != "nothing":
            HANDLERS[loading.inside]()
    return get_response


class Reads(HANDLERS["ours"]):
    """A handler of the project that logs the setting while it loads."""

    read: ClassVar[list[str]] = []

    def load_middleware(self, is_async: bool = False) -> None:
        type(self).read = list(reversed(settings.MIDDLEWARE))
        super().load_middleware(is_async)
        type(self).read += reversed(settings.MIDDLEWARE)


OTHERS = ["django.middleware.common.CommonMiddleware"]


class SetsTheSetting:
    """A handler of the project that makes a setting of its own whenever it loads."""

    def load_middleware(self, is_async: bool = False) -> None:
        loads.append(self)
        settings.MIDDLEWARE = list(OTHERS)
        super().load_middleware(is_async)  # ty: ignore[missing-attribute]


class BehindOurs(OurMiddlewares, SetsTheSetting, DjangoASGIHandler):
    pass


loads: list[Any] = []


def set_by_the_project() -> tuple[int, Any]:
    """How often a handler loads whose project makes another setting each time, and the setting afterwards."""
    loads.clear()
    with override_settings(MIDDLEWARE=MIDDLEWARES):
        BehindOurs()
        return len(loads), settings.MIDDLEWARE


made: list[str] = []


def counted(get_response: Callable[..., Any]) -> Callable[..., Any]:
    """A middleware that must be made once for each handler."""
    made.append("once")
    return get_response


WITH_COUNTED = [*MIDDLEWARES, f"{__name__}.counted"]


def put_back_meanwhile(times: int) -> tuple[list[str], int, Any]:
    """Another handler puts the setting back before Django reads it for ours: what ours loaded in the end, how often it
    started, and the setting afterwards."""
    made.clear()
    original: Any = base.BaseHandler.load_middleware
    calls: list[Any] = []
    paths: list[str] = []
    import_string: Any = base.import_string  # ty: ignore[missing-attribute]

    def noted(path: str) -> Any:
        paths.append(path)
        return import_string(path)

    def disturbed(self: Any, is_async: bool = False) -> None:
        paths.clear()
        calls.append(self)
        if len(calls) <= times:
            settings.MIDDLEWARE = WITH_COUNTED
        original(self, is_async)

    with (
        mock.patch.object(base, "import_string", noted),
        mock.patch.object(base.BaseHandler, "load_middleware", disturbed),
        override_settings(MIDDLEWARE=WITH_COUNTED),
    ):
        HANDLERS["ours"]()
        return paths, len(calls), settings.MIDDLEWARE


def read_before(whose: str) -> tuple[list[str], list[str]]:
    """A package wraps ``load_middleware`` of every handler, and reads the setting or makes a handler of Django before it
    calls the original: what it read, and what our handler loaded then."""
    original: Any = base.BaseHandler.load_middleware
    import_string: Any = base.import_string  # ty: ignore[missing-attribute]
    paths: list[str] = []
    read: list[str] = []

    def noted(path: str) -> Any:
        paths.append(path)
        return import_string(path)

    def wrapped(self: Any, is_async: bool = False) -> None:
        if isinstance(self, HANDLERS["ours"]):
            if whose == "the package":
                read.extend(reversed(settings.MIDDLEWARE))
            else:
                HANDLERS["django"]()
                read.extend(paths)
                paths.clear()
        original(self, is_async)

    with (
        mock.patch.object(base, "import_string", noted),
        mock.patch.object(base.BaseHandler, "load_middleware", wrapped),
        override_settings(MIDDLEWARE=MIDDLEWARES),
    ):
        HANDLERS["ours"]()
    return read, paths


def loaded_with(inside: str, kind: Callable[[list[str]], Any]) -> Loading:
    """Our handler loads the middlewares. The last one, which is the first that is made, makes a handler ``inside``."""
    loading = Loading(kind([*MIDDLEWARES, FACTORY]), inside)
    import_string: Any = base.import_string  # ty: ignore[missing-attribute]
    paths: list[str] = []

    def noted(path: str) -> Any:
        paths.append(path)
        return import_string(path)

    _running.append(loading)
    try:
        with (
            mock.patch.object(base, "import_string", noted),
            override_settings(MIDDLEWARE=loading.written),
        ):
            HANDLERS["ours"]()
            loading.setting_afterwards = settings.MIDDLEWARE
    finally:
        _running.pop()
    # The factory comes first; the handler that it made loaded all of its own before the others of the outer one.
    rest = len(paths) - len(MIDDLEWARES)
    loading.by["ours"] = [paths[0], *paths[rest:]]
    loading.inner = [path for path in paths[1:rest] if path != FACTORY]
    return loading
