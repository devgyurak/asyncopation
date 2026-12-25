"""What the writes of every related manager need (ADR-0021)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from django.db.models import QuerySet

from asyncopation._django import create as dc
from asyncopation._django import query as dq
from asyncopation._django import relations as dr
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation.engine.deferred import load_keys_core
from asyncopation.engine.evaluate import evaluate_list
from asyncopation.engine.runner import run_scopeless_core

__all__ = ["Write", "evaluated", "load_keys", "refuse_queryset"]

type Write[T] = Callable[[], Awaitable[T]]
"""A checked call of a write method, not started yet."""


async def evaluated(objs: Iterable[Any]) -> tuple[Any, ...]:
    """``tuple(objs)``; a QuerySet that has no result yet is read here (``objs`` itself is not filled)."""
    if not isinstance(objs, QuerySet):
        return tuple(objs)
    queryset: Any = objs
    if dq.cached_result(queryset) is None:
        queryset = queryset.fetch_mode(FETCH_RAISE_PEERS)
    return tuple(await evaluate_list(queryset))


async def load_keys(manager: Any, objs: Iterable[Any], name: str) -> None:
    """Load the deferred fields that hold the keys of ``objs``, one query for all of them."""
    pending = [obj for obj in objs if dr.deferred_key(manager, obj) is not None]
    if pending:
        await run_scopeless_core(
            load_keys_core(pending, lambda obj: dr.deferred_key(manager, obj), name)
        )


def refuse_queryset(queryset: Any, name: str, caller: str) -> None:
    """``NotImplementedError`` when the class of ``queryset`` has code of its own for ``name``
    without an async version."""
    dc.version_layer(None, queryset, name, caller=caller)
