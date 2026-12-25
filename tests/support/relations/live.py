"""The writes of related managers beside Django's, on the live database (ADR-0021 Validation).

Each case builds one call with the sync ORM; ``tests.support.writes.live`` runs it on both sides and
compares the error, the result, the objects, the rows, the signals and the statements.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, cast

from django.db.models import prefetch_related_objects

from harness.catalog.models import (
    Admiration,
    Author,
    Book,
    Category,
    Club,
    Comment,
    Membership,
    Person,
    Publisher,
    Tag,
)
from tests.support.writes.live import WHEN, Build, Method, Pair, Side, compare_build

TABLES: tuple[Any, ...] = (
    Admiration, Author, Book, cast(Any, Book.tags).through, Category, Club, Comment, Membership, Person,
    cast(Any, Person.friends).through, Publisher, Tag,
)  # fmt: skip
_THROUGH = {
    model._meta.label
    for model in (
        Admiration,
        Membership,
        cast(Any, Book.tags).through,
        cast(Any, Person.friends).through,
    )
}


# -- the rows the cases use ------------------------------------------------------------------------
def _book(n: int = 0) -> Any:
    return Book.objects.get(title=f"book-{n}")


def _tag(n: int) -> Any:
    return Tag.objects.get(name=f"tag-{n}")


def _tagged(*numbers: int) -> Any:
    """``book-0`` with exactly these tags."""
    book = _book()
    book.tags.set([_tag(n) for n in numbers])
    return book


def _tags(*numbers: int) -> list[Any]:
    return [_tag(n) for n in numbers]


def _prefetched(obj: Any, name: str) -> Any:
    prefetch_related_objects([obj], name)
    return obj


def _people(count: int = 4) -> list[Any]:
    return [Person.objects.create(name=f"person-{n}") for n in range(count)]


def _friends() -> list[Any]:
    """Person 0 is a friend of 1 and 2."""
    people = _people()
    people[0].friends.set(people[1:3])
    return people


def _fans() -> list[Any]:
    """Person 0 admires 1 twice, 2 once, and nobody known."""
    people = _people()
    for idol in (people[1], people[1], people[2], None):
        Admiration.objects.create(fan=people[0], idol=idol)
    return people


def _clubs() -> tuple[Any, list[Any]]:
    """A person in the clubs c-0 and c-1 (closed); c-2 is open, c-3 closed."""
    person = Person.objects.create(name="member")
    clubs = [Club(code=f"c-{n}", name=f"club {n}", closed=bool(n % 2)) for n in range(4)]
    for club in clubs:
        club.save()
    for club in clubs[:2]:
        Membership.objects.create(person=person, club=club, role="old")
    return person, clubs


def _role() -> str:
    return "called"


def _parent() -> Any:
    return Category.objects.get(name="root-0")


def _child(name: str = "child-0-0") -> Any:
    return Category.objects.get(name=name)


def _author() -> Any:
    return Author.objects.get(name="author-1")


def _comments(book: Any) -> list[Any]:
    return list(book.comments.order_by("pk"))


def _comment(body: str = "new") -> Any:
    return Comment(body=body, created_at=WHEN)


def _saved_comment(book: Any) -> Any:
    return book.comments.create(body="saved", created_at=WHEN)


def _call(source: Any, method: str, /, *args: Any, objs: Any = (), **options: Any) -> Method:
    return Method(source, method, args, options, list(objs))


def _on(objs: Any, source: Any, method: str, /, *args: Any, **options: Any) -> Method:
    """A call whose objects are compared afterwards."""
    return Method(source, method, args, options, list(objs))


def _add_to_club(*picked: int, **options: Any) -> Method:
    person, clubs = _clubs()
    return _call(person.clubs, "add", *(clubs[n] for n in picked), **options)


def _in_clubs(method: str, /, *args: Any, **options: Any) -> Method:
    person, _ = _clubs()
    return _call(person.clubs, method, *args, **options)


def _club_method(name: str, *picked: int, **options: Any) -> Method:
    person, clubs = _clubs()
    return _call(person.clubs, name, *(clubs[n] for n in picked), **options)


def _set_clubs(*picked: int, **options: Any) -> Method:
    person, clubs = _clubs()
    return _call(person.clubs, "set", [clubs[n] for n in picked], **options)


def _with_people(people: list[Any], attribute: str, name: str, *picked: int) -> Method:
    return _call(getattr(people[0], attribute), name, *(people[n] for n in picked))


def _set_people(people: list[Any], attribute: str, *picked: int, **options: Any) -> Method:
    return _call(getattr(people[0], attribute), "set", [people[n] for n in picked], **options)


def _children(name: str, *children: Any, **options: Any) -> Method:
    return _on(children, _parent().children, name, *children, **options)


def _set_children(*children: Any, **options: Any) -> Method:
    return _on(children, _parent().children, "set", list(children), **options)


def _of_author(name: str, *books: Any, **options: Any) -> Method:
    return _on(books, _author().books, name, *books, **options)


def _new_book() -> Any:
    return Book(title="new", price="1.50", pages=1)


def _commented(name: str, *picked: int, **options: Any) -> Method:
    book = _book()
    _saved_comment(book)
    comments = _comments(book)
    return _call(book.comments, name, *(comments[n] for n in picked), **options)


def _of_club(name: str, *, member: bool, bulk: bool = True) -> Method:
    """A reverse foreign key that refers to a unique field, not to the primary key."""
    person, clubs = _clubs()
    mine = Membership.objects.get(person=person, club=clubs[0])
    return _on([mine], clubs[0 if member else 2].membership_set, name, mine, bulk=bulk)


def _of_prefetched(obj: Any, relation: str, name: str, /, *args: Any, **options: Any) -> Method:
    return _call(getattr(_prefetched(obj, relation), relation), name, *args, **options)


def _set_comments(*, keep: bool, **options: Any) -> Method:
    book, other = _book(), _book(1)
    _saved_comment(book)
    objs = [*(_comments(book)[:1] if keep else []), _saved_comment(other)]
    return _on(objs, book.comments, "set", objs, **options)


MANY: dict[str, Build] = {
    "add": lambda: _call(_tagged(0, 1).tags, "add", _tag(5)),
    "add-several": lambda: _call(_tagged(0, 1).tags, "add", *_tags(5, 6, 1)),
    "add-present": lambda: _call(_tagged(0, 1).tags, "add", *_tags(0, 1)),
    "add-twice-the-same": lambda: _call(_tagged(0).tags, "add", *_tags(5, 5)),
    "add-nothing": lambda: _call(_tagged(0).tags, "add"),
    "add-a-key": lambda: _call(_tagged(0).tags, "add", _tag(5).pk),
    "add-a-key-as-text": lambda: _call(_tagged(0).tags, "add", str(_tag(5).pk)),
    "add-a-bad-key": lambda: _call(_tagged(0).tags, "add", "five"),
    "add-a-missing-key": lambda: _call(_tagged(0).tags, "add", 123_000_000),
    "add-another-model": lambda: _call(_tagged(0).tags, "add", _author()),
    "add-unsaved": lambda: _call(_tagged(0).tags, "add", Tag(name="unsaved")),
    "add-from-the-other-side": lambda: _call(_tag(0).books, "add", _book(), _book(1)),
    "add-prefetched": lambda: _call(_prefetched(_tagged(0), "tags").tags, "add", _tag(5)),
    "add-through-defaults-of-an-automatic-table": lambda: _call(
        _tagged(0).tags, "add", _tag(5), through_defaults={"nothing": 1}
    ),
    "add-a-wrong-option": lambda: _call(_tagged(0).tags, "add", _tag(5), through_defaults={}),
    "add-a-friend": lambda: _with_people(_friends(), "friends", "add", 3),
    "add-a-present-friend": lambda: _with_people(_friends(), "friends", "add", 1, 3),
    "add-oneself": lambda: _with_people(_friends(), "friends", "add", 0),
    "add-an-idol": lambda: _with_people(_fans(), "admires", "add", 1, 3),
    "add-a-fan": lambda: _with_people(_fans(), "admirers", "add", 1, 3),
    "add-to-a-club": lambda: _add_to_club(2, through_defaults={"role": "new"}),
    "add-to-a-club-with-a-callable": lambda: _add_to_club(2, 0, through_defaults={"role": _role}),
    "add-to-a-club-by-its-code": lambda: _in_clubs("add", "c-2", through_defaults={"role": "r"}),
    "add-to-a-closed-club": lambda: _add_to_club(3, through_defaults={"role": "new"}),
    "add-to-a-club-without-a-role": lambda: _add_to_club(2),
    "add-an-unknown-default": lambda: _add_to_club(2, through_defaults={"nothing": 1}),
    "remove": lambda: _call(_tagged(0, 1, 2).tags, "remove", _tag(1)),
    "remove-several": lambda: _call(_tagged(0, 1, 2).tags, "remove", *_tags(1, 2, 7)),
    "remove-absent": lambda: _call(_tagged(0).tags, "remove", _tag(7)),
    "remove-nothing": lambda: _call(_tagged(0).tags, "remove"),
    "remove-a-key": lambda: _call(_tagged(0, 1).tags, "remove", _tag(1).pk),
    "remove-a-key-as-text": lambda: _call(_tagged(0, 1).tags, "remove", str(_tag(1).pk)),
    "remove-from-the-other-side": lambda: _call(_tag(0).books, "remove", _book()),
    "remove-a-friend": lambda: _with_people(_friends(), "friends", "remove", 1),
    "remove-the-friend": lambda: _call((p := _friends())[1].friends, "remove", p[0]),
    "remove-an-idol": lambda: _with_people(_fans(), "admires", "remove", 1),
    "remove-from-a-club": lambda: _club_method("remove", 0),
    "remove-from-a-closed-club": lambda: _club_method("remove", 1),
    "remove-from-clubs-by-code": lambda: _in_clubs("remove", "c-0", "c-1"),
    "clear": lambda: _call(_tagged(0, 1).tags, "clear"),
    "clear-empty": lambda: _call(_tagged().tags, "clear"),
    "clear-from-the-other-side": lambda: _call(_tag(0).books, "clear"),
    "clear-friends": lambda: _call(_friends()[0].friends, "clear"),
    "clear-idols": lambda: _call(_fans()[0].admires, "clear"),
    "clear-clubs": lambda: _in_clubs("clear"),
    "set": lambda: _call(_tagged(0, 1, 2).tags, "set", _tags(1, 5)),
    "set-the-same": lambda: _call(_tagged(0, 1).tags, "set", _tags(1, 0)),
    "set-nothing": lambda: _call(_tagged(0, 1).tags, "set", []),
    "set-keys": lambda: _call(_tagged(0, 1).tags, "set", [_tag(1).pk, str(_tag(5).pk)]),
    "set-a-queryset": lambda: _call(
        _tagged(0, 1).tags, "set", Tag.objects.filter(name__in=["tag-1", "tag-5"])
    ),
    "set-its-own-queryset": lambda: (
        lambda book: _call(book.tags, "set", book.tags.filter(name="tag-1"), clear=True)
    )(_tagged(0, 1)),
    "set-a-queryset-of-keys": lambda: _call(
        _tagged(0, 1).tags, "set", Tag.objects.filter(name="tag-5").values_list("pk", flat=True)
    ),
    "set-clear": lambda: _call(_tagged(0, 1).tags, "set", _tags(1, 5), clear=True),
    "set-prefetched": lambda: _call(_prefetched(_tagged(0, 1), "tags").tags, "set", _tags(5)),
    "set-clear-prefetched": lambda: _of_prefetched(
        _tagged(0, 1), "tags", "set", _tags(5), clear=True
    ),
    "remove-prefetched": lambda: _of_prefetched(_tagged(0, 1), "tags", "remove", _tag(1)),
    "clear-prefetched": lambda: _of_prefetched(_tagged(0, 1), "tags", "clear"),
    "set-a-generator": lambda: _call(_tagged(0, 1).tags, "set", (tag for tag in _tags(5, 5))),
    "set-unsaved": lambda: _call(_tagged(0, 1).tags, "set", [Tag(name="unsaved")]),
    "set-no-iterable": lambda: _call(_tagged(0).tags, "set", 5),
    "set-friends": lambda: _set_people(_friends(), "friends", 2, 3),
    "set-friends-clear": lambda: _set_people(_friends(), "friends", 2, 3, clear=True),
    "set-idols": lambda: _set_people(_fans(), "admires", 1, 3),
    "set-clubs": lambda: _set_clubs(1, 2, through_defaults={"role": "new"}),
    "set-clubs-clear": lambda: _set_clubs(0, 2, clear=True, through_defaults={"role": "new"}),
    "create": lambda: _call(_tagged(0).tags, "create", name="made"),
    "create-prefetched": lambda: _call(_prefetched(_tagged(0), "tags").tags, "create", name="made"),
    "create-a-duplicate": lambda: _call(_tagged(0).tags, "create", name="tag-0"),
    "create-a-friend": lambda: _call(_friends()[0].friends, "create", name="made"),
    "create-a-club": lambda: _in_clubs("create", code="new", through_defaults={"role": "founder"}),
    "create-a-club-without-a-role": lambda: _in_clubs("create", code="new"),
    "get-or-create-related": lambda: _call(_tagged(0).tags, "get_or_create", name="tag-0"),
    "get-or-create-new": lambda: _call(_tagged(0).tags, "get_or_create", name="made"),
    "get-or-create-unrelated": lambda: _call(_tagged(0).tags, "get_or_create", name="tag-5"),
    "get-or-create-a-club": lambda: _in_clubs(
        "get_or_create", code="new", defaults={"name": "n"}, through_defaults={"role": "founder"}
    ),
    "update-or-create-related": lambda: _in_clubs(
        "update_or_create", code="c-0", defaults={"name": "renamed"}
    ),
    "update-or-create-new": lambda: _in_clubs(
        "update_or_create",
        code="new",
        defaults={"name": "x"},
        create_defaults={"name": "y"},
        through_defaults={"role": "founder"},
    ),
}
REVERSE: dict[str, Build] = {
    "add": lambda: _children("add", _child("root-1")),
    "add-several": lambda: _children("add", _child("root-1"), _child("child-1-0")),
    "add-nothing": lambda: _children("add"),
    "add-unsaved": lambda: _children("add", Category(name="new")),
    "add-another-model": lambda: _children("add", _tag(0)),
    "add-saving": lambda: _children("add", Category(name="new"), _child("root-1"), bulk=False),
    "add-saving-another-model": lambda: _children("add", Category(name="new"), _tag(0), bulk=False),
    "add-prefetched": lambda: _call(
        _prefetched(_parent(), "children").children, "add", _child("root-1")
    ),
    "add-to-a-key-that-is-not-nullable": lambda: _of_author("add", _book()),
    "add-saving-to-a-key-that-is-not-nullable": lambda: _of_author("add", _new_book(), bulk=False),
    "remove": lambda: _children("remove", _child()),
    "remove-nothing": lambda: _children("remove"),
    "remove-unrelated": lambda: _children("remove", _child("root-1")),
    "remove-another-model": lambda: _children("remove", _tag(0)),
    "remove-saving": lambda: _children("remove", _child(), bulk=False),
    "remove-prefetched": lambda: _call(
        _prefetched(_parent(), "children").children, "remove", _child()
    ),
    "clear": lambda: _children("clear"),
    "clear-saving": lambda: _children("clear", bulk=False),
    "set": lambda: _set_children(_child(), _child("root-1")),
    "set-clear": lambda: _set_children(_child(), _child("root-1"), clear=True),
    "set-saving": lambda: _set_children(_child(), Category(name="new"), bulk=False),
    "set-saving-clear": lambda: _set_children(_child("root-1"), bulk=False, clear=True),
    "set-nothing": lambda: _set_children(),
    "set-a-queryset": lambda: _call(
        _parent().children, "set", Category.objects.filter(name__in=["root-1", "child-0-0"])
    ),
    "clear-prefetched": lambda: _of_prefetched(_parent(), "children", "clear"),
    "clear-saving-prefetched": lambda: _of_prefetched(_parent(), "children", "clear", bulk=False),
    "set-prefetched": lambda: _of_prefetched(_parent(), "children", "set", [_child("root-1")]),
    "set-clear-prefetched": lambda: _of_prefetched(
        _parent(), "children", "set", [_child("root-1")], clear=True
    ),
    "add-by-a-unique-field": lambda: _of_club("add", member=False),
    "add-saving-by-a-unique-field": lambda: _of_club("add", member=False, bulk=False),
    "set-on-a-key-that-is-not-nullable": lambda: _call(_author().books, "set", [_book()]),
    "set-unsaved": lambda: _set_children(Category(name="new")),
}
GENERIC: dict[str, Build] = {
    "add": lambda: _on(objs := [_saved_comment(_book(1))], _book().comments, "add", *objs),
    "add-unsaved": lambda: _on(objs := [_comment()], _book().comments, "add", *objs),
    "add-saving": lambda: _on(objs := [_comment()], _book().comments, "add", *objs, bulk=False),
    "add-saving-another-model": lambda: _call(_book().comments, "add", _tag(0), bulk=False),
    "add-another-model": lambda: _call(_book().comments, "add", _tag(0)),
    "add-prefetched": lambda: _call(
        _prefetched(_book(), "comments").comments, "add", _saved_comment(_book(1))
    ),
    "remove": lambda: _commented("remove", 0),
    "remove-nothing": lambda: _commented("remove"),
    "remove-one-by-one": lambda: _commented("remove", 0, 1, bulk=False),
    "remove-of-another": lambda: _call(_book().comments, "remove", _comments(_book(1))[0]),
    "clear": lambda: _commented("clear"),
    "clear-one-by-one": lambda: _commented("clear", bulk=False),
    "set": lambda: _set_comments(keep=True),
    "set-clear": lambda: _set_comments(keep=False, clear=True),
    "set-saving": lambda: _set_comments(keep=True, bulk=False),
    "set-nothing": lambda: _call(_book().comments, "set", []),
    "remove-prefetched": lambda: _of_prefetched(
        (book := _book()), "comments", "remove", _comments(book)[0]
    ),
    "clear-prefetched": lambda: _of_prefetched(_book(), "comments", "clear"),
    "set-prefetched": lambda: _of_prefetched(
        _book(), "comments", "set", [_saved_comment(_book(1))]
    ),
}
CASES: dict[str, Build] = {
    **{f"many-{name}": build for name, build in MANY.items()},
    **{f"reverse-{name}": build for name, build in REVERSE.items()},
    **{f"generic-{name}": build for name, build in GENERIC.items()},
}
CASE_NAMES = sorted(CASES)
CHECKED_AT_COMMIT = {"many-add-a-missing-key"}
"""PostgreSQL checks a foreign key at COMMIT, and Django's side of an autocommit comparison is rolled back."""
AUTOCOMMIT = [name for name in CASE_NAMES if name not in CHECKED_AT_COMMIT]


async def compare(name: str, *, receivers: bool = False, mode: str = "autocommit") -> Pair:
    """Case ``name`` on both sides."""
    pair = await compare_build(CASES[name], receivers=receivers, mode=mode, tables=TABLES)
    return replace(pair, django=_unordered(pair.django), ours=_unordered(pair.ours))


def _unordered(side: Side) -> Side:
    """The rows of the through tables without their own pk, in a fixed order: Django inserts them in the
    order of a set of keys, and the keys of new objects differ between the two runs."""
    return replace(
        side,
        rows={
            label: sorted(({**row, "id": None} for row in rows), key=repr)
            if label in _THROUGH
            else rows
            for label, rows in side.rows.items()
        },
    )


def without_pks(error: tuple[str, str] | None) -> tuple[str, str] | None:
    """The type and the message of an error; the rows of two sides that both commit have different pks."""
    return None if error is None else (error[0], re.sub(r"\(\d+\)", "(pk)", error[1]))
