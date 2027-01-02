"""Counts the queries a snapshot of real ``only()``/``defer()`` rows runs (sync ORM)."""

from __future__ import annotations

from typing import Any

from django.db import DEFAULT_DB_ALIAS

from tests.support.capture.counts import fresh_capture
from tests.support.differential import QuerySetFactory
from tests.support.snapshot import DEFERRED_TYPE, snapshot_result


def evaluate_and_snapshot_query_counts(
    build: QuerySetFactory, fetch_mode: Any
) -> tuple[int, int, int]:
    """``(rows, queries to evaluate the queryset, queries run by snapshotting its rows)``."""
    with fresh_capture(DEFAULT_DB_ALIAS) as context:
        rows = list(build().fetch_mode(fetch_mode))  # ty: ignore[missing-attribute] - missing from django-types
        evaluated = len(context)
        snapshot_result(rows)
    return len(rows), evaluated, len(context) - evaluated


def count_deferred_markers(build: QuerySetFactory) -> int:
    """How many ``"<deferred>"`` markers the snapshot of ``build()`` holds (sync ORM)."""
    return repr(snapshot_result(list(build()))).count(DEFERRED_TYPE)


def deferred_field_names(build: QuerySetFactory) -> frozenset[str]:
    """Attnames ``only()``/``defer()`` left unloaded on the first row of ``build()`` (sync ORM)."""
    return frozenset(build()[0].get_deferred_fields())
