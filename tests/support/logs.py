"""Capture log records of one logger for a scenario (backend-neutral)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any


def _running_task() -> Any:
    try:
        return asyncio.current_task()
    except RuntimeError:  # no running loop
        return None


@contextmanager
def captured_logs(name: str) -> Generator[list[logging.LogRecord]]:
    """The records `name` and its children emit inside the block, DEBUG ones included. Each
    carries `in_task`: False when it was emitted from a loop callback such as a timer, outside any
    task."""
    records: list[logging.LogRecord] = []

    class _Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            record.in_task = _running_task() is not None
            records.append(record)

    logger = logging.getLogger(name)
    handler = _Keep(level=logging.DEBUG)
    level = logger.level
    logger.setLevel(logging.DEBUG)  # DEBUG records are created only when the level allows them
    logger.addHandler(handler)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
