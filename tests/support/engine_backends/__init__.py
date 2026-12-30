"""Project backends for the ADR-0027 Decision 11 tests (never imported by src/)."""

from __future__ import annotations

from harness.settings import VENDOR


def project_engine() -> str:
    if VENDOR == "postgresql":
        return "tests.support.engine_backends.postgresql"
    if VENDOR in ("mysql", "mariadb"):
        return "tests.support.engine_backends.mysql"
    return "tests.support.engine_backends.oracle"


def canonical_engine() -> str:
    if VENDOR == "postgresql":
        return "django.db.backends.postgresql"
    if VENDOR in ("mysql", "mariadb"):
        return "django.db.backends.mysql"
    return "django.db.backends.oracle"
