"""The cases of ``aupdate()``, ``abulk_update()``, ``aget_or_create()`` and ``aupdate_or_create()`` beside
Django's methods (#21), compared by :mod:`tests.support.writes.live`."""

from __future__ import annotations

import asyncio
import contextvars
from typing import Any, cast

from django.db.models import Count, F, Value
from django.db.models.functions import Concat, Length, Upper

from asyncopation import aq, asave, async_atomic, intercept, observe
from harness.catalog.models import (
    Article,
    Author,
    Book,
    BookEdition,
    Comment,
    Ferry,
    FieldZoo,
    Invoice,
    Market,
    Member,
    Publisher,
    Restaurant,
    Stall,
    Tag,
    Vessel,
)
from tests.support.hooks.events import Recorder
from tests.support.seeded import in_sync
from tests.support.writes.live import (
    BYTES,
    PK,
    UUIDS,
    WHEN,
    Build,
    Method,
    _author,
    _book,
    _changed,
    _gone,
    _invoice,
    _load,
    _saved,
    _tag,
    _with_unsaved_author,
    _zoo,
)


def _update(source: Any, **values: Any) -> Method:
    return Method(source, "update", (), values)


def _bulk(source: Any, objs: list[Any], fields: list[str], **options: Any) -> Method:
    return Method(source, "bulk_update", (objs, fields), options, objs)


def _get(source: Any, defaults: Any = None, /, **lookups: Any) -> Method:
    return Method(source, "get_or_create", (), {"defaults": defaults, **lookups})


def _put(source: Any, defaults: Any = None, /, **lookups: Any) -> Method:
    return Method(source, "update_or_create", (), {"defaults": defaults, **lookups})


def _books(count: int = 3) -> list[Any]:
    return list(Book.objects.order_by("title")[:count])


def _repriced(books: list[Any]) -> list[Any]:
    return [_changed(book, price=f"{n}.25", pages=n) for n, book in enumerate(books)]


def _restaurants() -> list[Any]:
    return [
        _changed(obj, name=f"n{n}", seats=n)
        for n, obj in enumerate(Restaurant.objects.order_by("pk"))
    ]


UPDATES: dict[str, Build] = {
    "filtered": lambda: _update(Tag.objects.filter(name="tag-0"), name="renamed"),
    "every-row": lambda: _update(Publisher.objects, country="XX"),
    "no-row": lambda: _update(Tag.objects.filter(name="missing"), name="x"),
    "no-value": lambda: _update(Tag.objects.filter(name="tag-0")),
    "expression": lambda: _update(Book.objects.filter(pages__gt=0), pages=F("pages") + 1),
    "annotation": lambda: _update(
        Tag.objects.annotate(shout=Upper("name")).filter(shout__startswith="TAG"), name=F("shout")
    ),
    "foreign-key": lambda: _update(
        Book.objects.filter(title="book-0"), author=Author.objects.get(name="author-2")
    ),
    "several-types": lambda: _update(
        Book.objects.filter(title="book-0"),
        published_at=WHEN,
        metadata={"a": [1, None]},
        price="9.99",
    ),
    "bytes": lambda: _update(
        FieldZoo.objects.filter(pk=_saved(_zoo(binary=b"old")).pk), binary=BYTES
    ),
    "joined-filter": lambda: _update(Book.objects.filter(author__name="author-0"), pages=7),
    "excluded": lambda: _update(Book.objects.exclude(author__name="author-0"), pages=7),
    "ordered-by-an-annotation": lambda: _update(
        Tag.objects.annotate(size=Length("name")).order_by("-size", "name"),
        name=Concat("name", Value("!")),
    ),
    "ordered-by-an-aggregate": lambda: _update(
        Tag.objects.annotate(n=Count("books")).order_by("n"), name="x"
    ),
    "parent-field": lambda: _update(Restaurant.objects.all(), name="same"),
    "both-tables": lambda: _update(Restaurant.objects.filter(seats__gte=0), name="same", seats=3),
    "joined-base-manager": lambda: _update(
        Stall.objects.filter(
            pk=_saved(Stall(market=Market.objects.get(name="market-0"), label="s")).pk
        ),
        label="t",
    ),
    "composite": lambda: _update(BookEdition.objects.filter(book=_book(), number=1), isbn="new"),
    "generated-source": lambda: _update(
        Invoice.objects.filter(pk=_saved(_invoice()).pk), quantity=F("quantity") + 4
    ),
    "reverse-foreign-key": lambda: _update(_author().books, pages=1),
    "many-to-many": lambda: _update(cast(Any, _book()).tags, name=Concat("name", Value("?"))),
    "generic-relation": lambda: _update(cast(Any, _book()).comments, body="edited"),
    "sliced": lambda: _update(Tag.objects.order_by("name")[:1], name="x"),
    "distinct-fields": lambda: _update(Tag.objects.distinct("name"), name="x"),
    "combined": lambda: _update(Tag.objects.union(Tag.objects.all()), name="x"),
    "unknown-field": lambda: _update(Tag.objects, nothing=1),
    "many-to-many-field": lambda: _update(Book.objects, tags=1),
    "duplicate": lambda: _update(Tag.objects, name="same"),
    "null-violation": lambda: _update(Book.objects, title=None),
}
BULK_UPDATES: dict[str, Build] = {
    "one": lambda: _bulk(Tag.objects, [_changed(_tag(), name="renamed")], ["name"]),
    "two-fields": lambda: _bulk(Book.objects, _repriced(_books()), ["price", "pages"]),
    "batches": lambda: _bulk(Book.objects, _repriced(_books(5)), ["pages"], batch_size=2),
    "one-field-of-two": lambda: _bulk(Book.objects, _repriced(_books()), ["pages"]),
    "expression": lambda: _bulk(
        Book.objects,
        [_changed(book, pages=F("pages") + n) for n, book in enumerate(_books())],
        ["pages"],
    ),
    "types": lambda: _bulk(
        Book.objects,
        [
            _changed(book, metadata={"n": n}, published_at=WHEN, published=True)
            for n, book in enumerate(_books())
        ],
        ["metadata", "published_at", "published"],
    ),
    "bytes": lambda: _bulk(
        FieldZoo.objects,
        [_changed(_saved(_zoo(binary=b"old")), binary=BYTES * n) for n in range(3)],
        ["binary"],
    ),
    "nulls": lambda: _bulk(
        Book.objects, [_changed(b, published_at=None) for b in _books()], ["published_at"]
    ),
    "foreign-key": lambda: _bulk(
        Book.objects,
        [_changed(_book(), author=Author.objects.get(name="author-2"))],
        ["author"],
    ),
    "parent-field": lambda: _bulk(Restaurant.objects, _restaurants(), ["name", "seats"]),
    "composite": lambda: _bulk(
        BookEdition.objects,
        [_changed(e, isbn=f"i{n}") for n, e in enumerate(BookEdition.objects.all()[:3])],
        ["isbn"],
    ),
    "missing-row": lambda: _bulk(
        Tag.objects, [_changed(_tag(), name="a"), _gone(_saved(Tag(pk=3 * PK, name="g")))], ["name"]
    ),
    "outside-the-queryset": lambda: _bulk(
        Tag.objects.filter(name="other"), [_changed(_tag(), name="a")], ["name"]
    ),
    "related-manager": lambda: _bulk(_author().books, _repriced(_books(6)), ["pages"]),
    "deferred": lambda: _bulk(
        Book.objects, [Book.objects.defer("pages").get(title="book-0")], ["pages", "title"]
    ),
    "deferred-gone": lambda: _bulk(Vessel.objects, [_gone(_load(Vessel, "tonnage"))], ["tonnage"]),
    "deferred-parent-fields": lambda: _bulk(
        Ferry.objects,
        [_changed(_load(Ferry, "tonnage", "masts"), route="new")],
        ["tonnage", "masts", "route"],
    ),
    "empty": lambda: _bulk(Tag.objects, [], ["name"]),
    "no-field": lambda: _bulk(Tag.objects, [_tag()], []),
    "batch-size-zero": lambda: _bulk(Tag.objects, [_tag()], ["name"], batch_size=0),
    "unsaved": lambda: _bulk(Tag.objects, [_tag(), Tag(name="n")], ["name"]),
    "pk": lambda: _bulk(Tag.objects, [_tag()], ["id"]),
    "parent-pk": lambda: _bulk(Restaurant.objects, _restaurants(), ["id"]),
    "unknown-field": lambda: _bulk(Tag.objects, [_tag()], ["nothing"]),
    "many-to-many-field": lambda: _bulk(Book.objects, [_book()], ["tags"]),
    "unsaved-related-object": lambda: _bulk(
        Book.objects, [_changed(_book(), author=_with_unsaved_author().author)], ["author"]
    ),
    "unsaved-related-object-of-another-field": lambda: _bulk(
        Book.objects,
        [_changed(_book(), author=_with_unsaved_author().author, pages=3)],
        ["pages"],
    ),
    "empty-pk": lambda: _bulk(Tag.objects, [], ["id"]),
    "sliced": lambda: _bulk(Tag.objects.order_by("name")[:1], [_tag()], ["name"]),
    "duplicate-in-the-second-batch": lambda: _bulk(
        Tag.objects,
        [_changed(tag, name=f"t{n // 2}") for n, tag in enumerate(Tag.objects.order_by("pk")[:3])],
        ["name"],
        batch_size=1,
    ),
}
GETS: dict[str, Build] = {
    "found": lambda: _get(Tag.objects, name="tag-0"),
    "found-with-defaults": lambda: _get(Publisher.objects, {"country": "XX"}, name="publisher-0"),
    "created": lambda: _get(Tag.objects, name="new"),
    "created-with-defaults": lambda: _get(Publisher.objects, {"country": "KR"}, name="new"),
    "created-with-a-callable": lambda: _get(
        Publisher.objects, {"country": lambda: "FN"}, name="new"
    ),
    "created-from-lookups": lambda: _get(
        Publisher.objects, {"name": "Given"}, name__iexact="given", country="KR"
    ),
    "in-a-queryset": lambda: _get(Tag.objects.filter(name="other"), {"pk": PK}, name="new"),
    "several": lambda: _get(Book.objects, author=_author()),
    "unknown-lookup": lambda: _get(Tag.objects, nothing=1),
    "unknown-default": lambda: _get(Tag.objects, {"nothing": 1, "nor_this": 2}, name="new"),
    "unknown-default-found": lambda: _get(Tag.objects, {"nothing": 1}, name="tag-0"),
    "duplicate-pk": lambda: _get(Tag.objects, {"pk": _tag().pk}, name="new"),
    "null-violation": lambda: _get(Book.objects, title="no author"),
    "too-long": lambda: _get(Publisher.objects, {"country": "x" * 9}, name="new"),
    "sliced": lambda: _get(Tag.objects.order_by("name")[:1], name="new"),
    "foreign-key": lambda: _get(
        Book.objects, {"price": 1, "pages": 1}, title="t", author=_author()
    ),
    "restaurant": lambda: _get(Restaurant.objects, {"serves_pizza": True}, name="new"),
    "own-save": lambda: _get(Article.objects, title="Own Save"),
    "member": lambda: _get(Member.objects, {"password": "x"}, email="m@example.com"),
    "reverse-foreign-key": lambda: _get(_author().books, {"price": 1, "pages": 1}, title="t"),
    "reverse-foreign-key-found": lambda: _get(cast(Any, _book()).author.books, title="book-0"),
    "generic-relation": lambda: _get(
        cast(Any, _book()).comments, {"created_at": WHEN}, body="new comment"
    ),
    "generic-relation-found": lambda: _get(
        _commented().comments, body=_comment().body, pk=_comment().pk
    ),
    "many-to-many-queryset": lambda: _get(
        _tag_of_a_book_with_two().books.all(),
        {"title": "t", "author": _author(), "price": 1, "pages": 1},
        tags__name=_other_tag(),
    ),
    "defaults": lambda: _get(Invoice.objects, {"quantity": 2, "unit_price": 3}, id=UUIDS[0]),
}
PUTS: dict[str, Build] = {
    "found": lambda: _put(Publisher.objects, {"country": "XX"}, name="publisher-0"),
    "found-without-defaults": lambda: _put(Tag.objects, name="tag-0"),
    "found-with-a-callable": lambda: _put(
        Publisher.objects, {"country": lambda: "FN"}, name="publisher-0"
    ),
    "found-with-create-defaults": lambda: _put(
        Publisher.objects, {"country": "XX"}, name="publisher-0", create_defaults={"country": "YY"}
    ),
    "found-with-an-expression": lambda: _put(
        Book.objects, {"pages": F("pages") + 1}, title="book-0"
    ),
    "found-with-a-foreign-key": lambda: _put(
        Book.objects, {"author": Author.objects.get(name="author-2")}, title="book-0"
    ),
    "found-with-an-attname": lambda: _put(
        Book.objects, {"author_id": Author.objects.get(name="author-2").pk}, title="book-0"
    ),
    "found-with-the-pk": lambda: _put(
        Tag.objects, {"pk": _tag().pk, "name": "renamed"}, name="tag-0"
    ),
    "found-auto-now": lambda: _put(Invoice.objects, {"quantity": 9}, id=_saved(_invoice()).pk),
    "found-restaurant": lambda: _put(
        Restaurant.objects, {"name": "renamed", "seats": 5}, name="place-1"
    ),
    "found-own-save": lambda: _put(
        Article.objects, {"title": "New Title"}, pk=_saved(Article(title="Own Save")).pk
    ),
    "found-deferred": lambda: _put(
        Book.objects.defer("pages", "metadata"), {"title": "new"}, title="book-0"
    ),
    "found-only-the-pk": lambda: _put(Tag.objects.only("pk"), {"name": "new"}, name="tag-0"),
    "found-duplicate": lambda: _put(Tag.objects, {"name": "tag-1"}, name="tag-0"),
    "found-unknown-default": lambda: _put(Tag.objects, {"nothing": 1}, name="tag-0"),
    "created": lambda: _put(Publisher.objects, {"country": "KR"}, name="new"),
    "created-with-create-defaults": lambda: _put(
        Publisher.objects, {"country": "XX"}, name="new", create_defaults={"country": "YY"}
    ),
    "created-own-save": lambda: _put(Article.objects, {"title": "Own Save"}, slug="given"),
    "created-unknown-default": lambda: _put(Tag.objects, {"nothing": 1}, name="new"),
    "created-duplicate-pk": lambda: _put(Tag.objects, {"pk": _tag().pk}, name="new"),
    "several": lambda: _put(Book.objects, {"pages": 1}, author=_author()),
    "reverse-foreign-key": lambda: _put(_author().books, {"price": 1, "pages": 1}, title="t"),
    "reverse-foreign-key-found": lambda: _put(
        cast(Any, _book()).author.books, {"pages": 1}, title="book-0"
    ),
    "generic-relation": lambda: _put(
        cast(Any, _book()).comments, {"created_at": WHEN}, body="new comment"
    ),
}


def _tag_of_a_book_with_two() -> Any:
    book: Any = Book.objects.annotate(n=Count("tags")).filter(n__gte=2).order_by("title").first()
    return book.tags.order_by("name").first()


def _other_tag() -> str:
    """Another tag of a book of that tag: the filter of the relation's join is not a second join."""
    tag = _tag_of_a_book_with_two()
    return Tag.objects.filter(books__in=tag.books.all()).exclude(pk=tag.pk).order_by("name")[0].name


def _comment() -> Any:
    return Comment.objects.filter(content_type__model="book").order_by("pk").first()


def _commented() -> Any:
    return Book.objects.get(pk=_comment().object_id)


UPDATE_CASES: dict[str, Build] = {
    **{f"update-{name}": build for name, build in UPDATES.items()},
    **{f"bulk-{name}": build for name, build in BULK_UPDATES.items()},
    **{f"get-{name}": build for name, build in GETS.items()},
    **{f"put-{name}": build for name, build in PUTS.items()},
}
UPDATE_CASE_NAMES = sorted(UPDATE_CASES)
UPDATE_STATEMENT_CASES = sorted(set(UPDATE_CASES) - {"bulk-deferred-parent-fields"})
"""Without the case whose loads differ: `abulk_update()` reads a parent's field from the parent's table, for all
objects at once, where Django joins it to each object's own row (ADR-0014 Decision 12)."""
UPDATE_UNCHANGED = [
    "bulk-batch-size-zero",
    "bulk-deferred",
    "bulk-deferred-gone",
    "bulk-duplicate-in-the-second-batch",
    "bulk-empty",
    "bulk-empty-pk",
    "bulk-many-to-many-field",
    "bulk-no-field",
    "bulk-outside-the-queryset",
    "bulk-parent-pk",
    "bulk-pk",
    "bulk-sliced",
    "bulk-unknown-field",
    "bulk-unsaved",
    "bulk-unsaved-related-object",
    "get-duplicate-pk",
    "get-found",
    "get-found-with-defaults",
    "get-generic-relation-found",
    "get-null-violation",
    "get-reverse-foreign-key-found",
    "get-several",
    "get-sliced",
    "get-too-long",
    "get-unknown-default",
    "get-unknown-default-found",
    "get-unknown-lookup",
    "put-created-duplicate-pk",
    "put-created-unknown-default",
    "put-found-duplicate",
    "put-found-unknown-default",
    "put-found-without-defaults",
    "put-several",
    "update-combined",
    "update-distinct-fields",
    "update-duplicate",
    "update-many-to-many-field",
    "update-no-row",
    "update-no-value",
    "update-null-violation",
    "update-ordered-by-an-aggregate",
    "update-sliced",
    "update-unknown-field",
]
"""Cases that end in an error, write nothing or write what is there."""
UPDATE_CHANGING = sorted(set(UPDATE_CASE_NAMES) - set(UPDATE_UNCHANGED))


# -- races ---------------------------------------------------------------------------------------------
async def create_beside(name: str) -> tuple[Any, bool, int, list[str]]:
    """``aget_or_create()`` of a tag that another connection adds right after the first read: the pk is the
    other connection's, whether it says created, how many tags have the name, the statements' verbs."""
    recorder = Recorder()
    others: list[Any] = []

    async def add_after_the_first_read(
        execute: Any, sql: str, params: Any, many: bool, context: Any
    ) -> Any:
        result = await execute(sql, params, many, context)
        if not others:
            others.append(await in_sync(lambda: Tag.objects.create(name=name)))
        return result

    with observe(recorder), intercept(add_after_the_first_read):
        tag, created = await aq(Tag.objects).aget_or_create(name=name)
    count = await aq(Tag.objects.filter(name=name)).acount()
    return tag.pk == others[0].pk, created, count, [sql.split()[0] for sql in recorder.sqls]


async def get_or_create_at_once(name: str, tasks: int) -> tuple[int, int, int]:
    """``tasks`` concurrent ``aget_or_create()`` of one tag: how many created it, how many objects they
    answered, how many rows there are."""
    results = await asyncio.gather(
        *(aq(Tag.objects).aget_or_create(name=name) for _ in range(tasks))
    )
    rows = await aq(Tag.objects.filter(name=name)).acount()
    return sum(created for _, created in results), len({tag.pk for tag, _ in results}), rows


async def update_waits_for_the_lock() -> tuple[bool, int, int, int]:
    """``aupdate_or_create()`` of a row another task has locked and changes in another column: whether it
    was done before that task's commit, the ``price`` of the object it returned (the locked read has the
    committed one), and the row's ``price`` and ``pages``."""
    outside = contextvars.copy_context()  # a task started in the block would inherit its connection
    async with async_atomic():
        locked = await aq(Book.objects.select_for_update()).aget(title="book-0")
        task = asyncio.create_task(
            aq(Book.objects).aupdate_or_create({"pages": 777}, title="book-0"), context=outside
        )
        done, _ = await asyncio.wait({task}, timeout=0.3)
        locked.price = 555
        await asave(locked)
    returned, _ = await task
    row = await aq(Book.objects).aget(title="book-0")
    return bool(done), int(returned.price), int(row.price), row.pages
