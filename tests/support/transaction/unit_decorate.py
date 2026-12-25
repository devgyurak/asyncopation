"""Functions to decorate in the ``@async_atomic`` unit tests (ADR-0011 Decision 1, D4)."""

from __future__ import annotations

from typing import Any

from asyncopation.transaction import async_atomic


def sync_function() -> None:
    return None


async def async_generator_function() -> Any:
    yield None


NOT_A_COROUTINE_FUNCTION = (
    r"^async_atomic decorates coroutine functions \(async def\); .+ is not one$"
)
"""The D4 ``TypeError`` message, as a ``pytest.raises(match=...)`` pattern."""

NOT_COROUTINE_FUNCTIONS: dict[str, Any] = {
    "sync-function": sync_function,
    "async-generator-function": async_generator_function,
}


def decorate(form: str, name: str) -> Any:
    """Apply ``async_atomic`` to ``NOT_COROUTINE_FUNCTIONS[name]`` in the bare form
    (``@async_atomic``) or the called form (``@async_atomic(using="default")``)."""
    func = NOT_COROUTINE_FUNCTIONS[name]
    if form == "bare":
        return async_atomic(func)
    return async_atomic(using="default")(func)


def recursive_decorated() -> Any:
    """A decorated coroutine function that calls itself once: the inner call nests."""

    @async_atomic
    async def work(depth: int) -> int:
        if depth:
            return await work(depth - 1)
        return depth

    return work
