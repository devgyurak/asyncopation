"""A second alias on the live test database (ADR-0011 Decision 4: one transaction state per pinned
executor, so another alias nests independently - ``on_commit(using=...)`` included).

``harness/settings.py`` defines only ``default``; ``alias_copy`` adds ``other`` to Django's
configured ``DATABASES`` as a copy of ``default`` (the same test database, its own pool). Every
function only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

import copy
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any
from unittest import mock

from tests.support.executors.ops import raised_by
from tests.support.hooks.events import Recorder
from tests.support.hooks.scenarios import registered
from tests.support.transaction.live_sql import (
    ScenarioError,
    committed_names,
    insert,
    insert_sql,
    normalized_controls,
)

OTHER = "other"


@contextmanager
def alias_copy(alias: str = OTHER, source: str = "default") -> Generator[None]:
    """Django's configured settings with ``alias`` added as a copy of ``source``."""
    from django.db import connections

    databases = copy.deepcopy(dict(connections.settings))
    databases[alias] = copy.deepcopy(databases[source])
    with mock.patch.dict(connections.__dict__, {"settings": databases}):
        yield


def _controls_of(recorder: Recorder, alias: str) -> list[str]:
    return normalized_controls(event.sql for event in recorder.started if event.alias == alias)


@dataclass(frozen=True)
class OtherAlias:
    error: BaseException | None
    """What the ``default`` block raised (the ``ScenarioError`` it raised on purpose)."""
    ran: list[str]
    """The hooks that ran, in order."""
    ran_before_default_ended: list[str]
    """The hooks that had run when the ``other`` block was left (``default`` still open)."""
    committed_before_default_ended: list[str]
    """What another session saw at that point."""
    rows: list[str]
    """The committed names at the end."""
    default_controls: list[str]
    other_controls: list[str]
    in_flight: dict[str, int]


async def other_alias_inside_a_failing_default_block(table: str) -> OtherAlias:
    """``async with async_atomic(): insert a; async with async_atomic(using="other"): insert b;
    on_commit(hook, using="other")`` - then the ``default`` block raises, so it rolls back."""
    from asyncopation import async_atomic, on_commit
    from asyncopation.connection import registry
    from asyncopation.connection.executor import current_executor

    recorder = Recorder()
    ran: list[str] = []
    seen: dict[str, Any] = {}

    async def run() -> None:
        async with async_atomic():
            await insert("a", table)
            async with async_atomic(using=OTHER):
                await current_executor(OTHER).execute(insert_sql(table), ("b",))
                await on_commit(partial(ran.append, "other-hook"), using=OTHER)
            seen["ran"] = list(ran)
            seen["committed"] = await committed_names(table)
            raise ScenarioError("the default block failed")

    with registered(recorder):
        error = await raised_by(run())
    return OtherAlias(
        error,
        ran,
        seen.get("ran", []),
        seen.get("committed", []),
        await committed_names(table),
        _controls_of(recorder, "default"),
        _controls_of(recorder, OTHER),
        {alias: registry.in_flight(alias) for alias in ("default", OTHER)},
    )
