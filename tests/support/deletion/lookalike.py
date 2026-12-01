"""An ``on_delete`` handler shaped like Django's ``SET(value)`` closure but defined outside
``django.db.models.deletion``: the classifier must not take it for the built-in (ADR-0013
Decision 6). Its qualified name is ``SET.<locals>.set_on_delete`` and its ``deconstruct()`` is
Django's, so only the module tells them apart."""

from __future__ import annotations

from typing import Any


def SET(value: Any) -> Any:
    def set_on_delete(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
        collector.add_field_update(field, value, sub_objs)

    set_on_delete.lazy_sub_objs = True  # ty: ignore[missing-attribute]
    set_on_delete.deconstruct = lambda: ("django.db.models.SET", (value,), {})  # ty: ignore[missing-attribute]
    return set_on_delete


def custom_handler(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    """A user-defined handler (not a Django built-in)."""
    collector.add_field_update(field, None, sub_objs)


def sentinel_value() -> int:
    """The callable of ``SET(callable)`` (Django's documented ``SET(get_sentinel_user)`` idiom)."""
    return 0
