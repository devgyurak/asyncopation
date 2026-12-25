"""``prefetch_related`` against the sync ORM (#17): the same QuerySet evaluated by Django and by
``aq(qs).alist()``, compared by the deep snapshot of the rows (relation caches, prefetched lists and
``to_attr`` values included), the error, and the statements (SQL and parameters, in order).

Every case starts from a cold ContentType cache, so the statements a generic relation needs count.
"""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

import pytest
from django.contrib.contenttypes.models import ContentType
from django.contrib.contenttypes.prefetch import GenericPrefetch  # ty: ignore[import-not-found] - missing from django-types
from django.db.models import (
    FETCH_PEERS,  # ty: ignore[missing-module-member] - missing from django-types
    Count,
    F,
    Model,
    Prefetch,
    Q,
    prefetch_related_objects,
)
from hypothesis import strategies as st

from asyncopation import afetch, aprefetch_related_objects, aq, async_atomic
from harness.catalog.models import (
    Author,
    AuthorProfile,
    Book,
    BookEdition,
    Category,
    Comment,
    Place,
    Restaurant,
    Review,
    Tag,
)
from tests.support.prefetch_trio import _async_statements, _sync_statements
from tests.support.prefetching_models import (
    ShelvedAuthor,
    ShelvedBook,
    ShelvedProfile,
    SigningAuthor,
)
from tests.support.related_managers import isolated_content_type_cache
from tests.support.seeded import in_sync
from tests.support.snapshot import snapshot_row

type Build = Callable[[], Any]


def authors(*lookups: Any) -> Any:
    return Author.objects.order_by("pk").prefetch_related(*lookups)[:6]


def _books(*lookups: Any) -> Any:
    return Book.objects.order_by("pk").prefetch_related(*lookups)[:8]


# name -> (QuerySet, statements Django runs: the main query, one per level, ContentType lookups)
CASES: dict[str, tuple[Build, int]] = {
    # string lookups, one level
    "forward-fk": (lambda: _books("author"), 2),
    "forward-o2o": (lambda: Restaurant.objects.order_by("pk").prefetch_related("place_ptr"), 2),
    "reverse-o2o": (lambda: authors("profile"), 2),
    "reverse-fk": (lambda: authors("books"), 2),
    "reverse-fk-all-rows": (lambda: Author.objects.prefetch_related("books"), 2),
    "reverse-fk-composite-pk": (lambda: _books("editions"), 2),
    "composite-pk-parent": (
        lambda: BookEdition.objects.order_by("pk").prefetch_related("book")[:6],
        2,
    ),
    "reverse-fk-self": (lambda: Category.objects.order_by("pk").prefetch_related("children"), 2),
    "reverse-fk-of-a-parent-model": (
        lambda: Author.objects.order_by("pk").prefetch_related("places"),
        2,
    ),
    "m2m-forward": (lambda: _books("tags"), 2),
    "m2m-reverse": (lambda: Tag.objects.order_by("pk").prefetch_related("books")[:4], 2),
    "generic-relation": (lambda: _books("comments"), 3),
    "generic-fk": (lambda: Comment.objects.order_by("pk").prefetch_related("target"), 5),
    "nothing-related": (lambda: Tag.objects.filter(name="none").prefetch_related("books"), 1),
    "dangling-forward": (lambda: Review.objects.order_by("pk").prefetch_related("book"), 2),
    # nested lookups and several of them
    "nested": (lambda: authors("books__tags"), 3),
    "nested-forward": (lambda: _books("author__publisher"), 3),
    "nested-back-to-the-start": (lambda: authors("books__author__books"), 2),
    "nested-through-m2m": (lambda: _books("tags__books__author"), 4),
    "nested-self": (
        lambda: Category.objects.order_by("pk").prefetch_related("children__children__parent"),
        3,
    ),
    "nested-through-generic-fk": (
        lambda: (
            Comment.objects.filter(content_type__model="book")
            .order_by("pk")
            .prefetch_related("target__author")
        ),
        4,
    ),
    "nested-generic-relation": (lambda: authors("books__comments"), 4),
    "shared-prefix": (lambda: authors("books__tags", "books__orders", "books"), 4),
    "several": (lambda: authors("books", "profile", "publisher", "places"), 5),
    "after-select-related": (
        lambda: (
            Book.objects.select_related("author")
            .order_by("pk")
            .prefetch_related("author__books")[:6]
        ),
        2,
    ),
    "after-select-related-null": (
        lambda: (
            Author.objects.select_related("publisher")
            .order_by("pk")
            .prefetch_related("publisher__authors")
        ),
        2,
    ),
    "nested-through-missing-o2o": (
        lambda: Place.objects.order_by("pk").prefetch_related("restaurant__owner"),
        3,
    ),
    "with-annotations": (
        lambda: (
            Author.objects.annotate(n=Count("books"))
            .filter(n__gt=0)
            .order_by("pk")
            .prefetch_related("books")[:5]
        ),
        2,
    ),
    "cleared": (lambda: authors("books").prefetch_related(None), 1),
    # Prefetch objects
    "prefetch-queryset": (
        lambda: authors(Prefetch("books", Book.objects.filter(published=True).order_by("-pk"))),
        2,
    ),
    "prefetch-to-attr": (
        lambda: authors(Prefetch("books", Book.objects.order_by("title"), to_attr="shelf")),
        2,
    ),
    "prefetch-to-attr-without-queryset": (lambda: authors(Prefetch("books", to_attr="shelf")), 2),
    "prefetch-to-attr-m2m": (lambda: _books(Prefetch("tags", to_attr="labels")), 2),
    "prefetch-to-attr-forward": (lambda: _books(Prefetch("author", to_attr="writer")), 2),
    "prefetch-to-attr-reverse-o2o": (lambda: authors(Prefetch("profile", to_attr="bio_page")), 2),
    "prefetch-to-attr-generic": (lambda: _books(Prefetch("comments", to_attr="notes")), 3),
    "prefetch-twice-to-different-attrs": (
        lambda: authors(
            Prefetch("books", Book.objects.filter(published=True), to_attr="out"),
            Prefetch("books", Book.objects.filter(published=False), to_attr="drafts"),
        ),
        3,
    ),
    "prefetch-nested-to-attr": (
        lambda: authors(Prefetch("books", to_attr="shelf"), "shelf__tags"),
        3,
    ),
    "prefetch-leaf-queryset": (
        lambda: authors(Prefetch("books__tags", Tag.objects.order_by("-name"))),
        3,
    ),
    "prefetch-with-its-own-lookups": (
        lambda: authors(Prefetch("books", Book.objects.prefetch_related("tags", "orders"))),
        4,
    ),
    "prefetch-select-related": (
        lambda: authors(Prefetch("books", Book.objects.select_related("author__publisher"))),
        2,
    ),
    "prefetch-annotated": (
        lambda: authors(Prefetch("books", Book.objects.annotate(double=F("pages") * 2))),
        2,
    ),
    "prefetch-only": (lambda: authors(Prefetch("books", Book.objects.only("author", "title"))), 2),
    "prefetch-none": (lambda: authors(Prefetch("books", Book.objects.none())), 1),
    "prefetch-forward-queryset": (
        lambda: _books(Prefetch("author", Author.objects.filter(name__contains="1"))),
        2,
    ),
    "prefetch-m2m-queryset": (
        lambda: _books(Prefetch("tags", Tag.objects.exclude(Q(name__contains="1")).order_by("pk"))),
        2,
    ),
    "prefetch-generic-relation-queryset": (
        lambda: _books(Prefetch("comments", Comment.objects.order_by("-pk"))),
        3,
    ),
    "prefetch-sliced-reverse": (
        lambda: authors(
            Prefetch("books", Book.objects.order_by("-pages", "pk")[:2], to_attr="top")
        ),
        2,
    ),
    "prefetch-sliced-offset": (
        lambda: authors(Prefetch("books", Book.objects.order_by("pk")[1:3], to_attr="shelf")),
        2,
    ),
    "prefetch-sliced-m2m": (
        lambda: _books(Prefetch("tags", Tag.objects.order_by("name")[:1], to_attr="first")),
        2,
    ),
    "prefetch-sliced-by-json": (
        lambda: authors(
            Prefetch("books", Book.objects.order_by("metadata__edition", "pk")[:2], to_attr="top")
        ),
        2,
    ),
    "generic-prefetch": (
        lambda: Comment.objects.order_by("pk").prefetch_related(
            GenericPrefetch(
                "target",
                [Book.objects.select_related("author"), Author.objects.only("name")],
            )
        ),
        5,
    ),
    "generic-prefetch-one-type-to-attr": (
        lambda: Comment.objects.order_by("pk").prefetch_related(
            GenericPrefetch("target", [Book.objects.prefetch_related("tags")], to_attr="on")
        ),
        6,
    ),
    # rows that are no model instances: the lookups do nothing, as in Django
    "values": (lambda: Author.objects.order_by("pk").prefetch_related("books").values("pk"), 1),
    "values-list-flat": (
        lambda: (
            Author.objects.order_by("pk").prefetch_related("books").values_list("pk", flat=True)
        ),
        1,
    ),
    # the lookups the related objects' base manager adds (and follows once, not forever)
    "lookups-of-the-base-manager": (
        lambda: ShelvedBook.objects.order_by("pk").prefetch_related("author")[:6],
        3,
    ),
    "lookups-of-the-base-manager-below": (
        lambda: ShelvedProfile.objects.order_by("pk").prefetch_related("author__books__author")[:4],
        3,
    ),
    # Django evaluates the QuerySet of a reverse foreign key and of a one-to-one before it sets the
    # back pointers, so the QuerySet's own lookups run first and load objects of their own
    "back-through-a-reverse-fk": (
        lambda: authors(Prefetch("books", Book.objects.prefetch_related("author"))),
        3,
    ),
    "back-to-a-parent-with-deferred-fields": (
        lambda: authors(Prefetch("books", Book.objects.prefetch_related("author"))).only("name"),
        3,
    ),
    "back-to-an-annotated-parent": (
        lambda: (
            Author.objects.annotate(n=Count("books"))
            .order_by("pk")
            .prefetch_related(Prefetch("books", Book.objects.prefetch_related("author")))[:6]
        ),
        3,
    ),
    "back-and-on": (
        lambda: authors(Prefetch("books", Book.objects.prefetch_related("author__publisher"))),
        4,
    ),
    "back-by-the-default-manager": (
        lambda: SigningAuthor.objects.only("name").order_by("pk").prefetch_related("books")[:4],
        3,
    ),
    "back-through-a-reverse-o2o": (
        lambda: authors(Prefetch("profile", AuthorProfile.objects.prefetch_related("author"))),
        3,
    ),
    "back-through-a-reverse-o2o-and-on": (
        lambda: authors(
            Prefetch("profile", AuthorProfile.objects.prefetch_related("author__books"))
        ),
        5,
    ),
    "back-through-a-forward-o2o": (
        lambda: AuthorProfile.objects.order_by("pk").prefetch_related(
            Prefetch("author", Author.objects.prefetch_related("profile"))
        ),
        3,
    ),
    "an-inner-and-an-outer-queryset-of-one-path": (
        lambda: authors(
            Prefetch(
                "books",
                Book.objects.prefetch_related(
                    Prefetch("tags", Tag.objects.filter(name__contains="1"))
                ),
            ),
            Prefetch("books__tags", Tag.objects.filter(name__contains="2")),
        ),
        3,
    ),
    # nothing to do: every author has a `name`, so Django takes `to_attr` for loaded
    "to-attr-of-a-field": (lambda: authors(Prefetch("books", to_attr="name")), 1),
    # a non-relation on the way
    "through-a-field": (lambda: _books("title__nothing"), 1),
}
CASE_NAMES = [pytest.param(name, id=name) for name in CASES]

# name -> (QuerySet, error type, statements before the error)
INVALID: dict[str, tuple[Build, str, int]] = {
    "unknown-name": (lambda: _books("nothing"), "AttributeError", 1),
    "unknown-nested-name": (lambda: _books("author__nothing"), "AttributeError", 2),
    "a-field": (lambda: _books("title"), "ValueError", 1),
    "a-nested-field": (lambda: _books("author__name"), "ValueError", 2),
    "seen-with-another-queryset": (
        lambda: authors("books__tags", Prefetch("books", Book.objects.order_by("-pk"))),
        "ValueError",
        3,
    ),
    "to-attr-of-a-relation": (
        lambda: ContentType.objects.filter(model="book").prefetch_related(
            Prefetch("comment_set", to_attr="comment")
        ),
        "ValueError",
        2,
    ),
    "sliced-without-to-attr": (
        lambda: authors(Prefetch("books", Book.objects.order_by("pk")[:2])),
        "TypeError",
        2,
    ),
    "generic-prefetch-of-one-type-twice": (
        lambda: Comment.objects.order_by("pk").prefetch_related(
            GenericPrefetch("target", [Book.objects.all(), Book.objects.filter(pk__gt=1)])
        ),
        "ValueError",
        2,
    ),
    "sliced-generic-relation": (
        lambda: _books(Prefetch("comments", Comment.objects.order_by("pk")[:1])),
        "TypeError",
        2,
    ),
    "mixed-targets": (
        lambda: Comment.objects.order_by("pk").prefetch_related("target__author"),
        "AttributeError",
        5,
    ),
}
INVALID_NAMES = [pytest.param(name, id=name) for name in INVALID]


@dataclass(frozen=True)
class Side:
    rows: Any
    error: tuple[str, str] | None
    statements: list[tuple[str, tuple[Any, ...]]]


@dataclass(frozen=True)
class Compared:
    django: Side
    ours: Side
    modes: frozenset[str]
    """The fetch modes of every object ``alist()`` loaded, prefetched ones included."""

    @property
    def error_type(self) -> str | None:
        return self.django.error[0] if self.django.error else None


def _error(exc: Exception) -> tuple[str, str]:
    return type(exc).__name__, str(exc)


def _django(build: Build) -> Side:
    with _sync_statements() as log:
        try:
            rows = list(build())
        except Exception as exc:
            return Side(None, _error(exc), log)
    return Side([snapshot_row(row) for row in rows], None, log)


async def _ours(build: Build) -> tuple[Side, frozenset[str]]:
    with _async_statements() as log:
        try:
            rows = await aq(build()).alist()
        except Exception as exc:
            return Side(None, _error(exc), log), frozenset()
    modes = frozenset(type(obj._state.fetch_mode).__name__ for obj in loaded_objects(rows))
    return Side([snapshot_row(row) for row in rows], None, log), modes


async def compared(build: Build) -> Compared:
    with isolated_content_type_cache():
        django = await in_sync(lambda: _django(build))
    with isolated_content_type_cache():
        ours, modes = await _ours(build)
    return Compared(django, ours, modes)


def loaded_objects(rows: Iterable[Any]) -> list[Any]:
    """Every model instance reachable from ``rows`` through relation caches, prefetched QuerySets
    and ``to_attr`` values, once each."""
    seen: dict[int, Any] = {}
    todo = [row for row in rows if isinstance(row, Model)]
    while todo:
        obj = todo.pop()
        if id(obj) in seen:
            continue
        seen[id(obj)] = obj
        values = [*obj._state.fields_cache.values(), *vars(obj).values()]
        for queryset in getattr(obj, "_prefetched_objects_cache", {}).values():
            values.append(list(queryset._result_cache))
        for value in values:
            todo += [
                item
                for item in (value if isinstance(value, list) else [value])
                if isinstance(item, Model)
            ]
    return list(seen.values())


# -- the other entry points --------------------------------------------------------------------


def _one(rows: Any) -> Any:
    return rows.prefetch_related("books__tags", "profile")


ENTRY_POINTS: dict[str, tuple[Callable[[], Any], Callable[[], Awaitable[Any]]]] = {
    "aget": (
        lambda: _one(Author.objects).get(name="author-3"),
        lambda: _one(Author.aobjects).aget(name="author-3"),
    ),
    "afirst": (
        lambda: _one(Author.objects.order_by("-pk")).first(),
        lambda: aq(_one(Author.objects.order_by("-pk"))).afirst(),
    ),
    "aobjects": (
        lambda: list(_one(Author.objects.order_by("pk"))),
        lambda: _one(Author.aobjects.order_by("pk")).alist(),
    ),
    "a-related-manager": (
        lambda: list(
            Author.objects.get(name="author-3").books.prefetch_related("tags")  # ty: ignore[missing-attribute]
        ),
        lambda: _books_of_author_three(),
    ),
    "an-async-queryset-in-a-prefetch": (
        lambda: list(authors(Prefetch("books", Book.objects.order_by("-pk")))),
        lambda: aq(authors(Prefetch("books", Book.aobjects.order_by("-pk")))).alist(),
    ),
}
ENTRY_POINTS["async-for"] = (
    lambda: list(_one(Author.objects.order_by("pk"))),
    lambda: _iterated(aq(_one(Author.objects.order_by("pk")))),
)
ENTRY_POINT_NAMES = list(ENTRY_POINTS)


async def _iterated(queryset: Any) -> list[Any]:
    return [row async for row in queryset]


async def _books_of_author_three() -> list[Any]:
    author = await Author.aobjects.aget(name="author-3")
    return await aq(author.books.prefetch_related("tags")).alist()


async def entry_point(name: str) -> tuple[Any, Any]:
    """(Django's rows, ours) of a read that runs its lookups through another entry point."""
    django, ours = ENTRY_POINTS[name]
    expected = await in_sync(lambda: _snapshots(django()))
    return expected, _snapshots(await ours())


def _snapshots(value: Any) -> Any:
    return [snapshot_row(row) for row in (value if isinstance(value, list) else [value])]


# -- deferred keys ----------------------------------------------------------------------------

# name -> (QuerySet, our statements: one per level, one per deferred key whatever the rows)
DEFERRED: dict[str, tuple[Build, int]] = {
    "forward-key": (
        lambda: Book.objects.only("title").order_by("pk").prefetch_related("author")[:6],
        3,
    ),
    "loaded-key": (lambda: authors(Prefetch("books", Book.objects.only("title"))), 3),
    "reverse-key": (
        lambda: authors(Prefetch("profile", AuthorProfile.objects.only("bio"))),
        3,
    ),
    "generic-keys": (
        lambda: Comment.objects.only("body").order_by("pk").prefetch_related("target")[:6],
        5,
    ),
    "generic-relation-key": (
        lambda: _books(Prefetch("comments", Comment.objects.only("body", "content_type"))),
        4,
    ),
    "m2m-of-slim-books": (lambda: _books("tags").only("title"), 2),
    "a-field-on-the-way": (
        lambda: (
            Book.objects.only("title", "author").order_by("pk").prefetch_related("pages__x")[:4]
        ),
        2,
    ),
}
DEFERRED_NAMES = [pytest.param(name, id=name) for name in DEFERRED]


# -- random combinations ----------------------------------------------------------------------

LOOKUPS = (
    "books",
    "books__tags",
    "books__comments",
    "books__author",
    "books__author__publisher",
    "books__editions",
    "books__orders",
    "books__tags__books",
    "profile",
    "publisher",
    "publisher__authors",
    "comments",
    "comments__target",
    "places",
    "places__restaurant",
)


@st.composite
def lookup_lists(draw: st.DrawFn) -> list[str]:
    return draw(st.lists(st.sampled_from(LOOKUPS), min_size=1, max_size=5))


# -- afetch() through a base manager with its own lookups --------------------------------------

FETCHES: dict[str, tuple[Build, str]] = {
    "forward": (lambda: ShelvedBook.objects.order_by("pk")[:6], "author"),
    "forward-lone": (lambda: ShelvedBook.objects.order_by("pk")[:1], "author"),
    "one-to-one": (lambda: ShelvedProfile.objects.order_by("pk")[:3], "author"),
    "field": (lambda: ShelvedAuthor.objects.only("id").order_by("pk")[:3], "name"),
    "field-lone": (lambda: ShelvedAuthor.objects.only("id").order_by("pk")[:1], "name"),
}
FETCH_NAMES = list(FETCHES)


def _django_fetch(build: Build, name: str) -> Side:
    rows = list(build().fetch_mode(FETCH_PEERS))
    with _sync_statements() as log:
        getattr(rows[0], name)
    return Side([snapshot_row(row) for row in rows], None, log)


async def fetched(name: str) -> tuple[Side, Side]:
    """(Django under ``FETCH_PEERS``, ``afetch()``) of the first row's relation or field."""
    build, attribute = FETCHES[name]
    django = await in_sync(lambda: _django_fetch(build, attribute))
    rows = await aq(build()).alist()
    with _async_statements() as log:
        await afetch(rows[0], attribute)
    return django, Side([snapshot_row(row) for row in rows], None, log)


# -- aprefetch_related_objects() --------------------------------------------------------------


def _split(build: Build) -> tuple[Any, tuple[Any, ...]]:
    """The QuerySet of a case without its lookups, and the lookups."""
    queryset = build()
    return queryset.prefetch_related(None), queryset._prefetch_related_lookups


def _django_objects(build: Build) -> Side:
    queryset, lookups = _split(build)
    rows = list(queryset)
    with _sync_statements() as log:
        try:
            prefetch_related_objects(rows, *lookups)
        except Exception as exc:
            return Side(None, _error(exc), log)
    return Side([snapshot_row(row) for row in rows], None, log)


async def objects_compared(build: Build, loaded_by: str) -> Compared:
    """``prefetch_related_objects()`` and ``aprefetch_related_objects()`` with the lookups of ``build()``, on rows
    that Django (``"django"``) or ``alist()`` (``"aq"``) loaded; ``modes`` are those of the objects it added."""
    with isolated_content_type_cache():
        django = await in_sync(lambda: _django_objects(build))
    with isolated_content_type_cache():
        queryset, lookups = _split(build)
        if loaded_by == "aq":
            rows = await aq(queryset).alist()
        else:
            rows = await in_sync(lambda: list(queryset))
        before = {id(obj) for obj in loaded_objects(rows)}
        with _async_statements() as log:
            try:
                await aprefetch_related_objects(rows, *lookups)
            except Exception as exc:
                return Compared(django, Side(None, _error(exc), log), frozenset())
    modes = frozenset(
        type(obj._state.fetch_mode).__name__
        for obj in loaded_objects(rows)
        if id(obj) not in before
    )
    return Compared(django, Side([snapshot_row(row) for row in rows], None, log), modes)


async def objects_twice() -> tuple[int, int]:
    """The statements of the same call on the same rows, the first and the second time."""
    counts = []
    rows = await aq(authors()).alist()
    for _ in range(2):
        with _async_statements() as log:
            await aprefetch_related_objects(rows, "books__tags", "profile")
        counts.append(len(log))
    return counts[0], counts[1]


async def objects_of(instances: Any) -> tuple[Any, int]:
    """What the call returns for ``instances`` and how many statements it runs."""
    with _async_statements() as log:
        result = await aprefetch_related_objects(instances, "books")
    return result, len(log)


async def objects_in_a_block() -> tuple[list[str], list[str]]:
    """The titles of an author's books, prefetched after an update that is not committed and after its rollback."""
    author = await aq(Author.objects.filter(books__isnull=False).order_by("pk")).afirst()
    inside = outside = None
    with contextlib.suppress(_RollBack):
        async with async_atomic():
            await aq(Book.objects.filter(author=author)).aupdate(title="changed")
            inside = await _titles(author.pk)
            raise _RollBack
    outside = await _titles(author.pk)
    return inside or [], outside


class _RollBack(Exception):
    pass


async def _titles(pk: int) -> list[str]:
    author = await aq(Author.objects).aget(pk=pk)
    await aprefetch_related_objects([author], "books")
    return sorted({book.title for book in author.books.all()})


async def partly_prefetched() -> tuple[Any, Any]:
    """Rows and statements of ours and of Django's when only the first two rows have the relation already."""

    def rows() -> list[Any]:
        found = list(authors())
        prefetch_related_objects(found[:2], "books")
        return found

    def django() -> tuple[Any, Any]:
        found = rows()
        with _sync_statements() as log:
            prefetch_related_objects(found, "books__tags")
        return [snapshot_row(row) for row in found], log

    theirs = await in_sync(django)
    found = await in_sync(rows)
    with _async_statements() as log:
        await aprefetch_related_objects(found, "books__tags")
    return ([snapshot_row(row) for row in found], log), theirs
