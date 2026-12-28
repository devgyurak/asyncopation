"""Which classes a handler loads for ``MIDDLEWARE``, and what everybody else reads there meanwhile (ADR-0018)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from unittest import mock

from django.conf import settings
from django.core.handlers import base
from django.test import override_settings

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
