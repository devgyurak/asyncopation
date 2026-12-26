"""``DATABASES[alias]["ASYNCOPATION"]["pool"]`` of the drivers whose pool Django does not know (ADR-0001 Decision 8).

It is not in ``OPTIONS``: Django's own backends would take it for theirs.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from django.core.exceptions import ImproperlyConfigured

# Pool sizes: ADR-0001 Decision 8 (measured in docs/benchmarks.md, "Pool size"); the acquire timeout is
# the psycopg_pool default.
DEFAULT_POOL_OPTIONS: dict[str, Any] = {
    "min_size": 1,
    "max_size": 10,
    "timeout": 30.0,
    "max_waiting": 0,  # 0: no limit on acquires in progress
    "max_idle": 3600,  # a connection idle this long is replaced (seconds)
}
_POOL_KEYS = frozenset(DEFAULT_POOL_OPTIONS)
_MINIMUMS = {"min_size": 0, "max_size": 1, "max_waiting": 0, "max_idle": 1}


def pool_options(alias: str, pool: Any) -> dict[str, Any]:
    """The options, checked and with the defaults; ``ImproperlyConfigured`` for a wrong one."""
    where = f"DATABASES[{alias!r}]['ASYNCOPATION']"
    if pool is None:
        return dict(DEFAULT_POOL_OPTIONS)
    if not isinstance(pool, Mapping):
        raise ImproperlyConfigured(f"{where}['pool'] must be a mapping, not {type(pool).__name__}.")
    unknown = sorted(str(key) for key in pool if key not in _POOL_KEYS)
    invalid = sorted(
        str(key) for key, value in pool.items() if key in _POOL_KEYS and _invalid(key, value)
    )
    if unknown or invalid:
        raise ImproperlyConfigured(
            f"{where}['pool'] is invalid: unknown keys {unknown}; invalid values {invalid} "
            "(min_size int >= 0, max_size int >= 1, max_waiting int >= 0, "
            "max_idle int >= 1 (whole seconds a connection may stay idle), "
            "timeout int or float > 0; a bool is never accepted)."
        )
    merged = {**DEFAULT_POOL_OPTIONS, **pool}
    if "max_size" not in pool:
        merged["max_size"] = max(DEFAULT_POOL_OPTIONS["max_size"], merged["min_size"])
    if merged["min_size"] > merged["max_size"]:
        raise ImproperlyConfigured(
            f"{where}['pool']: min_size {merged['min_size']} is greater than max_size "
            f"{merged['max_size']}."
        )
    return merged


def _invalid(key: str, value: Any) -> bool:
    if isinstance(value, bool):
        return True
    if key in _MINIMUMS:
        return not isinstance(value, int) or value < _MINIMUMS[key]
    return not isinstance(value, int | float) or value <= 0
