"""Spies on what an asyncmy connection puts on the wire (MySQL / MariaDB): bytes written and
transport aborts. They wrap the connection's own methods, which keep working."""

from __future__ import annotations

from typing import Any


def count_writes(raw: Any) -> list[int]:
    """The sizes of every packet `raw` writes from now on."""
    writes: list[int] = []
    original = raw._write_bytes

    def write(data: bytes) -> Any:
        writes.append(len(data))
        return original(data)

    raw._write_bytes = write
    return writes


def count_aborts(raw: Any) -> list[int]:
    """One entry per call of `raw`'s transport `abort()` from now on."""
    calls: list[int] = []
    transport = raw._transport
    original = transport.abort

    def abort() -> None:
        calls.append(1)
        original()

    transport.abort = abort
    return calls
