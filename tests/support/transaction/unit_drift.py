"""Read Django's transaction sources for the drift test of ``async_atomic`` (ADR-0011 Validation):
the messages and the logger name the port reproduces."""

from __future__ import annotations

import ast
import inspect
import textwrap
from typing import Any


def string_constants(obj: Any) -> set[str]:
    """Every string literal in the source of ``obj`` (implicitly concatenated literals are one
    constant in the AST, so a message split over several source lines is found whole)."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(obj)))
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def django_source(dotted: str) -> Any:
    """``Atomic.__enter__`` and friends, by dotted name under ``django.db``."""
    from django.db import transaction
    from django.db.backends.base import base

    owners = {"transaction": transaction, "base": base}
    head, *rest = dotted.split(".")
    found: Any = owners[head]
    for name in rest:
        found = getattr(found, name)
    return found


def executor_broken_message() -> str:
    from asyncopation.connection import executor

    return executor._BROKEN_MESSAGE


def django_base_logger_name() -> str:
    from django.db.backends.base import base

    return vars(base)["logger"].name


def atomic_logger_name() -> str:
    from asyncopation.transaction import atomic

    return atomic.logger.name
