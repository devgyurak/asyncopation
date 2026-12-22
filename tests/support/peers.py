"""Peers lists of `alist()` results under `FETCH_RAISE_PEERS` (ADR-0010 Decision 1).

Django builds them (``ModelIterable`` for the rows, one ``RelatedPopulator`` per ``select_related``
level); the shapes are compared with the sync ORM's ``FETCH_PEERS``, which builds them the same way.
"""

from __future__ import annotations

import operator
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from django.core.exceptions import FieldFetchBlocked  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models import FETCH_PEERS  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation._django import query as dq
from harness.catalog.models import Author, AuthorProfile, Book, Comment, Restaurant
from tests.support.alist_probe import recorded_statements
from tests.support.capture.counts import Counts, counted_async, counted_sync
from tests.support.connect_counter import count_sync_connection_attempts
from tests.support.seeded import in_sync

type Build = Callable[[], Any]


@dataclass(frozen=True)
class PeersLevel:
    """The peers of the objects at one ``select_related`` level (``None`` objects left out)."""

    lists: int  # distinct peers lists among the level's objects
    size: int  # length of the first list (0 without any)
    members_are_the_objects: bool  # the lists hold exactly these objects, in row order


def peers_level(objects: list[Any]) -> PeersLevel:
    present = [obj for obj in objects if obj is not None]
    lists = {id(obj._state.peers): obj._state.peers for obj in present}
    first = next(iter(lists.values()), [])
    members = [ref() for peers in lists.values() for ref in peers]
    same = len(members) == len(present) and all(map(operator.is_, members, present))
    return PeersLevel(lists=len(lists), size=len(first), members_are_the_objects=same)


def _levels(rows: list[Any], paths: tuple[str, ...]) -> tuple[PeersLevel, ...]:
    getters = [operator.attrgetter(path) if path else (lambda row: row) for path in paths]
    # A nullable relation loaded by `select_related` is cached as `None`: the getter returns it.
    return tuple(peers_level([get(row) for row in rows]) for get in getters)


def _sharing(objects: list[Any], peers: list[Any]) -> list[Any]:
    """``objects``, each given the same ``peers`` list of weakrefs."""
    for obj in objects:
        dq.set_peers(obj, peers)
    return objects


def _dead_ref() -> weakref.ref[Any]:
    return weakref.ref(Book(pk=99))  # the Book is collected on return (CPython refcounting)


def _shared() -> list[Any]:
    books = [Book(pk=1), Book(pk=2), Book(pk=3)]
    return _sharing(books, [weakref.ref(book) for book in books])


def _two_lists() -> list[Any]:
    first, second = Book(pk=1), Book(pk=2)
    return _sharing([first], [weakref.ref(first)]) + _sharing([second], [weakref.ref(second)])


def _wrong_order() -> list[Any]:
    books = [Book(pk=1), Book(pk=2)]
    return _sharing(books, [weakref.ref(book) for book in reversed(books)])


def _with_a_dead_ref() -> list[Any]:
    books = [Book(pk=1), Book(pk=2)]
    return _sharing(books, [weakref.ref(book) for book in books] + [_dead_ref()])


# (objects of one level, the PeersLevel `peers_level` reports for them). A dead weakref and a live
# one to an object outside the level are reported alike: the list then does not hold exactly the
# level's objects.
LEVEL_SHAPES = [
    pytest.param(_shared, PeersLevel(1, 3, True), id="one-shared-list"),
    pytest.param(_two_lists, PeersLevel(2, 1, True), id="two-lists"),
    pytest.param(_wrong_order, PeersLevel(1, 2, False), id="wrong-order"),
    pytest.param(_with_a_dead_ref, PeersLevel(1, 3, False), id="dead-weakref"),
    pytest.param(lambda: [None, None], PeersLevel(0, 0, True), id="all-none"),
]


def shared_levels(levels: tuple[PeersLevel, ...]) -> tuple[PeersLevel, ...]:
    """``levels`` as they are when each level shares exactly one list of its own objects."""
    return tuple(
        PeersLevel(lists=1, size=level.size, members_are_the_objects=True) for level in levels
    )


@dataclass(frozen=True)
class PeersRun:
    """The peers of each inspected level and the query counts of the evaluation (#9)."""

    levels: tuple[PeersLevel, ...]
    queries: Counts


async def alist_peers(build: Build, paths: tuple[str, ...]) -> PeersRun:
    """The peers of each level of ``paths`` (``""`` = the rows) after ``aq(build()).alist()``."""
    from asyncopation import aq

    rows, queries = await counted_async(lambda: aq(build()).alist())
    return PeersRun(_levels(rows, paths), queries)


async def sync_fetch_peers(build: Build, paths: tuple[str, ...]) -> PeersRun:
    """The same for the sync ORM evaluating ``build()`` in ``FETCH_PEERS``."""

    def run() -> PeersRun:
        rows, queries = counted_sync(lambda: list(build().fetch_mode(FETCH_PEERS)))
        return PeersRun(_levels(rows, paths), queries)

    return await in_sync(run)


# (build, select_related paths to inspect): every level of a `select_related` chain.
PEERS_CASES = [
    pytest.param(lambda: Book.objects.order_by("pk"), ("",), id="rows"),
    pytest.param(
        lambda: Book.objects.select_related("author").order_by("pk"),
        ("", "author"),
        id="select-related",
    ),
    pytest.param(
        lambda: Book.objects.select_related("author__publisher").order_by("pk"),
        ("", "author", "author.publisher"),
        id="select-related-two-levels",
    ),
]


@dataclass(frozen=True)
class BlockedAccess:
    error: str  # exception type name, "" when nothing was raised
    notes: int
    statements: int  # async driver statements during the access
    sync_connections: int  # attempts to open Django's sync connection during the access


def _blocked_access(instance: Any, name: str) -> BlockedAccess:
    with recorded_statements() as log, count_sync_connection_attempts() as counter:
        try:
            getattr(instance, name)
        except FieldFetchBlocked as error:
            caught: BaseException | None = error
        else:
            caught = None
    return BlockedAccess(
        error=type(caught).__name__ if caught is not None else "",
        notes=len(getattr(caught, "__notes__", [])),
        statements=len(log),
        sync_connections=counter.count,
    )


async def access_after_alist(build: Build, name: str) -> BlockedAccess:
    """Read ``name`` on the first instance ``aq(build()).alist()`` returns."""
    from asyncopation import aq

    rows = await aq(build()).alist()
    return _blocked_access(rows[0], name)


# (build, attribute needing a fetch): one per Django fetcher, an MTI parent link and deferred fields.
UNLOADED_ACCESSES = [
    pytest.param(lambda: Book.objects.order_by("pk"), "author", id="forward-fk"),
    pytest.param(lambda: AuthorProfile.objects.order_by("pk"), "author", id="forward-one-to-one"),
    pytest.param(lambda: Restaurant.objects.order_by("pk"), "place_ptr", id="mti-parent-link"),
    pytest.param(
        lambda: Author.objects.filter(profile__isnull=False).order_by("pk"),
        "profile",
        id="reverse-one-to-one",
    ),
    pytest.param(lambda: Comment.objects.order_by("pk"), "target", id="generic-foreign-key"),
    pytest.param(lambda: Book.objects.only("pk").order_by("pk"), "title", id="deferred-field"),
    pytest.param(
        lambda: Book.objects.only("pk").order_by("pk"), "author_id", id="deferred-fk-attname"
    ),
    pytest.param(
        lambda: Restaurant.objects.only("serves_pizza").order_by("pk"),
        "name",
        id="deferred-parent-field",
    ),
]
