"""`a.union(b)` as a project writes it, on every database."""

from __future__ import annotations

from typing import Any

from django.db.models import QuerySet

from harness.settings import VENDOR


def union_part(queryset: QuerySet[Any]) -> QuerySet[Any]:
    """Django writes the ordering of `Meta` into each part of a union. Oracle refuses that (tests/integration/oracle/
    test_reads_live.py), so the parts have none there."""
    return queryset.order_by() if VENDOR == "oracle" else queryset


def union_of(first: QuerySet[Any], second: QuerySet[Any]) -> QuerySet[Any]:
    return union_part(first).union(union_part(second))
