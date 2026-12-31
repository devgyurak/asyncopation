"""Live scenarios for a project backend in ENGINE (ADR-0027 Decision 11)."""

from __future__ import annotations

import asyncio
import copy
import uuid
import warnings
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any
from unittest import mock

from django.db import connections

from tests.support.engine_backends import canonical_engine, project_engine
from tests.support.passwords import project_password


def correct_connection_password() -> str:
    return connections.settings["default"]["PASSWORD"]


@asynccontextmanager
async def project_environment(alias: str = "project") -> AsyncGenerator[str]:
    from asyncopation.connection import configure
    from tests.support.lifecycle.checks import teardown_lifecycle

    databases = copy.deepcopy(dict(connections.settings))
    entry = databases[alias] = copy.deepcopy(databases["default"])
    entry["ENGINE"] = project_engine()
    entry["PASSWORD"] = "wrong-settings-password"
    asyncopation = dict(entry.get("ASYNCOPATION") or {})
    asyncopation["engine"] = canonical_engine()
    asyncopation["password"] = project_password
    entry["ASYNCOPATION"] = asyncopation
    with mock.patch.dict(connections.__dict__, {"settings": databases}):
        configure()
        try:
            yield alias
        finally:
            await asyncio.to_thread(connections.close_all)
            await teardown_lifecycle()


async def project_differential() -> Any:
    from harness.catalog.models import Book
    from tests.support.differential import run_differential
    from tests.support.evaluators import ASYNCOPATION

    async with project_environment() as alias:
        build = partial(Book.objects.using(alias).order_by, "pk")
        return await run_differential(build, ASYNCOPATION["list"])


@dataclass(frozen=True)
class GuardOutcome:
    write_error: str | None
    read_warning: str | None
    allowed_error: str | None


def _write_in_thread(alias: str, name: str) -> str | None:
    from django.db import connections

    from harness.catalog.models import Tag

    try:
        Tag.objects.using(alias).create(name=name)
    except Exception as exc:
        return type(exc).__name__
    finally:
        connections[alias].close()
    return None


def _read_in_thread(alias: str) -> str | None:
    from django.db import connections

    from harness.catalog.models import Tag

    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            Tag.objects.using(alias).count()
    finally:
        connections[alias].close()
    return type(caught[0].message).__name__ if caught else None


async def project_guard() -> GuardOutcome:
    from asyncopation import allow_django_connection, async_atomic

    async with project_environment() as alias:
        name = f"guard-{uuid.uuid4().hex[:8]}"
        async with async_atomic(using=alias):
            write_error = await asyncio.to_thread(_write_in_thread, alias, name)
            read_warning = await asyncio.to_thread(_read_in_thread, alias)
            with allow_django_connection():
                allowed_error = await asyncio.to_thread(_write_in_thread, alias, name + "-ok")
        return GuardOutcome(write_error, read_warning, allowed_error)


@dataclass(frozen=True)
class RolledBackOutcome:
    inside: int
    after: int


async def project_rolled_back() -> RolledBackOutcome:
    from asyncopation import aq
    from asyncopation.testing import rolled_back
    from harness.catalog.models import Tag

    async with project_environment() as alias:
        name = f"rolled-{uuid.uuid4().hex[:8]}"
        async with rolled_back(alias):
            await aq(Tag.objects.using(alias)).acreate(name=name)
            inside = await aq(Tag.objects.using(alias).filter(name=name)).acount()
        after = await aq(Tag.objects.using(alias).filter(name=name)).acount()
        return RolledBackOutcome(inside, after)
