"""`await afetch(obj, name)` against Django's `getattr(obj, name)` (ADR-0010 Decision 2 and
Validation): the same parents are loaded on both sides, one relation or deferred field is read (a
relation whose key is deferred loads the key first, Decision 2's nested load), and the two sides are
compared by the outcome (the value's snapshot with its type, or the exception's type and message),
the state of every parent and peer afterwards (snapshots with every cached relation, the
`_prefetched_objects_cache` Django's prefetch sets, the mode and peers of every cached related
object, which parents share one), the statements (SQL and parameters) that reached the database
and the query counts (#9: Django's `CaptureQueriesContext` against `capture_queries`, which also see
what `execute_wrapper` and the observer's statement list leave out, such as a BEGIN or a second
connection's query).

`AFETCH_PEERS` is compared with Django's `FETCH_PEERS`. `AFETCH_ONE` is compared with Django's
`FETCH_ONE` dispatch in `FETCH_ONE_TRACKING`, a `FetchOne` that also tracks peers: its loads are
`FETCH_ONE`'s (same dispatch, same statements, `test_fetch_one_tracking_matches_fetch_one` checks
it), and the objects they load get peers lists as `afetch()`'s do. Every object `afetch()` loads is
`FETCH_RAISE_PEERS` (Decision 3), so Django's modes of loaded objects are compared under that name.
"""

from __future__ import annotations

import contextlib
import pickle
from collections.abc import AsyncGenerator, Callable, Generator
from dataclasses import dataclass
from typing import Any
from unittest import mock

import pytest
from django.db import connections
from django.db.models import FETCH_ONE, FETCH_PEERS, FETCH_RAISE, Model  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.fetch_modes import FetchOne  # ty: ignore[import-not-found] - missing from django-types

from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from harness.catalog.models import (
    Author,
    AuthorProfile,
    Book,
    BookEdition,
    Category,
    Comment,
    FieldZoo,
    Place,
    Restaurant,
    Review,
)
from harness.seed import MISSING_BOOK_ID
from tests.support.capture.counts import AsyncCounter, Counts, SyncCounter
from tests.support.related_managers import isolated_content_type_cache, warm_content_type_cache
from tests.support.seeded import in_sync
from tests.support.snapshot import snapshot, snapshot_value

ALIAS = "default"
type Statements = list[tuple[str, tuple[Any, ...]]]


class FetchOneTracking(FetchOne):
    """Django's `FETCH_ONE` loads, with peers lists for the objects they load."""

    __slots__ = ()

    track_peers = True

    def __reduce__(self) -> str:
        return "FETCH_ONE_TRACKING"


FETCH_ONE_TRACKING = FetchOneTracking()
# The Django mode each `afetch()` mode is compared with.
DJANGO_MODES = {"peers": FETCH_PEERS, "one": FETCH_ONE_TRACKING}
_LOADED_MODES = {"FetchPeers", "FetchOne", "FetchOneTracking", "FetchRaisePeers"}


@dataclass(frozen=True)
class Case:
    """Parents loaded by ``build()`` (a QuerySet, or a list for ``parents="list"``), the target
    ``targets(parents)`` and the objects whose state is compared, ``compared(parents)``."""

    build: Callable[[], Any]
    name: str
    index: int = 0
    # aq: `aq(build()).alist()` on our side; raising: the sync ORM in FETCH_RAISE_PEERS (the same
    # instances, peers and modes as `alist()`, without a driver: the cases answered without a query
    # run on every backend); list: `build()` itself on both sides; get: one `get()`; pickled: the
    # first instance, pickled and unpickled (no peers); sync-peers / sync-one: our parents loaded by
    # the sync ORM in FETCH_PEERS / FETCH_ONE (Decision 3).
    parents: str = "aq"
    level: str | None = None  # read the target and the state on this select_related level
    # run on the objects of both sides before the read (an assignment: no I/O)
    prepare: Callable[[list[Any]], None] | None = None
    # read on the target before the compared read, in `FETCH_ONE` / `AFETCH_ONE` (its statements are
    # not compared): a field loaded on the target only
    preload: str | None = None
    # `bulk_batch_size` answered with this on both sides (Django's `ops`, our `BatchSize`)
    batch_size: int | None = None
    # the ContentType cache at the read: "warm" (every row cached), "cold" (empty); the keys it holds
    # afterwards are part of the state. None: whatever the process cached.
    content_types: str | None = None
    # the outcome also names the relation caches of the loaded object that hold the target (the
    # requester in a one-to-one's reverse cache)
    back_pointers: bool = False


def _dangling_reviews() -> Any:
    return Review.objects.order_by("pk")


def _assign_author(books: list[Any], index: int) -> None:
    """Cache an author on ``books[index]`` by assignment (``__set__``: no I/O), so the many-path of
    another peer skips it."""
    assigned = Author(pk=books[index].author_id, name="assigned", email="a@example.com")
    assigned._state.fetch_mode = FETCH_RAISE_PEERS  # ty: ignore[missing-attribute] - not renamed on Django's side
    books[index].author = assigned


def _lone_dangling_review() -> Any:
    return Review.objects.filter(book_id=MISSING_BOOK_ID).order_by("pk")[:1]


def _cache_author(books: list[Any], index: int) -> None:
    """Cache an author on ``books[index]`` without its ``author_id`` (``set_cached_value``: no I/O,
    the attname stays deferred), so loading ``author_id`` must clear it as Django does."""
    cached = Author(pk=10**9, name="cached", email="c@example.com")
    cached._state.fetch_mode = FETCH_RAISE_PEERS  # ty: ignore[missing-attribute] - not renamed on Django's side
    Book.author.field.set_cached_value(books[index], cached)  # ty: ignore[missing-attribute]


def _vanish(objects: list[Any], index: int) -> None:
    """Point ``objects[index]`` at a primary key with no row (as if the row was deleted after the
    evaluation): assignment only."""
    objects[index].pk = MISSING_BOOK_ID


def _unsave(objects: list[Any], index: int) -> None:
    objects[index].pk = None


COMMENTED = ("on book-0", "on book-1", "on book-2", "on author-0", "on author-1", "on author-2")


def six_comments(*only: str) -> Callable[[], Any]:
    """Six comments, three on books then three on authors (``only`` these fields loaded)."""

    def build() -> Any:
        comments = Comment.objects.filter(body__in=COMMENTED).order_by("pk")
        return comments.only(*only) if only else comments

    return build


def _set(**values: Any) -> Callable[[list[Any]], None]:
    """Assign attributes of the first object (no I/O)."""

    def prepare(objects: list[Any]) -> None:
        for name, value in values.items():
            setattr(objects[0], name, value)

    return prepare


def _cache_target(comments: list[Any], *, offset: int = 0) -> None:
    """Cache a book as the first comment's target (``set_cached_value``: no I/O), the one its
    ``object_id`` names or, with ``offset``, another one (a stale target)."""
    target = Book(pk=comments[0].object_id + offset, title="cached", author_id=1)
    target._state.db = ALIAS
    target._state.fetch_mode = FETCH_RAISE_PEERS  # ty: ignore[missing-attribute] - not renamed on Django's side
    Comment.target.field.set_cached_value(comments[0], target)  # ty: ignore[missing-union-attribute]


def _cache_stale_target(comments: list[Any]) -> None:
    _cache_target(comments, offset=1)


def _cache_no_target(comments: list[Any]) -> None:
    Comment.target.field.set_cached_value(comments[0], None)  # ty: ignore[missing-union-attribute]


def _clear_peer_content_type(comments: list[Any]) -> None:
    """The second comment has no content type: Django never reads its (deferred) object id."""
    comments[1].content_type_id = None


def _leave_one_type_without_a_target(comments: list[Any]) -> None:
    """The first comment is the only one on a book, without an object id: no target query loads its
    type, so only ``gfk_key`` looks it up."""
    comments[0].object_id = None
    for comment in comments[1:3]:
        comment.content_type_id = comments[5].content_type_id
        comment.object_id = comments[5].object_id


GENERIC_CASES: dict[str, Case] = {
    "comment-target": Case(six_comments(), "target", content_types="warm"),
    "comment-author-target": Case(six_comments(), "target", index=5, content_types="warm"),
    "comment-target-cold": Case(six_comments(), "target", content_types="cold"),
    "comment-missing-target": Case(
        six_comments(), "target", content_types="warm", prepare=_set(object_id=MISSING_BOOK_ID)
    ),
    "comment-null-content-type": Case(
        six_comments(), "target", content_types="cold", prepare=_set(content_type_id=None)
    ),
    "comment-null-object-id": Case(
        six_comments(), "target", content_types="cold", prepare=_set(object_id=None)
    ),
    "comment-only-of-its-type-null-object-id": Case(
        six_comments(), "target", content_types="cold", prepare=_leave_one_type_without_a_target
    ),
    "comment-missing-content-type": Case(
        six_comments(),
        "target",
        content_types="cold",
        prepare=_set(content_type_id=MISSING_BOOK_ID),
    ),
    "comment-cached-target": Case(
        six_comments(), "target", content_types="warm", prepare=_cache_target
    ),
    "comment-cached-target-cold": Case(
        six_comments(), "target", content_types="cold", prepare=_cache_target
    ),
    "comment-stale-target": Case(
        six_comments(), "target", content_types="warm", prepare=_cache_stale_target
    ),
    "comment-stale-target-cold": Case(
        six_comments(), "target", content_types="cold", prepare=_cache_stale_target
    ),
    "comment-cached-none-target": Case(
        six_comments(), "target", content_types="cold", prepare=_cache_no_target
    ),
    "unpickled-comment-target-cold": Case(
        six_comments(), "target", content_types="cold", parents="pickled"
    ),
    "sync-fetch-one-comment-target": Case(
        six_comments(), "target", content_types="warm", parents="sync-one"
    ),
    "sync-fetch-peers-comment-target": Case(
        six_comments(), "target", content_types="warm", parents="sync-peers"
    ),
    "unsaved-comment-target": Case(
        lambda: [Comment(body="new")], "target", content_types="cold", parents="list"
    ),
    "comment-deferred-object-id-target": Case(
        six_comments("body", "content_type"), "target", content_types="warm"
    ),
    "comment-deferred-content-type-target": Case(
        six_comments("body", "object_id"), "target", content_types="warm"
    ),
    "comment-deferred-content-type-cached-none-target": Case(
        six_comments("body", "object_id"),
        "target",
        content_types="warm",
        prepare=_cache_no_target,
    ),
    "comment-deferred-object-id-cached-none-target": Case(
        six_comments("body", "content_type"),
        "target",
        content_types="warm",
        prepare=_cache_no_target,
    ),
    "comment-deferred-keys-target-cold": Case(six_comments("body"), "target", content_types="cold"),
    "comment-deferred-peer-object-id-target": Case(
        six_comments("body", "content_type"),
        "target",
        content_types="warm",
        preload="object_id",
        prepare=_clear_peer_content_type,
    ),
}


def _deferred_books() -> Any:
    return Book.objects.only("id", "title").order_by("pk")[:6]


def _untitled_books() -> Any:
    return Book.objects.only("id").order_by("pk")[:6]


def _pizza_restaurants() -> Any:
    return Restaurant.objects.only("serves_pizza").order_by("pk")


def _selecting_books(count: int) -> Callable[[], Any]:
    from tests.support.selecting_models import SelectingBook

    return lambda: SelectingBook.objects.only("id", "title").order_by("pk")[:count]


def _selecting_profiles(count: int) -> Callable[[], Any]:
    from tests.support.selecting_models import SelectingProfile

    return lambda: SelectingProfile.objects.only("id", "bio").order_by("pk")[:count]


def _named_authors() -> Any:
    return Author.objects.only("name").order_by("pk")[:6]


def _bare_zoo() -> Any:
    return FieldZoo.objects.only("char").order_by("pk")


# The FieldZoo columns whose values differ in type per driver, read as deferred fields (the many-path
# reads them as `values_list()` rows, the one-path as a model instance): on the row of extreme
# values, and the nullable ones on the row of zeros and NULLs too.
ZOO_FIELDS = (
    "decimal",
    "json",
    "binary",
    "uuid",
    "datetime",
    "duration",
    "time",
    "floating",
    "boolean",
    "nullable_boolean",
    "date",
    "small",
    "big",
    "ip",
    "nullable_char",
)
ZOO_NULL_FIELDS = ("json", "nullable_boolean", "nullable_char")


CASES: dict[str, Case] = {
    # forward foreign key
    "book-author": Case(lambda: Book.objects.order_by("pk")[:6], "author"),
    "book-author-partly-cached": Case(
        lambda: Book.objects.order_by("pk")[:6],
        "author",
        prepare=lambda books: _assign_author(books, 2),
    ),
    "book-author-cached": Case(
        lambda: Book.objects.select_related("author").order_by("pk")[:3],
        "author",
        parents="raising",
    ),
    "author-null-publisher": Case(
        lambda: Author.objects.order_by("pk")[:6], "publisher", parents="raising"
    ),
    "author-publisher": Case(lambda: Author.objects.order_by("pk")[:6], "publisher", index=1),
    "category-root-parent": Case(
        lambda: Category.objects.order_by("pk"), "parent", parents="raising"
    ),
    "category-child-parent": Case(lambda: Category.objects.order_by("pk"), "parent", index=3),
    "restaurant-inherited-owner": Case(lambda: Restaurant.objects.order_by("pk"), "owner"),
    # the restaurants of a `select_related("restaurant")` level point to their place (`place_ptr`
    # cached), whose owner is cached: `_traverse_ancestors` answers without a query
    "restaurant-owner-on-cached-parent": Case(
        lambda: (
            Place.objects.filter(restaurant__isnull=False)
            .select_related("restaurant", "owner")
            .order_by("pk")
        ),
        "owner",
        parents="raising",
        level="restaurant",
    ),
    "review-book": Case(_dangling_reviews, "book"),
    "review-dangling-book": Case(_dangling_reviews, "book", index=1),
    "review-lone-dangling-book": Case(_lone_dangling_review, "book"),
    "book-author-level": Case(
        lambda: Book.objects.select_related("author").order_by("pk")[:6],
        "publisher",
        level="author",
    ),
    # forward one-to-one
    "profile-author": Case(lambda: AuthorProfile.objects.order_by("pk"), "author"),
    "restaurant-place-ptr": Case(lambda: Restaurant.objects.order_by("pk"), "place_ptr"),
    "restaurant-place-ptr-deferred-parent-field": Case(
        lambda: Restaurant.objects.defer("name").order_by("pk"), "place_ptr"
    ),
    # reverse one-to-one
    "author-profile": Case(lambda: Author.objects.order_by("pk")[:6], "profile"),
    "author-missing-profile": Case(lambda: Author.objects.order_by("pk")[:6], "profile", index=1),
    "place-restaurant": Case(lambda: Place.objects.order_by("pk"), "restaurant", index=1),
    "place-missing-restaurant": Case(lambda: Place.objects.order_by("pk"), "restaurant"),
    "unsaved-author-profile": Case(lambda: [Author(name="new")], "profile", parents="list"),
    # how the parents were loaded: the peers decide the path
    "aget-book-author": Case(lambda: Book.objects.order_by("pk")[:1], "author", parents="get"),
    "unpickled-book-author": Case(
        lambda: Book.objects.order_by("pk")[:6], "author", parents="pickled"
    ),
    "unpickled-restaurant-place-ptr": Case(
        lambda: Restaurant.objects.order_by("pk"), "place_ptr", parents="pickled"
    ),
    "sync-fetch-peers-book-author": Case(
        lambda: Book.objects.order_by("pk")[:6], "author", parents="sync-peers"
    ),
    "sync-fetch-peers-profile-author": Case(
        lambda: AuthorProfile.objects.order_by("pk"), "author", parents="sync-peers"
    ),
    "sync-fetch-peers-author-profile": Case(
        lambda: Author.objects.order_by("pk")[:6], "profile", parents="sync-peers"
    ),
    "sync-fetch-one-book-author": Case(
        lambda: Book.objects.order_by("pk")[:6], "author", parents="sync-one"
    ),
    # deferred fields (Decision 4)
    "book-title": Case(_untitled_books, "title"),
    "book-loaded-title": Case(lambda: Book.objects.order_by("pk")[:3], "title"),
    "book-author-id": Case(_deferred_books, "author_id"),
    "book-author-id-cached-author": Case(
        _deferred_books, "author_id", prepare=lambda books: _cache_author(books, 0)
    ),
    "unsaved-book-title": Case(_untitled_books, "title", prepare=lambda books: _unsave(books, 0)),
    # an unsaved peer is left out of the many-path's id list (and stays deferred)
    "unsaved-peer-book-title": Case(
        _untitled_books, "title", prepare=lambda books: _unsave(books, 1)
    ),
    "vanished-book-title": Case(_untitled_books, "title", prepare=lambda books: _vanish(books, 0)),
    "vanished-peer-book-title": Case(
        _untitled_books, "title", prepare=lambda books: _vanish(books, 1)
    ),
    # MTI: `id` comes from the parent link without a query; `owner_id` from the parent's table
    "restaurant-parent-chain-id": Case(_pizza_restaurants, "id"),
    "restaurant-inherited-owner-id": Case(_pizza_restaurants, "owner_id"),
    "edition-released": Case(
        lambda: BookEdition.objects.only("isbn").order_by("pk")[:6], "released"
    ),
    **{
        f"zoo-{name}": Case(_bare_zoo, name, index=1)  # the row of extreme values
        for name in ZOO_FIELDS
    },
    **{f"zoo-null-{name}": Case(_bare_zoo, name) for name in ZOO_NULL_FIELDS},
    # a batch size smaller than the peers (backends that limit query parameters): one statement per
    # batch on the many-path
    "batched-book-title": Case(_untitled_books, "title", batch_size=2),
    # nested attname loads (Decision 2): the key a relation reads is loaded first
    "book-deferred-author-id-author": Case(_deferred_books, "author"),
    "book-deferred-author-id-vanished-author": Case(
        _deferred_books, "author", prepare=lambda books: _vanish(books, 0)
    ),
    "book-deferred-author-id-vanished-peer-author": Case(
        _deferred_books, "author", prepare=lambda books: _vanish(books, 1)
    ),
    "book-partly-deferred-author-id-author": Case(_deferred_books, "author", preload="author_id"),
    "author-deferred-email-passport": Case(_named_authors, "passport"),
    "author-deferred-email-missing-passport": Case(_named_authors, "passport", index=1),
    "author-deferred-email-later-passport": Case(_named_authors, "passport", index=2),
    "review-deferred-book-id-dangling-book": Case(
        lambda: Review.objects.only("rating").order_by("pk"), "book", index=1
    ),
    "restaurant-deferred-owner-id-owner": Case(_pizza_restaurants, "owner"),
    # the loaded key is null: no relation query after the key's
    "restaurant-deferred-owner-id-null-owner": Case(_pizza_restaurants, "owner", index=1),
    # the key's write-back copies the relation a `select_related` base manager cached on
    # `refresh_from_db`'s instance; Django's `__get__` still runs the relation's own query (one
    # live peer, or `FETCH_ONE`) and caches its object
    "selecting-book-deferred-author-id-author": Case(_selecting_books(6), "author"),
    "lone-selecting-book-deferred-author-id-author": Case(_selecting_books(1), "author"),
    "selecting-profile-deferred-author-id-author": Case(
        _selecting_profiles(6), "author", back_pointers=True
    ),
    "lone-selecting-profile-deferred-author-id-author": Case(
        _selecting_profiles(1), "author", back_pointers=True
    ),
    # the parent's pk (`id`) is deferred, but the reverse one-to-one reads `instance.pk` (the loaded
    # `place_ptr_id`), and the filter reads `id` through the parent chain: no key load
    "restaurant-deferred-parent-id-restaurant": Case(_pizza_restaurants, "restaurant"),
    **GENERIC_CASES,
}

_NO_QUERY_IN_BOTH_MODES = (
    "author-null-publisher",
    "book-author-cached",
    "book-loaded-title",
    "restaurant-parent-chain-id",
    "unsaved-book-title",
    "category-root-parent",
    "restaurant-owner-on-cached-parent",
    "unpickled-restaurant-place-ptr",
    "unsaved-author-profile",
)
CASE_NAMES = [pytest.param(name, id=name) for name in CASES]
GENERIC_CASE_NAMES = [pytest.param(name, id=name) for name in GENERIC_CASES]
MODES = ("peers", "one")

# (case, mode) pairs Django answers without a query: a cached relation, a null key, an ancestor's
# cache, an unsaved parent, and the MTI parent `FETCH_ONE` builds from the child's columns (a
# loaded or unpickled restaurant; the unpickled one has no peers in either mode).
_GENERIC_STATEMENTS = {
    # (peers, one): one query per content type of the six comments, plus one per ContentType row a
    # cold cache misses, plus the nested key loads
    "comment-target": (2, 1),
    "comment-author-target": (2, 1),
    "comment-target-cold": (4, 2),
    "comment-missing-target": (2, 1),
    "comment-null-content-type": (4, 0),  # the peers' targets under FETCH_PEERS
    "comment-null-object-id": (4, 2),
    "comment-only-of-its-type-null-object-id": (3, 2),
    "comment-missing-content-type": (1, 1),
    "comment-cached-target": (0, 0),
    "comment-cached-target-cold": (1, 1),  # the match check's lookup
    "comment-stale-target": (2, 1),
    "comment-stale-target-cold": (4, 2),
    "comment-cached-none-target": (0, 0),
    "unpickled-comment-target-cold": (2, 2),
    "sync-fetch-one-comment-target": (1, 1),
    "sync-fetch-peers-comment-target": (2, 1),
    "unsaved-comment-target": (0, 0),
    "comment-deferred-object-id-target": (3, 2),
    "comment-deferred-content-type-target": (3, 2),
    # Django reads the keys before the relation cache
    "comment-deferred-content-type-cached-none-target": (1, 1),
    "comment-deferred-object-id-cached-none-target": (1, 1),
    "comment-deferred-keys-target-cold": (6, 4),
    "comment-deferred-peer-object-id-target": (3, 1),
}
_NO_QUERY = frozenset(
    {(name, mode) for name in _NO_QUERY_IN_BOTH_MODES for mode in MODES}
    | {("restaurant-place-ptr", "one")}
)
# Two statements: the nested load of the key, then the relation (or, for a vanished peer under
# `FETCH_PEERS`, the second load of its key, whose `DoesNotExist` ends the read).
_TWO_STATEMENTS = frozenset(
    {
        (name, mode)
        for name in (
            "book-deferred-author-id-author",
            "author-deferred-email-passport",
            "author-deferred-email-missing-passport",
            "author-deferred-email-later-passport",
            "review-deferred-book-id-dangling-book",
            "restaurant-deferred-owner-id-owner",
            "selecting-book-deferred-author-id-author",
            "lone-selecting-book-deferred-author-id-author",
            "selecting-profile-deferred-author-id-author",
            "lone-selecting-profile-deferred-author-id-author",
        )
        for mode in MODES
    }
    | {(name, mode) for name in ("book-deferred-author-id-vanished-peer-author",) for mode in MODES}
    | {("book-partly-deferred-author-id-author", "peers")}
)
# Three statements: six peers in batches of two.
_THREE_STATEMENTS = frozenset({("batched-book-title", "peers")})
# Statements Django runs for each (case, mode): none for the pairs above, two for the nested loads,
# one query otherwise, so a run where both sides queried nothing cannot pass as equal.
EXPECTED_STATEMENTS = {
    (name, mode): (
        0
        if (name, mode) in _NO_QUERY
        else 2
        if (name, mode) in _TWO_STATEMENTS
        else 3
        if (name, mode) in _THREE_STATEMENTS
        else 1
    )
    for name in CASES
    for mode in MODES
} | {
    (name, mode): count
    for name, counts in _GENERIC_STATEMENTS.items()
    for mode, count in zip(MODES, counts, strict=True)
}


# -- outcome and state ------------------------------------------------------------------------


def _loaded(obj: Any, *, django: bool) -> tuple[str, int]:
    """The mode of a cached related object and the length of its peers list. On Django's side the
    mode is named as `afetch()` must load it (Decision 3: `FETCH_RAISE_PEERS`); ours is kept as is,
    so a load in another mode differs."""
    mode = type(obj._state.fetch_mode).__name__
    return ("FetchRaisePeers" if django and mode in _LOADED_MODES else mode), len(obj._state.peers)


def _related(objects: list[Any]) -> list[tuple[int, str, Any]]:
    return [
        (index, name, related)
        for index, obj in enumerate(objects)
        for name, related in sorted(obj._state.fields_cache.items())
        if related is not None
    ]


def _sharing(objects: list[Any]) -> tuple[tuple[int, str, int], ...]:
    """For each cached related object, the first object index that holds the very same one."""
    first: dict[int, int] = {}
    return tuple(
        (index, name, first.setdefault(id(related), index))
        for index, name, related in _related(objects)
    )


def _peers_groups(objects: list[Any]) -> tuple[tuple[int, str, int], ...]:
    """For each cached related object, the first object index whose related object shares its
    peers list (the objects one query loaded are peers of each other)."""
    first: dict[int, int] = {}
    return tuple(
        (index, name, first.setdefault(id(related._state.peers), index))
        for index, name, related in _related(objects)
        if related._state.peers
    )


def state_of(objects: list[Any], *, django: bool) -> tuple[Any, ...]:
    return (
        tuple(
            (
                snapshot(obj),
                getattr(obj, "_prefetched_objects_cache", None),
                tuple(
                    (name, None if related is None else _loaded(related, django=django))
                    for name, related in sorted(obj._state.fields_cache.items())
                ),
            )
            for obj in objects
        ),
        _sharing(objects),
        _peers_groups(objects),
    )


def outcome_of(value: Any) -> tuple[Any, ...]:
    if value is None:
        return ("value", None)
    if isinstance(value, Model):
        return ("value", type(value).__qualname__, snapshot(value))
    return ("value", snapshot_value(value))  # a field value, with its type


def with_back_pointers(case: Case, outcome: tuple[Any, ...], value: Any, target: Any) -> Any:
    """``outcome`` plus, for a case that compares them, the relation caches of the loaded ``value``
    that hold ``target`` itself."""
    if not case.back_pointers or not isinstance(value, Model):
        return outcome
    held = sorted(name for name, obj in value._state.fields_cache.items() if obj is target)
    return (*outcome, ("holds the target as", tuple(held)))


def error_of(exc: BaseException) -> tuple[str, str, str]:
    return ("error", type(exc).__qualname__, str(exc))


@dataclass(frozen=True)
class Side:
    outcome: Any
    state: Any
    statements: Statements
    queries: Counts  # per alias, around the read only (`tests.support.capture.counts`)
    content_types: tuple[str, ...] = ()  # the ContentType cache keys after the read


@dataclass(frozen=True)
class Differential:
    django: Side
    afetch: Side


# -- statements -------------------------------------------------------------------------------


def typed_params(params: Any) -> tuple[Any, ...]:
    """The parameters with their type names (``1``, ``1.0`` and ``Decimal(1)`` compare equal)."""
    return tuple((type(param).__name__, param) for param in params or ())


@contextlib.contextmanager
def sync_statements() -> Generator[Statements]:
    log: Statements = []

    def record(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        log.append((sql, typed_params(params)))
        return execute(sql, params, many, context)

    with connections[ALIAS].execute_wrapper(record):
        yield log


@contextlib.contextmanager
def async_statements() -> Generator[Statements]:
    import asyncopation

    log: Statements = []

    def record(event: Any) -> None:
        if event.name == "query_finished":
            log.append((event.sql, typed_params(event.params)))

    with asyncopation.observe(record, params=True):
        yield log


# -- the two sides ----------------------------------------------------------------------------


def _level(case: Case, parents: list[Any]) -> list[Any]:
    """The objects the target is read from: the parents, or their objects on ``case.level``."""
    if case.level is None:
        return parents
    return [getattr(parent, case.level) for parent in parents]


def _django_parents(case: Case, mode: Any) -> list[Any]:
    if case.parents == "list":
        return case.build()
    if case.parents == "get":
        return [case.build().fetch_mode(mode).get()]
    if case.parents == "sync-one":
        # No peers, as on our side: loaded in FETCH_ONE, then read in the compared mode.
        parents = list(case.build().fetch_mode(FETCH_ONE))
        for parent in parents:
            parent._state.fetch_mode = mode
        return parents
    parents = list(case.build().fetch_mode(mode))
    if case.parents == "pickled":
        return [pickle.loads(pickle.dumps(parents[0]))]
    return parents


def _django_preload(case: Case, objects: list[Any]) -> None:
    """The preload read in ``FETCH_ONE``: the target only."""
    if case.preload is None:
        return
    target = objects[case.index]
    mode = target._state.fetch_mode
    target._state.fetch_mode = FETCH_ONE
    try:
        getattr(target, case.preload)
    finally:
        target._state.fetch_mode = mode


@contextlib.asynccontextmanager
async def _content_types(case: Case) -> AsyncGenerator[None]:
    """The ContentType cache ``case`` reads with, isolated from the process's."""
    if case.content_types is None:
        yield
        return
    with isolated_content_type_cache():
        if case.content_types == "warm":
            await warm_content_type_cache()
        yield


def content_type_keys() -> tuple[str, ...]:
    """The natural keys and ids the ContentType cache holds for the alias."""
    from django.contrib.contenttypes.models import ContentType

    return tuple(sorted(map(str, ContentType.objects._cache.get(ALIAS, {}))))  # ty: ignore[missing-attribute] - missing from django-types


def _batch_size(case: Case, *, django: bool) -> contextlib.AbstractContextManager[Any]:
    """``bulk_batch_size`` answering ``case.batch_size`` on one side, or nothing changed."""
    if case.batch_size is None:
        return contextlib.nullcontext()
    size = case.batch_size
    if django:
        return mock.patch.object(connections[ALIAS].ops, "bulk_batch_size", return_value=size)
    from asyncopation._django import query as dq

    return mock.patch.object(dq, "bulk_batch_size", return_value=size)


def _django_side(case: Case, mode: Any) -> Side:
    parents = _django_parents(case, mode)
    objects = _level(case, parents)
    if case.prepare is not None:
        case.prepare(objects)
    _django_preload(case, objects)
    with _batch_size(case, django=True), SyncCounter() as counter, sync_statements() as log:
        try:
            value = getattr(objects[case.index], case.name)
            outcome = with_back_pointers(case, outcome_of(value), value, objects[case.index])
        except Exception as exc:
            outcome = error_of(exc)
    state = state_of(objects, django=True)
    return Side(outcome, state, log, counter.counts, content_type_keys())


async def _our_parents(case: Case) -> list[Any]:
    from asyncopation import aq

    if case.parents == "list":
        return case.build()
    if case.parents == "get":
        return [await aq(case.build()).aget()]
    if case.parents == "sync-peers":
        return await in_sync(lambda: list(case.build().fetch_mode(FETCH_PEERS)))
    if case.parents == "sync-one":
        return await in_sync(lambda: list(case.build().fetch_mode(FETCH_ONE)))
    if case.parents == "raising":
        return await in_sync(lambda: list(case.build().fetch_mode(FETCH_RAISE_PEERS)))
    parents = await aq(case.build()).alist()
    if case.parents == "pickled":
        return [pickle.loads(pickle.dumps(parents[0]))]
    return parents


async def _afetch_side(case: Case, mode: Any) -> Side:
    from asyncopation import AFETCH_ONE, afetch

    parents = await _our_parents(case)
    objects = _level(case, parents)
    if case.prepare is not None:
        case.prepare(objects)
    if case.preload is not None:
        await afetch(objects[case.index], case.preload, mode=AFETCH_ONE)
    with _batch_size(case, django=False), AsyncCounter() as counter, async_statements() as log:
        try:
            value = await afetch(objects[case.index], case.name, mode=mode)
            outcome = with_back_pointers(case, outcome_of(value), value, objects[case.index])
        except Exception as exc:
            outcome = error_of(exc)
    state = state_of(objects, django=False)
    return Side(outcome, state, log, counter.counts, content_type_keys())


async def afetch_differential(name: str, mode: str) -> Differential:
    """Case ``name`` read by Django (in ``DJANGO_MODES[mode]``) and by ``afetch()`` (``mode``:
    ``"peers"`` or ``"one"``)."""
    from asyncopation import AFETCH_ONE, AFETCH_PEERS

    case = CASES[name]
    async with _content_types(case):
        django = await in_sync(lambda: _django_side(case, DJANGO_MODES[mode]))
    async with _content_types(case):
        ours = await _afetch_side(case, {"peers": AFETCH_PEERS, "one": AFETCH_ONE}[mode])
    return Differential(django, ours)


async def django_read(name: str, mode: Any) -> Side:
    """Case ``name`` read by Django in ``mode`` (for the `FETCH_ONE_TRACKING` self-check)."""
    async with _content_types(CASES[name]):
        return await in_sync(lambda: _django_side(CASES[name], mode))


def without_peers(side: Side) -> tuple[Any, Any, Statements, Counts]:
    """``side`` with the peers lengths and groups left out (`FETCH_ONE` builds none)."""
    per_object, sharing, _groups = side.state
    stripped = tuple(
        (
            snap,
            prepared,
            tuple((name, None if loaded is None else loaded[0]) for name, loaded in cached),
        )
        for snap, prepared, cached in per_object
    )
    return side.outcome, (stripped, sharing), side.statements, side.queries


# -- afetch() over the peers of a `from_db()` override without `fetch_mode` (ADR-0006 #85) -----


@dataclass(frozen=True)
class LegacyLoad:
    statements: int
    keys_match: bool  # every parent caches the object its key names (None for a null key)
    loaded: tuple[tuple[str, int], ...]  # (mode, peers length) of each distinct loaded object
    distinct: int  # how many distinct objects were loaded
    one_peers_list: bool  # the loaded objects share one peers list

    @property
    def modes(self) -> frozenset[str]:
        return frozenset(mode for mode, _ in self.loaded)

    @property
    def peers_lengths(self) -> frozenset[int]:
        return frozenset(length for _, length in self.loaded)


def _legacy_load(parents: list[Any], name: str, statements: Statements) -> LegacyLoad:
    field_ = type(parents[0])._meta.get_field(name)
    related = [parent._state.fields_cache.get(name, "<missing>") for parent in parents]
    keys = [getattr(parent, field_.attname) for parent in parents]
    distinct = list({id(obj): obj for obj in related if isinstance(obj, Model)}.values())
    return LegacyLoad(
        statements=len(statements),
        keys_match=[getattr(obj, "pk", obj) for obj in related] == keys,
        loaded=tuple(
            (type(obj._state.fetch_mode).__name__, len(obj._state.peers)) for obj in distinct
        ),
        one_peers_list=len({id(obj._state.peers) for obj in distinct}) == 1,
        distinct=len(distinct),
    )


async def afetch_over_legacy_peers(build: Callable[[], Any], name: str) -> LegacyLoad:
    """``afetch(parents[1], name)`` of parents ``aq(build()).alist()`` loaded (the second: the
    first seeded author has no publisher), with the deprecation warnings of the legacy `from_db()`
    recorded (not raised)."""
    from asyncopation import afetch, aq
    from tests.support.deprecations import evaluation_recording

    async def load() -> tuple[list[Any], Statements]:
        parents = await aq(build()).alist()
        with async_statements() as log:
            await afetch(parents[1], name)
        return parents, log

    (parents, log), _caught = await evaluation_recording(load)
    return _legacy_load(parents, name, log)


# -- self-test material (tests/unit/support/test_afetch_differential.py) ----------------------


def _book(pk: int, author: Any = "<missing>") -> Any:
    book = Book(pk=pk, title=f"book-{pk}", author_id=10)
    book._state.adding = False
    if author != "<missing>":
        Book.author.field.set_cached_value(book, author)  # ty: ignore[missing-attribute]
    return book


def _author(pk: int, mode: Any = FETCH_RAISE_PEERS) -> Any:
    author = Author(pk=pk, name=f"author-{pk}", email=f"{pk}@example.com")
    author._state.fetch_mode = mode  # ty: ignore[missing-attribute]
    return author


def _share(objects: list[Any]) -> list[Any]:
    import weakref

    peers = [weakref.ref(obj) for obj in objects]
    for obj in objects:
        obj._state.peers = peers
    return objects


def state_samples() -> dict[str, list[Any]]:
    """Pairs of situations ``state_of`` must tell apart, built in memory (no database)."""
    shared = _share([_author(10), _author(11)])
    alone = [_share([_author(10)])[0], _share([_author(11)])[0]]
    return {
        "not-loaded": [_book(1)],
        "loaded-as-none": [_book(1, None)],
        "fetch-raise-peers": [_book(1, _author(10))],
        "fetch-peers": [_book(1, _author(10, FETCH_PEERS))],
        "one-shared-peers-list": [_book(1, shared[0]), _book(2, shared[1])],
        "a-peers-list-each": [_book(1, alone[0]), _book(2, alone[1])],
        "unprepared": [_book(1)],
        "prepared": [_prepared(_book(1))],
        "fetch-raise": [_book(1, _author(10, FETCH_RAISE))],
    }


def _prepared(book: Any) -> Any:
    book._prefetched_objects_cache = {}
    return book
