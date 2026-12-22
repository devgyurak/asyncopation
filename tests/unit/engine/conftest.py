"""Fixtures for the engine unit tests."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

import pytest


def _forbidden(what: str) -> Callable[..., Any]:
    def tripwire(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"unexpected {what}")

    return tripwire


@pytest.fixture
def no_thread_hop(monkeypatch: pytest.MonkeyPatch) -> None:
    """A thread hop fails the run: Django's dispatcher wrapping its sync receivers with
    `sync_to_async` (inside `Signal.asend`), and any asgiref `SyncToAsync` call."""
    monkeypatch.setattr("django.dispatch.dispatcher.sync_to_async", _forbidden("sync_to_async"))
    # Marked as a coroutine function, as the `async def __call__` it replaces.
    tripwire = inspect.markcoroutinefunction(_forbidden("SyncToAsync call"))
    monkeypatch.setattr("asgiref.sync.SyncToAsync.__call__", tripwire)
