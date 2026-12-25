"""Unsaved Category chains with a chosen relation cache, for the unit tests of the probes."""

from __future__ import annotations

from typing import Any

from harness.catalog.models import Category
from tests.support.snapshot_graphs import cache_related


def category_chain(*parents: Any) -> Category:
    """A category whose `parent` cache follows `parents`: each item is "loaded" (a parent
    category), None (loaded as None) or "not-loaded" (no cache entry); the chain stops at the
    first item that is not "loaded"."""
    head = Category(pk=1, name="c-1")
    current = head
    for depth, item in enumerate(parents, start=2):
        if item == "not-loaded":
            break
        if item is None:
            cache_related(current, "parent", None)
            break
        parent = Category(pk=depth, name=f"c-{depth}")
        cache_related(current, "parent", parent)
        current = parent
    return head


def category_rows(*chains: tuple[Any, ...]) -> list[Category]:
    """One `category_chain` per chain."""
    return [category_chain(*chain) for chain in chains]


def categories_with_attribute(name: str, *flags: bool) -> list[Category]:
    """One category per flag; those flagged True carry the public attribute `name`."""
    rows = [Category(pk=i, name=f"c-{i}") for i in range(1, len(flags) + 1)]
    for row, flag in zip(rows, flags, strict=True):
        if flag:
            setattr(row, name, "set")
    return rows
