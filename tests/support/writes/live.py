"""``asave()`` / ``acreate()`` / ``abulk_create()`` beside Django's ``save()`` / ``create()`` /
``bulk_create()`` on the live database (ADR-0014 Validation).

A case builds one call (:class:`Save`, :class:`Create` or :class:`Bulk`) with the sync ORM, once per side.
Django's call runs first and is rolled back; ours then runs on the same rows, in autocommit
(``mode="autocommit"``, committed; the ``write_env`` fixture re-seeds) or in an ``async_atomic`` block that
is rolled back (``mode="in-block"``: neither side sends BEGIN / COMMIT). ``mode="committed"`` commits both
sides, re-seeding in between, to compare the transaction statements too. Both sides compare:

- the error (type and message), and what the call returned;
- the fields of every instance the call saved, its deferred fields and ``_state``;
- the rows of every table a case touches;
- ``pre_save`` / ``post_save`` with their arguments and the pk at the call;
- the statements by verb and table.

New pks differ between the sides (a rolled back INSERT consumes its number), so a pk that was not there
before the case is replaced by its rank among the new ones, wherever it appears; a time within the last
minutes is replaced by ``"now"``.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import uuid
from collections.abc import Callable, Generator, Iterable
from dataclasses import dataclass, field
from typing import Any, cast

from django.contrib.auth.hashers import make_password
from django.contrib.contenttypes.models import ContentType
from django.db import NotSupportedError, connections, transaction
from django.db.models import F, Model, Value, signals
from django.db.models.functions import Concat, Upper

from harness.catalog.models import (
    Article,
    Author,
    AuthorProfile,
    Book,
    BookEdition,
    Cabin,
    Category,
    Comment,
    Ferry,
    FieldZoo,
    Houseboat,
    Invoice,
    InvoiceLine,
    Market,
    Member,
    Meter,
    Order,
    Passport,
    Place,
    Publisher,
    Restaurant,
    Ship,
    Stall,
    Tag,
    Vessel,
)
from harness.settings import VENDOR
from tests.support.capture.counts import fresh_capture
from tests.support.deletion.live import statement_shape
from tests.support.hooks.events import Recorder
from tests.support.seeded import in_sync

ALIAS = "default"
TABLES: tuple[Any, ...] = (
    Article, Author, AuthorProfile, Book, BookEdition, Cabin, Category, Comment, FieldZoo, Ferry, Houseboat, Invoice, InvoiceLine,
    Market, Member, Meter, Order, Passport, Place, Publisher, Restaurant, Ship, Stall, Tag, Vessel,
)  # fmt: skip
UUIDS = [uuid.UUID(int=n) for n in range(1, 9)]
WHEN = dt.datetime(2026, 3, 4, 5, 6, 7, tzinfo=dt.UTC)


# -- the calls -------------------------------------------------------------------------------------
@dataclass
class Save:
    obj: Model
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def instances(self) -> list[Model]:
        return [self.obj]

    def django(self) -> Any:
        return self.obj.save(**self.options)

    async def ours(self) -> Any:
        from asyncopation import asave

        return await asave(self.obj, **self.options)


@dataclass
class Create:
    source: Any
    values: dict[str, Any]

    @property
    def instances(self) -> list[Model]:
        return []

    def django(self) -> Any:
        return self.source.create(**self.values)

    async def ours(self) -> Any:
        from asyncopation import aq

        return await aq(self.source).acreate(**self.values)


@dataclass
class Bulk:
    source: Any
    objs: list[Any]
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def instances(self) -> list[Model]:
        return self.objs

    def django(self) -> Any:
        return self.source.bulk_create(self.objs, **self.options)

    async def ours(self) -> Any:
        from asyncopation import aq

        return await aq(self.source).abulk_create(self.objs, **self.options)


@dataclass
class Method:
    """``source.<name>(*args, **kwargs)`` and ``aq(source).a<name>(...)``."""

    source: Any
    name: str
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)
    objs: list[Any] = field(default_factory=list)

    @property
    def instances(self) -> list[Model]:
        return self.objs

    def django(self) -> Any:
        return getattr(self.source, self.name)(*self.args, **self.kwargs)

    async def ours(self) -> Any:
        from asyncopation import aq

        return await getattr(aq(self.source), f"a{self.name}")(*self.args, **self.kwargs)


type Call = Save | Create | Bulk | Method
type Build = Callable[[], Call]


def _changed(obj: Any, **values: Any) -> Any:
    for name, value in values.items():
        setattr(obj, name, value)
    return obj


def _saved(obj: Any, **values: Any) -> Any:
    """``obj`` saved by the case's builder, then changed."""
    obj.save()
    return _changed(obj, **values)


def _gone(obj: Any) -> Any:
    """``obj`` whose row was deleted behind its back."""
    type(obj)._base_manager.filter(pk=obj.pk).delete()
    return obj


def _invoice(n: int = 0, **values: Any) -> Invoice:
    return Invoice(**{"id": UUIDS[n], "quantity": 2, "unit_price": 3, **values})


def _tag(name: str = "tag-0") -> Tag:
    return Tag.objects.get(name=name)


def _author() -> Any:
    return Author.objects.get(name="author-1")


def _book() -> Book:
    return Book.objects.get(title="book-0")


def _profile_of(author: Author) -> AuthorProfile:
    return AuthorProfile(author=author, bio="b")


def _member() -> Member:
    member: Any = Member(email="m@example.com")
    member.password = make_password("secret", salt="fixed")
    member._password = "secret"  # as `set_password()` leaves it
    return member


def _order() -> Order:
    return _saved(Order(book=_book(), quantity=1))


def _third_line() -> InvoiceLine:
    invoice = _saved(_invoice())
    InvoiceLine.objects.create(invoice=invoice, label="first")
    InvoiceLine.objects.create(invoice=invoice, label="second")
    return InvoiceLine(invoice=invoice, label="third")


PK = 1_000_000
"""The integer pks a case chooses are multiples of it. MySQL and MariaDB make the next keys from the highest
one, so a chosen key must be far from every other."""
BYTES = b"\x00\x01'\"\\\xff%s"


def _zoo(**values: Any) -> FieldZoo:
    """A row of every field type, not from the seed."""
    zoo = FieldZoo.objects.order_by("pk").first()
    assert zoo is not None
    return _changed(zoo, **{"pk": None, "binary": BYTES, **values})


def _with_unsaved_author() -> Book:
    return Book(title="t", author=Author(name="unsaved", email="u@example.com"), price=1, pages=1)


def _with_late_author() -> Book:
    author = Author(name="late", email="late@example.com")
    book = Book(title="late", author=author, price="1.50", pages=1)
    author.save()
    return book


SAVES: dict[str, Build] = {
    "insert": lambda: Save(Publisher(name="new", country="KR")),
    "insert-with-a-pk": lambda: Save(Publisher(pk=PK, name="new", country="KR")),
    "insert-with-a-foreign-key": lambda: Save(
        Book(title="t", author=_author(), price="1.50", pages=3, metadata={"a": [1]})
    ),
    "insert-with-a-late-foreign-key": lambda: Save(_with_late_author()),
    "insert-an-expression": lambda: Save(
        Publisher(name=cast(Any, Concat(Value("a"), Value("b"))), country="KR")
    ),
    "insert-defaults": lambda: Save(_invoice()),
    "insert-a-given-database-default": lambda: Save(_invoice(number=1, issued_at=WHEN)),
    "insert-a-default-with-an-expression": lambda: Save(_invoice(note=Upper(Value("x")))),
    "insert-auto-now-add": lambda: Save(Order(book=_book(), quantity=1)),
    "insert-composite": lambda: Save(BookEdition(book=_book(), number=9, isbn="x")),
    "insert-ordered": lambda: Save(InvoiceLine(invoice=_saved(_invoice()), label="first")),
    "insert-restaurant": lambda: Save(Restaurant(name="r", serves_pizza=True, seats=2)),
    "insert-child-of-a-saved-parent": lambda: Save(
        Restaurant(
            place_ptr=Place.objects.get(name="place-0"),
            name="again",
            serves_pizza=False,
        )
    ),
    "insert-child-by-the-parent-s-pk": lambda: Save(
        Restaurant(
            place_ptr_id=Place.objects.get(name="place-0").pk, name="again", serves_pizza=False
        )
    ),
    "insert-forced-update-of-a-child-without-rows": lambda: Save(
        Restaurant(pk=PK, name="r", serves_pizza=True), {"force_update": True}
    ),
    "insert-two-levels": lambda: Save(Ferry(name="f", masts=2, route="a-b")),
    "insert-member": lambda: Save(_member()),
    "insert-own-save": lambda: Save(Article(title="Own Save")),
    "insert-duplicate": lambda: Save(Tag(name="tag-0")),
    "insert-forced": lambda: Save(Tag(name="forced"), {"force_insert": True}),
    "insert-forced-duplicate-pk": lambda: Save(_tag(), {"force_insert": True}),
    "insert-forced-parents": lambda: Save(
        Ferry(name="f", masts=2, route="a-b"), {"force_insert": (Vessel, Ship)}
    ),
    "insert-forced-parents-with-a-pk": lambda: Save(
        Ferry(pk=PK, name="f", masts=2, route="a-b"), {"force_insert": (Ship,)}
    ),
    "insert-forced-by-a-stranger": lambda: Save(
        Ferry(name="f", masts=2, route="a-b"), {"force_insert": (Tag,)}
    ),
    "insert-using": lambda: Save(Tag(name="using"), {"using": ALIAS}),
    "update": lambda: Save(_changed(_tag(), name="renamed")),
    "update-everything": lambda: Save(
        _changed(_book(), title="new", published=True, published_at=WHEN, metadata={"k": None})
    ),
    "update-forced": lambda: Save(_changed(_tag(), name="renamed"), {"force_update": True}),
    "update-forced-missing": lambda: Save(
        _gone(_saved(Tag(pk=3 * PK, name="g"))), {"force_update": True}
    ),
    "update-missing-row": lambda: Save(_gone(_saved(Tag(pk=3 * PK, name="g")))),
    "update-fields": lambda: Save(
        _changed(_book(), title="new", pages=1), {"update_fields": ["title"]}
    ),
    "update-fields-attname": lambda: Save(
        _changed(_book(), author=Author.objects.get(name="author-2")),
        {"update_fields": ["author_id"]},
    ),
    "update-fields-empty": lambda: Save(_changed(_tag(), name="no"), {"update_fields": []}),
    "update-fields-unknown": lambda: Save(_tag(), {"update_fields": ["nothing"]}),
    "update-fields-pk": lambda: Save(_tag(), {"update_fields": ["id"]}),
    "update-fields-missing-row": lambda: Save(
        _gone(_saved(Tag(pk=3 * PK, name="g"))), {"update_fields": ["name"]}
    ),
    "update-fields-unsaved": lambda: Save(Tag(name="n"), {"update_fields": ["name"]}),
    "update-fields-and-force-insert": lambda: Save(
        _tag(), {"update_fields": ["name"], "force_insert": True}
    ),
    "update-both-forced": lambda: Save(_tag(), {"force_update": True, "force_insert": True}),
    "update-an-expression": lambda: Save(_changed(_book(), pages=cast(Any, F("pages") + 1))),
    "update-generated": lambda: Save(_saved(_invoice(), quantity=5)),
    "update-generated-by-an-expression": lambda: Save(
        _saved(_invoice(), quantity=F("quantity") * 2), {"update_fields": ["quantity"]}
    ),
    "update-beside-generated": lambda: Save(
        _saved(_invoice(), note="x", total=999), {"update_fields": ["note"]}
    ),
    "update-an-expression-by-attname": lambda: Save(
        _changed(_book(), author_id=cast(Any, F("author_id"))), {"update_fields": ["author_id"]}
    ),
    "update-pk-only-model-fields": lambda: Save(
        _changed(Restaurant.objects.get(name="place-1"), seats=77), {"update_fields": ["seats"]}
    ),
    "update-parent-field": lambda: Save(
        _changed(Restaurant.objects.get(name="place-1"), name="new name")
    ),
    "update-two-levels": lambda: Save(
        _saved(Ferry(name="f", masts=2, route="a-b"), name="g", masts=3, route="c")
    ),
    "update-composite": lambda: Save(
        _changed(BookEdition.objects.get(book=_book(), number=1), isbn="new")
    ),
    "update-ordered": lambda: Save(
        _saved(InvoiceLine(invoice=_saved(_invoice()), label="first"), label="other")
    ),
    "update-member": lambda: Save(_saved(_member(), email="other@example.com")),
    "update-own-save": lambda: Save(_saved(Article(title="Own Save"), title="New Title")),
    "update-select-on-save": lambda: Save(_saved(Meter(name="m"), value=9)),
    "update-select-on-save-missing": lambda: Save(
        _gone(_saved(Meter(pk=3 * PK, name="m", value=1)))
    ),
    "update-select-on-save-fields": lambda: Save(
        _saved(Meter(name="m"), value=9), {"update_fields": ["value"]}
    ),
    "update-select-on-save-forced": lambda: Save(
        _saved(Meter(name="m"), value=9), {"force_update": True}
    ),
    "update-joined-base-manager": lambda: Save(
        _saved(Stall(market=Market.objects.get(name="market-0"), label="s"), label="t")
    ),
    "update-deferred": lambda: Save(
        _changed(Book.objects.defer("metadata", "pages").get(title="book-0"), title="new")
    ),
    "update-only-pk": lambda: Save(Book.objects.only("pk").get(title="book-0")),
    "update-a-deferred-field": lambda: Save(
        Book.objects.defer("pages").get(title="book-0"), {"update_fields": ["pages"]}
    ),
    "update-a-deferred-foreign-key": lambda: Save(
        Book.objects.defer("author").get(title="book-0"), {"update_fields": ["author_id"]}
    ),
    "update-deferred-auto-now": lambda: Save(
        _changed(
            Invoice.objects.defer("updated_at", "total").get(pk=_saved(_invoice()).pk), quantity=1
        ),
        {"update_fields": ["quantity", "updated_at"]},
    ),
    "insert-a-copy-with-a-deferred-auto-now-add": lambda: Save(
        _changed(Order.objects.defer("created_at").get(pk=_order().pk), pk=None)
    ),
    "insert-forced-with-a-deferred-auto-now-add": lambda: Save(
        _gone(Order.objects.defer("created_at").get(pk=_order().pk)), {"force_insert": True}
    ),
    "update-a-deferred-auto-now-add": lambda: Save(
        Order.objects.defer("created_at").get(pk=_order().pk), {"update_fields": ["created_at"]}
    ),
    "update-an-old-auto-now-add": lambda: Save(_changed(_order(), created_at=WHEN, quantity=9)),
    "insert-ordered-third": lambda: Save(_third_line()),
    "insert-every-type": lambda: Save(_zoo()),
    "insert-empty-bytes": lambda: Save(_zoo(binary=b"")),
    "update-bytes": lambda: Save(_saved(_zoo(), binary=BYTES[::-1]), {"update_fields": ["binary"]}),
    "insert-a-deferred-duplicate": lambda: Save(
        Category.objects.defer("parent").get(name="child-0-0"), {"force_insert": True}
    ),
    "unsaved-related-object": lambda: Save(_with_unsaved_author()),
    "null-violation": lambda: Save(Book(title="t", price=1, pages=1)),
}
CREATES: dict[str, Build] = {
    "manager": lambda: Create(Publisher.objects, {"name": "n", "country": "KR"}),
    "queryset": lambda: Create(Tag.objects.filter(name="unrelated"), {"name": "new"}),
    "defaults": lambda: Create(Invoice.objects, {"id": UUIDS[0], "quantity": 2, "unit_price": 3}),
    "reverse-foreign-key": lambda: Create(
        _author().books, {"title": "t", "price": "2.50", "pages": 1}
    ),
    "reverse-foreign-key-queryset": lambda: Create(
        _author().books.all(), {"title": "t", "price": "2.50", "pages": 1}
    ),
    "reverse-foreign-key-with-a-pk-default": lambda: Create(
        _saved(_invoice()).lines, {"label": "x"}
    ),
    "generic-relation": lambda: Create(
        cast(Any, _book()).comments, {"body": "b", "created_at": WHEN}
    ),
    "restaurant": lambda: Create(Restaurant.objects, {"name": "r", "serves_pizza": False}),
    "own-save": lambda: Create(Article.objects, {"title": "Own Save"}),
    "member": lambda: Create(Member.objects, {"email": "m@example.com", "password": "x"}),
    "duplicate": lambda: Create(Tag.objects, {"name": "tag-0"}),
    "existing-pk": lambda: Create(Tag.objects, {"pk": _tag().pk, "name": "other"}),
    "unknown-field": lambda: Create(Tag.objects, {"nothing": 1}),
    "reverse-one-to-one": lambda: Create(Author.objects, {"name": "a", "profile": None}),
    "using": lambda: Create(Tag.objects.using(ALIAS), {"name": "using"}),
}


def _tags(*names: str) -> list[Tag]:
    return [Tag(name=name) for name in names]


def _lines() -> list[InvoiceLine]:
    first, second = _saved(_invoice(0)), _saved(_invoice(1))
    InvoiceLine.objects.create(invoice=first, label="old")
    return [
        InvoiceLine(invoice=first, label="a"),
        InvoiceLine(invoice=second, label="b"),
        InvoiceLine(invoice=first, label="c"),
        InvoiceLine(invoice=second, label="d", _order=7),
    ]


UPSERT = {"update_conflicts": True, "update_fields": ["isbn"]}


def _load(model: Any, *deferred: str) -> Any:
    """A stored object of the inheritance chain, or an invoice, with fields deferred. Its pk is the same
    for both sides: a case may delete the row again."""
    values: dict[type[Model], dict[str, Any]] = {
        Vessel: {"id": 4 * PK, "name": "v"},
        Ship: {"id": 4 * PK, "name": "s", "masts": 2},
        Ferry: {"id": 4 * PK, "name": "f", "masts": 2, "route": "a-b"},
        Houseboat: {"id": 4 * PK, "cabin_id": 5 * PK, "name": "h", "beds": 3, "mooring": "m"},
        Invoice: {"id": UUIDS[0], "quantity": 2, "unit_price": 3},
    }
    return model.objects.defer(*deferred).get(pk=_saved(model(**values[model])).pk)


def _row_gone(obj: Any) -> Any:
    """Only the row of the object's own table is deleted, the parents' stay."""
    type(obj).objects.filter(pk=obj.pk)._raw_delete(ALIAS)
    return obj


NO_KEYS = {"pk": None, "ship_ptr_id": None, "vessel_ptr_id": None, "id": None}
NO_PARENT_KEYS = {"vessel_ptr_id": None, "id": None}
# A deferred field is read when Django writes its table: with the keys the object has by then.
DEFERRED: dict[str, Build] = {
    "copy": lambda: Save(_changed(_load(Ferry, "built_at"), **NO_KEYS)),
    "copy-both": lambda: Save(_changed(_load(Ferry, "built_at", "licensed_at"), **NO_KEYS)),
    "copy-bottom": lambda: Save(_changed(_load(Ferry, "licensed_at"), **NO_KEYS)),
    "copy-of-a-plain-field": lambda: Save(_changed(_load(Ferry, "tonnage"), **NO_KEYS)),
    "copy-bottom-plain-field": lambda: Save(_changed(_load(Ferry, "route"), **NO_KEYS)),
    "copy-force-update": lambda: Save(
        _changed(_load(Ferry, "built_at"), **NO_KEYS), {"force_update": True}
    ),
    "copy-pk-and-id-only": lambda: Save(_changed(_load(Ferry, "built_at"), pk=None, id=None)),
    "copy-pk-only": lambda: Save(_changed(_load(Ferry, "licensed_at"), pk=None, name="new")),
    "copy-pk-only-plain-field": lambda: Save(_changed(_load(Ferry, "route"), pk=None, name="new")),
    "copy-pk-only-top-field": lambda: Save(_changed(_load(Ferry, "tonnage"), pk=None)),
    "copy-pk-only-two-levels": lambda: Save(_changed(_load(Ship, "masts"), pk=None, name="new")),
    "copy-top": lambda: Save(_changed(_load(Vessel, "built_at"), pk=None)),
    "copy-top-plain-field": lambda: Save(_changed(_load(Vessel, "tonnage"), pk=None)),
    "copy-foreign-key": lambda: Save(
        _changed(Category.objects.defer("parent").get(name="child-0-0"), pk=None)
    ),
    "gone-forced": lambda: Save(_gone(_load(Ferry, "built_at")), {"force_insert": True}),
    "gone-forced-bottom": lambda: Save(_gone(_load(Ferry, "licensed_at")), {"force_insert": True}),
    "gone-forced-plain-field": lambda: Save(_gone(_load(Ferry, "route")), {"force_insert": True}),
    "gone-top-forced": lambda: Save(_gone(_load(Ferry, "built_at")), {"force_insert": (Vessel,)}),
    "gone-top-forced-bottom": lambda: Save(
        _gone(_load(Ferry, "licensed_at")), {"force_insert": (Vessel,)}
    ),
    "gone-middle-forced": lambda: Save(_gone(_load(Ferry, "built_at")), {"force_insert": (Ship,)}),
    "gone-middle-forced-bottom": lambda: Save(
        _gone(_load(Ferry, "licensed_at")), {"force_insert": (Ship,)}
    ),
    "gone-bottom-forced": lambda: Save(
        _gone(_load(Ferry, "licensed_at")), {"force_insert": (Ferry,)}
    ),
    "gone": lambda: Save(_gone(_load(Ferry, "licensed_at"))),
    "gone-all-parents-forced": lambda: Save(
        _gone(_load(Ferry, "built_at", "licensed_at")), {"force_insert": (Vessel, Ship)}
    ),
    "present-top-forced": lambda: Save(_load(Ferry, "built_at"), {"force_insert": (Vessel,)}),
    "links-unset": lambda: Save(_changed(_load(Ferry, "built_at"), **NO_PARENT_KEYS)),
    "links-unset-forced": lambda: Save(
        _changed(_load(Ferry, "built_at"), **NO_PARENT_KEYS), {"force_insert": True}
    ),
    "links-unset-forced-row-gone": lambda: Save(
        _changed(_row_gone(_load(Ferry, "built_at")), **NO_PARENT_KEYS), {"force_insert": True}
    ),
    "links-unset-forced-loaded": lambda: Save(
        _changed(_row_gone(_load(Ferry)), **NO_PARENT_KEYS), {"force_insert": True}
    ),
    "update-fields": lambda: Save(
        _load(Ferry, "built_at"), {"update_fields": ["built_at", "name"]}
    ),
    "update-fields-without-a-key": lambda: Save(
        _changed(_load(Vessel, "tonnage"), pk=None), {"update_fields": ["tonnage"]}
    ),
    "update": lambda: Save(_changed(_load(Ferry, "built_at", "licensed_at"), name="new")),
    "update-only-pk": lambda: Save(Ferry.objects.only("pk").get(pk=_load(Ferry).pk)),
    "second-link": lambda: Save(_changed(_load(Houseboat, "cabin_ptr"), name="new")),
    "second-link-and-key": lambda: Save(
        _changed(_load(Houseboat, "cabin_ptr", "cabin_id"), name="new")
    ),
    "second-link-and-key-without-a-key": lambda: Save(
        _changed(_load(Houseboat, "cabin_ptr"), cabin_id=None)
    ),
    "second-link-forced": lambda: Save(
        _gone(_load(Houseboat, "cabin_ptr", "beds")), {"force_insert": True}
    ),
    "uuid-copy": lambda: Save(_changed(_load(Invoice, "entered_at"), pk=None)),
    "uuid-copy-plain-field": lambda: Save(_changed(_load(Invoice, "note"), pk=None)),
    "uuid-copy-adding": lambda: Save(_as_new(_changed(_load(Invoice, "entered_at"), pk=None))),
    "uuid-adding": lambda: Save(_as_new(_load(Invoice, "entered_at"))),
    "uuid-adding-forced-update": lambda: Save(
        _as_new(_load(Invoice, "entered_at")), {"force_update": True}
    ),
    "uuid-gone-forced": lambda: Save(_gone(_load(Invoice, "entered_at")), {"force_insert": True}),
    "ordered-duplicate": lambda: Save(
        InvoiceLine.objects.defer("invoice", "label").get(pk=_saved(_third_line()).pk),
        {"force_insert": True},
    ),
}


def _as_new(obj: Any) -> Any:
    obj._state.adding = True
    return obj


BULKS: dict[str, Build] = {
    "empty": lambda: Bulk(Tag.objects, []),
    "without-pks": lambda: Bulk(Tag.objects, _tags("a", "b", "c")),
    "with-pks": lambda: Bulk(Tag.objects, [Tag(pk=PK, name="a"), Tag(pk=2 * PK, name="b")]),
    "mixed": lambda: Bulk(Tag.objects, [Tag(name="a"), Tag(pk=2 * PK, name="b"), Tag(name="c")]),
    "one": lambda: Bulk(Tag.objects, _tags("a")),
    "every-type": lambda: Bulk(FieldZoo.objects, [_zoo(), _zoo(binary=b"")]),
    "batches": lambda: Bulk(Tag.objects, _tags(*"abcde"), {"batch_size": 2}),
    "mixed-batches": lambda: Bulk(
        Tag.objects,
        [*_tags(*"abc"), *(Tag(pk=PK * (6 + n), name=f"n{n}") for n in range(3))],
        {"batch_size": 2},
    ),
    "batch-size-zero": lambda: Bulk(Tag.objects, _tags("a"), {"batch_size": 0}),
    "defaults": lambda: Bulk(Invoice.objects, [_invoice(0), _invoice(1, number=3)]),
    "expression": lambda: Bulk(
        Publisher.objects,
        [Publisher(name=cast(Any, Upper(Value("a"))), country="KR"), Publisher(name="b")],
    ),
    "duplicate": lambda: Bulk(Tag.objects, _tags("a", "tag-0")),
    "duplicate-in-the-second-batch": lambda: Bulk(
        Tag.objects, _tags("a", "b", "tag-0"), {"batch_size": 2}
    ),
    "ignore-conflicts": lambda: Bulk(
        Tag.objects, _tags("a", "tag-0", "b"), {"ignore_conflicts": True}
    ),
    "update-conflicts": lambda: Bulk(
        BookEdition.objects, [BookEdition(book=_book(), number=1, isbn="up")], _upsert()
    ),
    "update-conflicts-without-fields": lambda: Bulk(
        Tag.objects, _tags("a"), {"update_conflicts": True}
    ),
    "update-conflicts-on-the-pk": lambda: Bulk(
        Tag.objects,
        _tags("a"),
        {"update_conflicts": True, "update_fields": ["id"], "unique_fields": ["name"]},
    ),
    "both-conflict-options": lambda: Bulk(
        Tag.objects, _tags("a"), {"ignore_conflicts": True, "update_conflicts": True}
    ),
    "unknown-update-field": lambda: Bulk(
        Tag.objects, _tags("a"), {"update_conflicts": True, "update_fields": ["nothing"]}
    ),
    "ordered": lambda: Bulk(InvoiceLine.objects, _lines()),
    "multi-table": lambda: Bulk(Restaurant.objects, [Restaurant(name="r", serves_pizza=True)]),
    "unsaved-related-object": lambda: Bulk(Book.objects, [_with_unsaved_author()]),
    "own-save": lambda: Bulk(Article.objects, [Article(title="A B", slug="kept")]),
    "related-manager": lambda: Bulk(
        _author().books, [Book(title="t", author=_author(), price=1, pages=1)]
    ),
    "deferred": lambda: Bulk(
        Publisher.objects,
        [_deferred_publisher(), Publisher(name="b")],
        {"ignore_conflicts": True},
    ),
    "deferred-copy": lambda: Bulk(Publisher.objects, [_changed(_deferred_publisher(), pk=None)]),
    "deferred-gone": lambda: Bulk(Invoice.objects, [_gone(_load(Invoice, "note"))]),
    "deferred-ordered": lambda: Bulk(
        InvoiceLine.objects, _deferred_lines(), {"ignore_conflicts": True}
    ),
    "deferred-set-by-the-insert": lambda: Bulk(
        Invoice.objects, [_gone(_load(Invoice, "updated_at", "entered_at"))]
    ),
    "composite": lambda: Bulk(
        BookEdition.objects, [BookEdition(book=_book(), number=n, isbn=str(n)) for n in (7, 8)]
    ),
}


def _deferred_publisher() -> Publisher:
    return Publisher.objects.defer("country").order_by("pk")[0]


def _deferred_lines() -> list[InvoiceLine]:
    """Two stored lines of one invoice: no chosen pk, whose place among the keys the database makes would
    differ between the two runs."""
    _saved(_third_line())
    return list(InvoiceLine.objects.defer("invoice", "label").order_by("-pk")[:2])


def _upsert() -> dict[str, Any]:
    """The conflict target is required on PostgreSQL and refused on MySQL and MariaDB."""
    features: Any = connections[ALIAS].features
    if features.supports_update_conflicts_with_target:
        return {**UPSERT, "unique_fields": ["book", "number"]}
    return dict(UPSERT)


CASES: dict[str, Build] = {
    **{f"save-{name}": build for name, build in SAVES.items()},
    **{f"deferred-{name}": build for name, build in DEFERRED.items()},
    **{f"create-{name}": build for name, build in CREATES.items()},
    **{f"bulk-{name}": build for name, build in BULKS.items()},
}
CASE_NAMES = sorted(CASES)
UNCHANGED = [
    "deferred-copy-foreign-key",
    "deferred-gone",
    "deferred-gone-forced",
    "deferred-gone-forced-plain-field",
    "deferred-gone-middle-forced",
    "deferred-second-link-forced",
    "bulk-batch-size-zero",
    "bulk-both-conflict-options",
    "bulk-deferred-copy",
    "bulk-deferred-gone",
    "bulk-deferred-ordered",
    "bulk-duplicate",
    "bulk-duplicate-in-the-second-batch",
    "bulk-empty",
    "bulk-multi-table",
    "bulk-unknown-update-field",
    "bulk-unsaved-related-object",
    "bulk-update-conflicts-on-the-pk",
    "bulk-update-conflicts-without-fields",
    "create-duplicate",
    "create-existing-pk",
    "create-reverse-foreign-key-queryset",
    "create-reverse-one-to-one",
    "create-unknown-field",
    "save-insert-a-deferred-duplicate",
    "save-insert-duplicate",
    "save-insert-forced-by-a-stranger",
    "save-insert-forced-duplicate-pk",
    "save-null-violation",
    "save-unsaved-related-object",
    "save-update-a-deferred-field",
    "save-update-a-deferred-foreign-key",
    "save-update-an-expression-by-attname",
    "save-update-both-forced",
    "save-update-fields-and-force-insert",
    "save-update-fields-empty",
    "save-update-fields-missing-row",
    "save-update-fields-pk",
    "save-update-fields-unknown",
    "save-update-fields-unsaved",
    "save-update-forced-missing",
    "save-update-only-pk",
]
"""Cases that end in an error, write nothing or write what is there."""
CONFLICT_CASES = ["bulk-deferred", "bulk-ignore-conflicts", "bulk-update-conflicts"]
"""Django refuses what they ask for on Oracle. A new one needs a row there, in the list of
`test_the_options_for_conflicts_are_refused_as_by_django` (tests/integration/oracle/test_writes_live.py)."""
CHANGING = sorted(
    set(CASE_NAMES) - set(UNCHANGED) - set(CONFLICT_CASES if VENDOR == "oracle" else ())
)


# -- observations ----------------------------------------------------------------------------------
def _root(model_field: Any) -> Any:
    """The model whose own pk ``model_field`` holds (its own model for a pk; None: not a key)."""
    while model_field.is_relation:
        model_field = model_field.target_field
    return model_field.model if model_field.primary_key else None


def _raw_rows(tables: tuple[Any, ...]) -> dict[Any, list[dict[str, Any]]]:
    return {
        model: list(model._base_manager.order_by("pk").values(*_attnames(model)))
        for model in tables
    }


def _attnames(model: Any) -> list[str]:
    return [f.attname for f in model._meta.concrete_fields]


async def _our_raw_rows(tables: tuple[Any, ...]) -> dict[Any, list[dict[str, Any]]]:
    """The same rows read inside our block."""
    from asyncopation import aq

    return {
        model: await aq(model._base_manager.order_by("pk").values(*_attnames(model))).alist()
        for model in tables
    }


def _fixed(pk: Any) -> bool:
    """A pk a case chose: the same on both sides."""
    return pk in UUIDS if isinstance(pk, uuid.UUID) else isinstance(pk, int) and pk % PK == 0


def _pks(rows: dict[Any, list[dict[str, Any]]]) -> dict[Any, list[Any]]:
    return {
        model: [row[model._meta.pk.attname] for row in found]
        for model, found in rows.items()
        if not model._meta.is_composite_pk
    }


_NOW = dt.timedelta(minutes=10)


@dataclass
class Names:
    """Replaces what differs between two runs."""

    new: dict[Any, list[Any]]
    known: dict[Any, list[Any]]

    def value(self, model_field: Any, value: Any) -> Any:
        root = _root(model_field)
        ranks = self.new.get(root, [])
        if value in ranks:
            return f"new-{ranks.index(value)}"
        if value is not None and value not in self.known.get(root, [value]) and not _fixed(value):
            return "a new pk whose row was not kept"
        return self.plain(value)

    @staticmethod
    def plain(value: Any) -> Any:
        if isinstance(value, dt.datetime) and abs(dt.datetime.now(dt.UTC) - value) < _NOW:
            return "now"
        if hasattr(value, "resolve_expression"):
            return repr(value)
        return value

    def instance(self, obj: Any) -> dict[str, Any]:
        fields = {f.attname: f for f in obj._meta.concrete_fields}
        loaded = {k: self.value(fields[k], v) for k, v in vars(obj).items() if k in fields}
        return {
            **loaded,
            "deferred": sorted(obj.get_deferred_fields()),
            "adding": obj._state.adding,
            "db": obj._state.db,
            "password": getattr(obj, "_password", None),
            "types": {k: type(v).__name__ for k, v in vars(obj).items() if k in fields},
        }

    def rows(self, rows: dict[Any, list[dict[str, Any]]]) -> dict[str, list[Any]]:
        return {
            model._meta.label: [
                {f.attname: self.value(f, row[f.attname]) for f in model._meta.concrete_fields}
                for row in found
            ]
            for model, found in rows.items()
        }


@dataclass
class SignalLog:
    calls: list[dict[str, Any]] = field(default_factory=list)

    def pre(self, sender: Any, instance: Any, **kwargs: Any) -> None:
        self._add("pre_save", sender, instance, kwargs)

    def post(self, sender: Any, instance: Any, **kwargs: Any) -> None:
        self._add("post_save", sender, instance, kwargs)

    def _add(self, name: str, sender: Any, instance: Any, kwargs: dict[str, Any]) -> None:
        kwargs.pop("signal")
        if name == "m2m_changed":
            # A key is compared like a pk when it is one.
            kwargs["model"] = kwargs["model"]._meta.pk
        self.calls.append(
            {
                "name": name,
                "sender": sender._meta.label,
                "pk": instance._meta.is_composite_pk or instance.pk,
                "field": instance._meta.pk,
                "adding": instance._state.adding,
                **kwargs,
            }
        )

    def m2m(self, sender: Any, instance: Any, **kwargs: Any) -> None:
        self._add("m2m_changed", sender, instance, kwargs)

    def pre_delete(self, sender: Any, instance: Any, **kwargs: Any) -> None:
        self._add(
            "pre_delete", sender, instance, {**kwargs, "origin": type(kwargs["origin"]).__name__}
        )

    def post_delete(self, sender: Any, instance: Any, **kwargs: Any) -> None:
        self._add(
            "post_delete", sender, instance, {**kwargs, "origin": type(kwargs["origin"]).__name__}
        )

    def named(self, names: Names) -> list[dict[str, Any]]:
        return [_with_named_keys(call, names) for call in self._named(names)]

    def _named(self, names: Names) -> list[dict[str, Any]]:
        return [
            {**call, "field": None, "pk": names.value(call["field"], call["pk"])}
            if call["pk"] is not True
            else {**call, "field": None}
            for call in self.calls
        ]


def _with_named_keys(call: dict[str, Any], names: Names) -> dict[str, Any]:
    if call["name"] != "m2m_changed":
        return call
    keys = call["pk_set"]
    target = call["model"]
    return {
        **call,
        "model": target.model._meta.label,
        "pk_set": None
        if keys is None
        else sorted(
            repr(names.value(target, key) if isinstance(key, int) else key) for key in keys
        ),
    }


@contextlib.contextmanager
def _connected(log: SignalLog | None) -> Generator[None]:
    if log is None:
        yield
        return
    receivers: list[tuple[Any, Any]] = [
        (signals.pre_save, log.pre),
        (signals.post_save, log.post),
        (signals.m2m_changed, log.m2m),
        (signals.pre_delete, log.pre_delete),
        (signals.post_delete, log.post_delete),
    ]
    for signal, receiver in receivers:
        signal.connect(receiver, dispatch_uid="writes-live")
    try:
        yield
    finally:
        for signal, _ in receivers:
            signal.disconnect(dispatch_uid="writes-live")


@dataclass(frozen=True)
class Side:
    error: tuple[str, str] | None
    result: Any
    instances: list[dict[str, Any]]
    rows: dict[str, list[Any]]
    calls: list[dict[str, Any]]
    shapes: list[tuple[str, str | None]]


@dataclass(frozen=True)
class Pair:
    django: Side
    ours: Side
    before: dict[str, list[Any]]

    @property
    def changed(self) -> bool:
        return self.django.rows != self.before


def _describe_error(error: BaseException | None) -> tuple[str, str] | None:
    if error is None:
        return None
    # the driver's text (a failed row, a constraint) names the new pk; Django refuses an option itself
    own = isinstance(error, NotSupportedError) or not type(error).__module__.startswith(
        "django.db.utils"
    )
    text = str(error) if own else ""
    return type(error).__qualname__, text


def _side(
    call: Call,
    error: Any,
    result: Any,
    raw: dict[Any, list[dict[str, Any]]],
    known: dict[Any, list[Any]],
    log: SignalLog | None,
    sqls: Iterable[str],
) -> Side:
    names = Names(
        {m: [pk for pk in pks if pk not in known[m]] for m, pks in _pks(raw).items()}, known
    )
    # `create()` answers the object, `get_or_create()` it and whether it is new, `update()` a number.
    obj, returned = result if isinstance(result, tuple) else (result, result)
    created = [obj] if isinstance(obj, Model) else []
    if isinstance(returned, Model):
        returned = type(returned).__name__
    if isinstance(result, list):
        returned = [id(obj) for obj in result] == [id(obj) for obj in call.instances]
    return Side(
        _describe_error(error),
        returned,
        [names.instance(obj) for obj in [*call.instances, *created]],
        names.rows(raw),
        [] if log is None else log.named(names),
        [statement_shape(sql) for sql in sqls],
    )


def _django_side(
    build: Build,
    known: dict[Any, list[Any]],
    tables: tuple[Any, ...],
    *,
    receivers: bool,
    commit: bool,
) -> Side:
    log = SignalLog() if receivers else None
    result = error = None
    block = contextlib.nullcontext() if commit else transaction.atomic(using=ALIAS)
    with block:
        call = build()
        inner = contextlib.nullcontext() if commit else transaction.atomic(using=ALIAS)
        failed: list[str] = []
        with (
            connections[ALIAS].execute_wrapper(_failures(failed)),  # ty: ignore[invalid-context-manager]
            fresh_capture(ALIAS) as captured,
        ):
            try:
                with inner, _connected(log):
                    result = call.django()
            except Exception as exc:
                error = exc
        raw = _raw_rows(tables)
        if not commit:
            transaction.set_rollback(True, using=ALIAS)
    # The MySQL client keeps no text of a failed statement: Django logs "None" for it.
    sqls = [
        failed.pop(0) if query["sql"] == "None" else query["sql"]
        for query in captured.captured_queries
    ]
    return _side(call, error, result, raw, known, log, sqls if commit else _within(sqls, error))


def _failures(failed: list[str]) -> Callable[..., Any]:
    def wrapper(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        try:
            return execute(sql, params, many, context)
        except Exception:
            failed.append(sql)
            raise

    return wrapper


def _within(sqls: list[str], error: Any) -> list[str]:
    """The statements between the inner block's own savepoint statements (SAVEPOINT, then RELEASE,
    after a ROLLBACK TO when the block failed)."""
    return sqls[1:-1] if error is None else sqls[1:-2]


class _Rollback(Exception):
    pass


async def _our_side(
    build: Build,
    known: dict[Any, list[Any]],
    tables: tuple[Any, ...],
    *,
    receivers: bool,
    block: bool,
) -> Side:
    from asyncopation import async_atomic, observe

    log = SignalLog() if receivers else None
    recorder = Recorder()
    outcome: list[Any] = [None, None]
    call = await in_sync(build)

    async def run() -> None:
        with observe(recorder), _connected(log):
            try:
                outcome[0] = await call.ours()
            except Exception as exc:
                outcome[1] = exc

    raw: dict[Any, list[dict[str, Any]]] = {}
    if not block:
        await run()
        raw = await in_sync(lambda: _raw_rows(tables))
    else:
        with contextlib.suppress(_Rollback):
            async with async_atomic(ALIAS):
                with contextlib.suppress(_Rollback):
                    async with async_atomic(ALIAS):
                        await run()
                        if outcome[1] is not None:
                            raise _Rollback
                raw = await _our_raw_rows(tables)
                raise _Rollback
    return _side(call, outcome[1], outcome[0], raw, known, log, recorder.sqls)


def _warm() -> None:
    ContentType.objects.get_for_models(Author, Book)


async def compare(name: str, *, receivers: bool = False, mode: str = "autocommit") -> Pair:
    """Case ``name`` on both sides."""
    return await compare_build(CASES[name], receivers=receivers, mode=mode)


async def compare_build(
    build: Build,
    *,
    receivers: bool = False,
    mode: str = "autocommit",
    tables: tuple[Any, ...] = TABLES,
) -> Pair:
    from harness.seed import reset

    await in_sync(_warm)
    before = await in_sync(lambda: _raw_rows(tables))
    known = _pks(before)
    commit = mode == "committed"
    django = await in_sync(
        lambda: _django_side(build, known, tables, receivers=receivers, commit=commit)
    )
    if commit:
        await in_sync(reset)
        known = _pks(await in_sync(lambda: _raw_rows(tables)))
    ours = await _our_side(build, known, tables, receivers=receivers, block=mode == "in-block")
    return Pair(django, ours, Names({}, {}).rows(before))
