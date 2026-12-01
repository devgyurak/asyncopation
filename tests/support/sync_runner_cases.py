"""Cores that report what they see while ``run_core_sync`` drives them (DB-free: no ``Execute``).

Every function only observes and returns an outcome; the tests assert."""

from __future__ import annotations

from typing import Any

from django.db import connections

from asyncopation.engine.compiled import ResultKind
from asyncopation.engine.runner import Compile, Core
from harness.catalog.models import Book
from tests.support.compile_wrappers import make_wrapper
from tests.support.sync_runner import run_core_sync

ALIAS = "default"


def _seeing() -> Core[Any]:
    """Returns ``connections[ALIAS]`` as seen in the core's synchronous stretch (no request)."""
    return connections[ALIAS]
    yield  # pragma: no cover - makes this a generator


def _compiling() -> Core[Any]:
    """Yields one ``Compile``; returns the connection its compiler used and what the core sees
    after it."""
    compiled = yield Compile(Book.objects.using(ALIAS).filter(pages__gt=1).query, ResultKind.MULTI)
    return compiled.compiler.connection, connections[ALIAS]


def seen_in_the_stretch(*, with_wrapper: bool) -> tuple[bool, bool]:
    """``(is the wrapper, is a compile-only wrapper)`` for ``connections[ALIAS]`` in the core."""
    wrapper = make_wrapper(ALIAS)
    seen = run_core_sync(_seeing(), ALIAS, wrapper=wrapper if with_wrapper else None)
    return seen is wrapper, type(seen).__name__.endswith("CompileWrapper")


def compiled_with_a_wrapper() -> tuple[bool, bool, bool]:
    """``(compiler used the wrapper, core saw it after the Compile, Django's connection is back
    once the run ended)``."""
    wrapper = make_wrapper(ALIAS)
    compiler_connection, after = run_core_sync(_compiling(), ALIAS, wrapper=wrapper)
    return compiler_connection is wrapper, after is wrapper, connections[ALIAS] is not wrapper
