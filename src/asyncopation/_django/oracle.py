"""Oracle boundary of the Django wrapper (ADR-0024 Decision 3).

Re-exports what the compile-only wrapper is composed of: Django's backend-neutral ``BaseDatabaseWrapper`` and the
classes of its Oracle backend. Importing this module imports ``oracledb`` *through Django*
(``django.db.backends.oracle.base`` needs it and sets ``NLS_LANG`` and
``ORA_NCHAR_LITERAL_REPLACE`` in the environment, as Django does itself when it loads this ``ENGINE``); Asyncopation
imports the driver only in ``asyncopation.drivers``. Django's real ``DatabaseWrapper`` is not used. Import it lazily,
so that other installs never need ``oracledb``. ``DatabaseOperations`` comes from ``base``: the two modules import each
other, which fails when ``operations`` is imported first. Only ``compile/`` may use ``BaseWrapper``.
"""

from __future__ import annotations

from typing import Any

from django.db.backends.base.base import BaseDatabaseWrapper as BaseWrapper
from django.db.backends.oracle.base import DatabaseOperations  # ty: ignore[missing-module-member]
from django.db.backends.oracle.client import DatabaseClient
from django.db.backends.oracle.creation import DatabaseCreation
from django.db.backends.oracle.features import DatabaseFeatures
from django.db.backends.oracle.introspection import DatabaseIntrospection

__all__ = [
    "BaseWrapper",
    "DatabaseClient",
    "DatabaseCreation",
    "DatabaseFeatures",
    "DatabaseIntrospection",
    "DatabaseOperations",
    "inject_oracle_version",
]


# Ported from django/db/backends/oracle/base.py::DatabaseWrapper.oracle_version @ 6.1.4
# Changes: the value is given, not read from a connection.
def inject_oracle_version(wrapper: Any, version: tuple[int, ...]) -> None:
    """Pre-fill ``oracle_version`` (a ``cached_property`` of Django's wrapper that would connect)."""
    wrapper.__dict__["oracle_version"] = version
