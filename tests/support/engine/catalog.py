"""QuerySet cases of the harness catalog with fixed rows, for the engine stages without a database.

Every case has a builder (taking the connection alias, so each test compiles in its own alias) and
the rows a PostgreSQL server would return for its compiled SELECT (column order = select order).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from django.db.models import FETCH_PEERS, FETCH_RAISE, F, QuerySet  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from harness.catalog.models import Author, Book, Category, Place, Restaurant
from tests.support.legacy_models import (
    BookOfCurrentNoneAuthor,
    BookOfLegacyAuthor,
    BookOfLegacyNoneAuthor,
    CurrentNoneBook,
    LegacyFromDbBook,
    LegacyNoneBook,
    LegacySelfModeBook,
)
from tests.support.seeded import books_manager_of

_KNOWN_AUTHORS: dict[str, Author] = {}


def known_author(alias: str) -> Author:
    """An unsaved author (pk 10) per alias: the known related object of its related manager.

    One per alias (the tests assert on its identity). Assigning it to a book records the alias on
    its `_state.db`, which a later related manager would use as a routing hint, so every call
    clears that again.
    """
    author = _KNOWN_AUTHORS.setdefault(alias, Author(pk=10, name="known"))
    author._state.db = None
    return author


type Builder = Callable[[str], QuerySet[Any]]
type Rows = list[tuple[Any, ...]]

STAMP = datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)

BOOK_ROWS: Rows = [
    (1, "alpha", 10, Decimal("9.50"), 120, True, STAMP, '{"k": 1}'),
    (2, "beta", 11, Decimal("0.00"), 0, False, None, "{}"),
    (3, "gamma", 10, Decimal("12.34"), 999, True, STAMP, "[1, 2]"),
]
AUTHOR_COLUMNS: Rows = [
    (10, "ann", "ann@example.com", date(1980, 5, 6), 5),
    (11, "bob", "bob@example.com", None, None),
    (10, "ann", "ann@example.com", date(1980, 5, 6), 5),
]
PUBLISHER_COLUMNS: Rows = [(5, "press", "KR"), (None, None, None), (5, "press", "KR")]


def _joined(left: Rows, right: Rows) -> Rows:
    return [(*a, *b) for a, b in zip(left, right, strict=True)]


def _with_extra(rows: Rows, values: list[Any]) -> Rows:
    return [(*row, value) for row, value in zip(rows, values, strict=True)]


# Category.select_related("parent__parent"): the row, its parent (T2), its grandparent (T3).
# A grandchild, a child of a root (NULL grandparent) and a root (NULL parent).
CATEGORY_ROWS: Rows = [
    (8, "grandchild-0", 4, 4, "child-0-0", 1, 1, "root-0", None),
    (4, "child-0-0", 1, 1, "root-0", None, None, None, None),
    (1, "root-0", None, None, None, None, None, None, None),
]
# Synthetic rows (shaped like the seed, not equal to it). Place columns, then the Restaurant's own
# (`place_ptr_id`, `serves_pizza`, `seats`): the multi-table child selected from its parent, or a
# whole Restaurant row.
PLACE_RESTAURANT_ROWS: Rows = [
    (2, "place-1", 10, 2, True, 21),
    (1, "place-0", None, None, None, None),
]
RESTAURANT_ROWS: Rows = [(2, "place-1", 10, 2, False, 21), (4, "place-3", None, 4, False, None)]
RESTAURANT_OWNER_COLUMNS: Rows = [AUTHOR_COLUMNS[0], (None, None, None, None, None)]


def _author_rows() -> Rows:
    return [
        (1, "ann", "ann@example.com", date(1980, 5, 6), 5),
        (2, "bob", "bob@example.com", None, None),
    ]


QUERYSETS: dict[str, Builder] = {
    "book_all": lambda a: Book.objects.using(a).all(),
    "book_select_related_author": lambda a: Book.objects.using(a).select_related("author"),
    "book_annotated": lambda a: Book.objects.using(a).annotate(double_pages=F("pages") * 2),
    "book_only_title": lambda a: Book.objects.using(a).only("title"),
    "book_only_author": lambda a: Book.objects.using(a).only("author"),
    "book_select_related_raise_peers": lambda a: (
        Book.objects.using(a).select_related("author").fetch_mode(FETCH_RAISE_PEERS)  # ty: ignore[missing-attribute] - missing from django-types
    ),
    "book_select_related_only": lambda a: (
        Book.objects.using(a).select_related("author").only("title", "author__name")
    ),
    "book_peers": lambda a: Book.objects.using(a).fetch_mode(FETCH_PEERS),  # ty: ignore[missing-attribute] - missing from django-types
    "book_only_raise": lambda a: Book.objects.using(a).only("title").fetch_mode(FETCH_RAISE),  # ty: ignore[missing-attribute] - missing from django-types
    "book_raise_peers": lambda a: Book.objects.using(a).fetch_mode(FETCH_RAISE_PEERS),  # ty: ignore[missing-attribute] - missing from django-types
    "book_only_raise_peers": lambda a: (
        Book.objects.using(a).only("title").fetch_mode(FETCH_RAISE_PEERS)  # ty: ignore[missing-attribute] - missing from django-types
    ),
    "author_select_related_publisher": lambda a: Author.objects.using(a).select_related(
        "publisher"
    ),
    "values": lambda a: Book.objects.using(a).values("title", "pages"),
    "values_list": lambda a: Book.objects.using(a).values_list("title", "pages"),
    "values_list_flat": lambda a: Book.objects.using(a).values_list("title", flat=True),
    "values_list_named": lambda a: Book.objects.using(a).values_list("title", "pages", named=True),
    "author_books": lambda a: books_manager_of(known_author(a)).using(a).all(),
    "author_books_select_related": lambda a: (
        books_manager_of(known_author(a)).using(a).select_related("author")
    ),
    "author_books_only_title": lambda a: books_manager_of(known_author(a)).using(a).only("title"),
    "category_select_related_grandparent": lambda a: Category.objects.using(a).select_related(
        "parent__parent"
    ),
    "place_select_related_restaurant": lambda a: Place.objects.using(a).select_related(
        "restaurant"
    ),
    "restaurant_all": lambda a: Restaurant.objects.using(a).all(),
    "restaurant_select_related_owner": lambda a: Restaurant.objects.using(a).select_related(
        "owner"
    ),
    # A from_db() override without fetch_mode (deprecated in Django 6.1), on the root model and on
    # select_related models one and two levels down (#81).
    "legacy_book_deferred_raise": lambda a: (
        LegacyFromDbBook.objects.using(a).defer("title").fetch_mode(FETCH_RAISE)  # ty: ignore[missing-attribute] - missing from django-types
    ),
    "legacy_related_raise": lambda a: (
        BookOfLegacyAuthor.objects.using(a)  # ty: ignore[missing-attribute] - missing from django-types
        .select_related("author__publisher")
        .fetch_mode(FETCH_RAISE)
    ),
    "legacy_related_peers": lambda a: (
        BookOfLegacyAuthor.objects.using(a).select_related("author").fetch_mode(FETCH_PEERS)  # ty: ignore[missing-attribute] - missing from django-types
    ),
    "legacy_book_peers": lambda a: LegacyFromDbBook.objects.using(a).fetch_mode(FETCH_PEERS),  # ty: ignore[missing-attribute] - missing from django-types
    "legacy_self_mode_raise": lambda a: LegacySelfModeBook.objects.using(a).fetch_mode(FETCH_RAISE),  # ty: ignore[missing-attribute] - missing from django-types
    "legacy_none_raise": lambda a: LegacyNoneBook.objects.using(a).fetch_mode(FETCH_RAISE),  # ty: ignore[missing-attribute] - missing from django-types
    # The same in FETCH_RAISE_PEERS, the mode aq() / aobjects apply (#15, ADR-0010 Decision 1).
    "legacy_book_raise_peers": lambda a: (
        LegacyFromDbBook.objects.using(a).defer("title").fetch_mode(FETCH_RAISE_PEERS)  # ty: ignore[missing-attribute] - missing from django-types
    ),
    "legacy_related_raise_peers": lambda a: (
        BookOfLegacyAuthor.objects.using(a)  # ty: ignore[missing-attribute] - missing from django-types
        .select_related("author__publisher")
        .fetch_mode(FETCH_RAISE_PEERS)
    ),
    "legacy_related_level1_raise_peers": lambda a: (
        BookOfLegacyAuthor.objects.using(a).select_related("author").fetch_mode(FETCH_RAISE_PEERS)  # ty: ignore[missing-attribute] - missing from django-types
    ),
    "legacy_related_level2_deferred_raise_peers": lambda a: (
        BookOfLegacyAuthor.objects.using(a)  # ty: ignore[missing-attribute] - missing from django-types
        .select_related("author__publisher")
        .defer("author__publisher__name")
        .fetch_mode(FETCH_RAISE_PEERS)
    ),
    "legacy_none_raise_peers": lambda a: LegacyNoneBook.objects.using(a).fetch_mode(  # ty: ignore[missing-attribute] - missing from django-types
        FETCH_RAISE_PEERS
    ),
    "legacy_none_related_raise_peers": lambda a: (
        BookOfLegacyNoneAuthor.objects.using(a)  # ty: ignore[missing-attribute] - missing from django-types
        .select_related("author")
        .fetch_mode(FETCH_RAISE_PEERS)
    ),
    "legacy_none_related_raise": lambda a: (
        BookOfLegacyNoneAuthor.objects.using(a).select_related("author").fetch_mode(FETCH_RAISE)  # ty: ignore[missing-attribute] - missing from django-types
    ),
    "legacy_none_peers": lambda a: LegacyNoneBook.objects.using(a).fetch_mode(FETCH_PEERS),  # ty: ignore[missing-attribute] - missing from django-types
    "current_none_raise_peers": lambda a: CurrentNoneBook.objects.using(a).fetch_mode(  # ty: ignore[missing-attribute] - missing from django-types
        FETCH_RAISE_PEERS
    ),
    "current_none_related_raise_peers": lambda a: (
        BookOfCurrentNoneAuthor.objects.using(a)  # ty: ignore[missing-attribute] - missing from django-types
        .select_related("author")
        .fetch_mode(FETCH_RAISE_PEERS)
    ),
    "legacy_none_related_peers": lambda a: (
        BookOfLegacyNoneAuthor.objects.using(a).select_related("author").fetch_mode(FETCH_PEERS)  # ty: ignore[missing-attribute] - missing from django-types
    ),
    "book_empty": lambda a: Book.objects.using(a).filter(pk__in=[]),
    "book_filtered": lambda a: Book.objects.using(a).filter(pages=5, published=True),
    "book_for_update": lambda a: Book.objects.using(a).select_for_update(),
    "book_extra_select": lambda a: Book.objects.using(a).extra(select={"one": "1"}),
    "book_union_values_unselected_order": lambda a: (
        Book.objects.using(a)
        .filter(pk__lt=5)
        .union(Book.objects.using(a).filter(pk__gt=40))
        .values("title")
        .order_by("pages")
    ),
    "book_union_named_unselected_order": lambda a: (
        Book.objects.using(a)
        .filter(pk__lt=5)
        .union(Book.objects.using(a).filter(pk__gt=40))
        .values_list("title", named=True)
        .order_by("pages")
    ),
    "book_values_extra": lambda a: (
        Book.objects.using(a).extra(select={"x": "pages * 2"}).values("title", "x")
    ),
    "book_ordering_column": lambda a: (
        Book.objects.using(a).values("title").distinct().order_by("pages")
    ),
}

ROWS: dict[str, Rows] = {
    "book_all": BOOK_ROWS,
    "book_select_related_author": _joined(BOOK_ROWS, AUTHOR_COLUMNS),
    "book_annotated": _with_extra(BOOK_ROWS, [240, 0, 1998]),
    "book_only_title": [(1, "alpha"), (2, "beta")],
    "book_only_author": [(1, 0), (2, None)],  # a key of 0 is not None
    "book_select_related_raise_peers": _joined(BOOK_ROWS, AUTHOR_COLUMNS),
    "book_select_related_only": [(1, "alpha", 5, 5, "ann"), (2, "beta", 6, 6, "bob")],
    "book_peers": BOOK_ROWS,
    "book_only_raise": [(1, "alpha"), (2, "beta")],
    "book_raise_peers": BOOK_ROWS,
    "book_only_raise_peers": [(1, "alpha"), (2, "beta")],
    "author_select_related_publisher": _joined(_author_rows(), PUBLISHER_COLUMNS[:2]),
    "author_books": BOOK_ROWS,
    "author_books_select_related": _joined(BOOK_ROWS, AUTHOR_COLUMNS),
    "author_books_only_title": [(1, "alpha"), (2, "beta")],
    "category_select_related_grandparent": CATEGORY_ROWS,
    "place_select_related_restaurant": PLACE_RESTAURANT_ROWS,
    "restaurant_all": RESTAURANT_ROWS,
    "restaurant_select_related_owner": _joined(RESTAURANT_ROWS, RESTAURANT_OWNER_COLUMNS),
    "values": [("alpha", 120), ("beta", 0)],
    "legacy_book_deferred_raise": [(1,), (2,)],
    "legacy_related_raise": [(1, "alpha", 1, 1, "ann", 5, 5, "pub")],
    "legacy_related_peers": [(1, "alpha", 1, 1, "ann", 5), (2, "beta", 2, 2, "bob", None)],
    "legacy_book_peers": [(1, "alpha"), (2, "beta")],
    "legacy_self_mode_raise": [(1, "alpha"), (2, "beta")],
    "legacy_none_raise": [(1, "alpha"), (2, "beta")],
    "legacy_book_raise_peers": [(1,), (2,)],
    "legacy_related_raise_peers": [
        (1, "alpha", 1, 1, "ann", 5, 5, "pub"),
        (2, "beta", 2, 2, "bob", 5, 5, "pub"),
    ],
    "legacy_related_level1_raise_peers": [
        (1, "alpha", 1, 1, "ann", 5),
        (2, "beta", 2, 2, "bob", 5),
    ],
    "legacy_related_level2_deferred_raise_peers": [
        (1, "alpha", 1, 1, "ann", 5, 5),
        (2, "beta", 2, 2, "bob", 5, 5),
    ],
    "legacy_none_raise_peers": [(1, "alpha"), (2, "beta")],
    "legacy_none_related_raise_peers": [(1, "alpha", 1, 1, "ann"), (2, "beta", 2, 2, "bob")],
    "legacy_none_related_raise": [(1, "alpha", 1, 1, "ann"), (2, "beta", 2, 2, "bob")],
    "legacy_none_peers": [(1, "alpha"), (2, "beta")],
    "current_none_raise_peers": [(1, "alpha"), (2, "beta")],
    "current_none_related_raise_peers": [(1, "alpha", 1, 1, "ann"), (2, "beta", 2, 2, "bob")],
    "legacy_none_related_peers": [(1, "alpha", 1, 1, "ann"), (2, "beta", 2, 2, "bob")],
    "values_list": [("alpha", 120), ("beta", 0)],
    "values_list_flat": [("alpha",), ("beta",)],
    "values_list_named": [("alpha", 120), ("beta", 0)],
}
