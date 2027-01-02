"""Deterministic seed dataset shared by integration tests, e2e and benchmarks.

The same SEED always produces the same rows. Changing any size changes test expectations,
so keep `EXPECTED_COUNTS` in sync.

CLI (prepares a standalone database for bench/e2e):
    uv run python -m harness.seed --create-database --create   # database + tables + seed
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import random
import uuid
from collections.abc import Iterable
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from django.apps import apps
from django.db import connection, models, transaction

if TYPE_CHECKING:
    from harness.catalog.models import Author, FieldZoo

SEED = 20261124
N_PUBLISHERS = 5
N_AUTHORS = 20
N_BOOKS = 100
N_TAGS = 10
# Book i gets 1 + i % 3 editions: 34 * 1 + 33 * 2 + 33 * 3. A literal on purpose, so the row-count
# test checks the seed against an independent number instead of its own formula.
N_EDITIONS = 199
# Literals too: 3 roots + 2 children of each of the first two roots + 2 grandchildren; 6 places,
# 3 of them restaurants (`_RESTAURANTS`).
N_CATEGORIES = 9
N_PLACES = 6
N_RESTAURANTS = 3
# The on_delete coverage models (#22, `_seed_ondelete`), literals as well: 6 hubs plus the two
# fallbacks; 2 + 2 + 3 + 120 spokes on hubs 0, 1, 2, 5 (hub 5 crosses the 100-pk chunk of
# `delete_batch`) plus one without a hub; a rim on each spoke of hubs 0-2 and on the first three of
# hub 5; 3 artists with 5 albums, 2 songs per album plus one song of artist 2 on album 0 (it
# RESTRICTs the deletion of artist 0's albums); a note on guard g-0 and one on song-cross (album
# 0), so Django defers the guards and songs it loads; 2 markets with 3 kiosks, one more plain venue;
# 3 database hubs plus the fallback.
N_HUBS = 8
N_SPOKES = 128
N_RIMS = 10
N_SONGS = 11
N_DB_HUBS = 4
# 6 reviews, 2 of them (`_DANGLING_REVIEWS`) of a Book that does not exist.
N_REVIEWS = 6
# A passport for every author but those with `i % 3 == 1` (1, 4, ..., 19: 7 of 20).
N_PASSPORTS = 13

EXPECTED_COUNTS = {
    "Publisher": N_PUBLISHERS,
    "Author": N_AUTHORS,
    "AuthorProfile": N_AUTHORS // 2,
    "Tag": N_TAGS,
    "Book": N_BOOKS,
    "BookEdition": N_EDITIONS,
    "Comment": N_BOOKS + N_AUTHORS,
    "FieldZoo": 4,
    "Category": N_CATEGORIES,
    "Place": N_PLACES,  # including the restaurants (multi-table inheritance: one parent row each)
    "Restaurant": N_RESTAURANTS,
    "Hub": N_HUBS,
    "Spoke": N_SPOKES,
    "Rim": N_RIMS,
    "Guard": 3,
    "GuardNote": 1,
    "Fallback": 3,
    "Loose": 3,
    "Artist": 3,
    "Album": 5,
    "Song": N_SONGS,
    "SongNote": 1,
    "Venue": 4,  # including the kiosks (multi-table inheritance)
    "Market": 2,
    "Kiosk": 3,
    "DbHub": N_DB_HUBS,
    "DbChild": 3,
    "DbGrandchild": 2,
    "DbNullable": 2,
    "Review": N_REVIEWS,
    "Passport": N_PASSPORTS,
    # write coverage (#20): created by the tests that need them
    "Invoice": 0,
    "InvoiceLine": 0,
    "Meter": 0,
    "Vessel": 0,
    "Ship": 0,
    "Ferry": 0,
    "Cabin": 0,
    "Houseboat": 0,
    "Stall": 0,
    "Article": 0,
    "Member": 0,
    # relation writes (#129): the same
    "Club": 0,
    "Person": 0,
    "Admiration": 0,
    "Membership": 0,
    # deletions that run code of the project (#132): the same
    "Account": 0,
    "Post": 0,
    "Reply": 0,
    "Vote": 0,
    "Touched": 0,
    "SoftNote": 0,
}
PG_EXPECTED_COUNTS = {"PgFieldZoo": 4, "DbDefaultChild": 2}  # harness.pgcatalog, PostgreSQL only

_EPOCH = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
# A `FloatField` is a NUMBER on Oracle, which ends below 1e126.
_LARGEST_FLOAT = 1e125 if connection.vendor == "oracle" else 1.7976931348623157e308


def _bulk_create[M: models.Model](model: type[M], objs: Iterable[M]) -> list[M]:
    """bulk_create that always returns saved rows with primary keys.

    MySQL has no RETURNING, so bulk_create() leaves pks unset there (MariaDB and PostgreSQL
    return them). Seeding always starts from empty tables, so re-reading in pk order yields the
    rows in insertion order.
    """
    created = model._default_manager.bulk_create(objs)
    if connection.features.can_return_rows_from_bulk_insert:  # ty: ignore[missing-attribute] - missing from django-types
        return created
    return list(model._default_manager.order_by("pk"))


def seed() -> None:
    """Insert the dataset. Caller must ensure tables are empty."""
    from django.contrib.contenttypes.models import ContentType

    from harness.catalog.models import (
        Author,
        AuthorProfile,
        Book,
        BookEdition,
        Comment,
        FieldZoo,
        Publisher,
        Tag,
    )

    rnd = random.Random(SEED)
    with transaction.atomic():
        publishers = _bulk_create(
            Publisher,
            [
                Publisher(name=f"publisher-{i}", country=rnd.choice(["KR", "US", "FR", "JP"]))
                for i in range(N_PUBLISHERS)
            ],
        )
        authors = _bulk_create(
            Author,
            [
                Author(
                    name=f"author-{i}",
                    email=f"author-{i}@example.com",
                    birth_date=None if i % 7 == 0 else dt.date(1950 + i, 1 + i % 12, 1 + i % 28),
                    publisher=None if i % 9 == 0 else publishers[i % N_PUBLISHERS],
                )
                for i in range(N_AUTHORS)
            ],
        )
        AuthorProfile.objects.bulk_create(
            AuthorProfile(author=a, bio=f"bio of {a.name} ✍️", website=f"https://{a.name}.example")
            for a in authors[::2]
        )
        tags = _bulk_create(Tag, (Tag(name=f"tag-{i}") for i in range(N_TAGS)))
        books = _bulk_create(
            Book,
            [
                Book(
                    title=f"book-{i}",
                    author=authors[rnd.randrange(N_AUTHORS)],
                    price=Decimal(rnd.randrange(100, 100_000)) / 100,
                    pages=rnd.randrange(50, 1200),
                    published=i % 3 != 0,
                    published_at=None
                    if i % 3 == 0
                    else _EPOCH + dt.timedelta(hours=rnd.randrange(10_000)),
                    metadata={"edition": 1 + i % 4, "langs": ["ko", "en"][: 1 + i % 2]},
                )
                for i in range(N_BOOKS)
            ],
        )
        Book.tags.through.objects.bulk_create(
            Book.tags.through(book=b, tag=t)
            for b in books
            for t in rnd.sample(tags, k=rnd.randrange(0, 4))
        )
        book_ct = ContentType.objects.get_for_model(Book)
        author_ct = ContentType.objects.get_for_model(Author)
        Comment.objects.bulk_create(
            [
                *(
                    Comment(
                        content_type=book_ct,
                        object_id=b.pk,
                        body=f"on {b.title}",
                        created_at=_EPOCH,
                    )
                    for b in books
                ),
                *(
                    Comment(
                        content_type=author_ct,
                        object_id=a.pk,
                        body=f"on {a.name}",
                        created_at=_EPOCH,
                    )
                    for a in authors
                ),
            ]
        )
        FieldZoo.objects.bulk_create(_field_zoo_rows())
        if apps.is_installed("harness.pgcatalog"):
            _seed_pgcatalog()
        # Deterministic without `rnd`: drawing from it here would shift later seed data.
        BookEdition.objects.bulk_create(
            BookEdition(
                book=book,
                number=number,
                isbn=f"978{i:08d}{number:02d}",
                released=None if i % 5 == 0 else _EPOCH.date() + dt.timedelta(days=i * 7 + number),
            )
            for i, book in enumerate(books)
            for number in range(1, 2 + i % 3)
        )
        _seed_categories()
        _seed_places(authors)
        _seed_ondelete()
        _seed_reviews(books)
        _seed_passports(authors)


def _seed_categories() -> None:
    """Three roots (the last without children), two children under each of the first two roots
    and two grandchildren under the first child: 9 rows, deterministic (no `rnd`)."""
    from harness.catalog.models import Category

    roots = [Category.objects.create(name=f"root-{i}") for i in range(3)]
    children = [
        Category.objects.create(name=f"child-{i}-{j}", parent=root)
        for i, root in enumerate(roots[:2])
        for j in range(2)
    ]
    for k in range(2):
        Category.objects.create(name=f"grandchild-{k}", parent=children[0])


_RESTAURANTS = {1, 3, 4}  # places that also have a Restaurant row


def _seed_places(authors: list[Author]) -> None:
    """`N_PLACES` places, `N_RESTAURANTS` of them restaurants (multi-table inheritance cannot be
    bulk-created); `owner` is NULL for every third place (one restaurant included). Deterministic
    (no `rnd`)."""
    from harness.catalog.models import Place, Restaurant

    for i in range(N_PLACES):
        fields = {"name": f"place-{i}", "owner": None if i % 3 == 0 else authors[i]}
        if i in _RESTAURANTS:
            Restaurant.objects.create(
                **fields, serves_pizza=i % 2 == 0, seats=None if i == 4 else 20 + i
            )
        else:
            Place.objects.create(**fields)


def _seed_ondelete() -> None:
    """The on_delete coverage rows (#22): deterministic (no `rnd`); see the `N_*` literals."""
    from harness.catalog.models import (
        DB_HUB_FALLBACK,
        HUB_FALLBACK_DEFAULT,
        HUB_FALLBACK_SET,
        Album,
        Artist,
        DbChild,
        DbGrandchild,
        DbHub,
        DbNullable,
        Fallback,
        Guard,
        GuardNote,
        Hub,
        Kiosk,
        Loose,
        Market,
        Rim,
        Song,
        SongNote,
        Spoke,
        Venue,
    )

    # The fallbacks after the bulk insert: on MySQL `_bulk_create` re-reads every row in pk order.
    hubs = _bulk_create(Hub, [Hub(name=f"hub-{i}") for i in range(6)])
    Hub.objects.create(pk=HUB_FALLBACK_DEFAULT, name="fallback-default")
    Hub.objects.create(pk=HUB_FALLBACK_SET, name="fallback-set")
    spoke_counts = {0: 2, 1: 2, 2: 3, 5: 120}
    spokes = _bulk_create(
        Spoke,
        [
            *(
                Spoke(hub=hubs[h], position=n)
                for h, count in spoke_counts.items()
                for n in range(count)
            ),
            Spoke(hub=None, position=0),
        ],
    )
    on_hub_5 = [spoke for spoke in spokes if spoke.hub_id == hubs[5].pk]
    with_rims = [spoke for spoke in spokes if spoke.hub_id in {h.pk for h in hubs[:3]}]
    Rim.objects.bulk_create(
        Rim(spoke=spoke, label=f"rim-{i}") for i, spoke in enumerate(with_rims + on_hub_5[:3])
    )
    guards = _bulk_create(
        Guard,
        [
            Guard(hub=hubs[0], label="g-0"),
            Guard(hub=hubs[1], label="g-1"),
            Guard(hub=hubs[1], label="g-2"),
        ],
    )
    GuardNote.objects.create(guard=guards[0], label="gn-0")
    Fallback.objects.bulk_create(
        [
            Fallback(nulled=hubs[2], defaulted=hubs[3], set_to=hubs[4], label="f-0"),
            Fallback(nulled=hubs[3], defaulted=hubs[2], set_to=hubs[2], label="f-1"),
            Fallback(nulled=None, defaulted=hubs[4], set_to=hubs[3], label="f-2"),
        ]
    )
    Loose.objects.bulk_create(
        [
            Loose(hub=hubs[3], label="l-0"),
            Loose(hub=hubs[3], label="l-1"),
            Loose(hub=hubs[4], label="l-2"),
        ]
    )
    artists = _bulk_create(Artist, [Artist(name=f"artist-{i}") for i in range(3)])
    album_artists = [0, 0, 1, 1, 2]
    albums = _bulk_create(
        Album, [Album(artist=artists[a], title=f"album-{i}") for i, a in enumerate(album_artists)]
    )
    songs = _bulk_create(
        Song,
        [
            *(
                Song(artist=album.artist, album=album, title=f"song-{i}-{n}")
                for i, album in enumerate(albums)
                for n in range(2)
            ),
            Song(artist=artists[2], album=albums[0], title="song-cross"),
        ],
    )
    SongNote.objects.create(song=songs[-1], label="sn-0")  # song-cross (album 0, artist 2)
    markets = _bulk_create(Market, [Market(name=f"market-{i}") for i in range(2)])
    for i, market in enumerate([markets[0], markets[0], markets[1]]):
        Kiosk.objects.create(name=f"kiosk-{i}", market=market)
    Venue.objects.create(name="venue-plain")
    db_hubs = _bulk_create(DbHub, [DbHub(name=f"db-hub-{i}") for i in range(3)])
    DbHub.objects.create(pk=DB_HUB_FALLBACK, name="db-fallback")
    children = _bulk_create(
        DbChild,
        [
            DbChild(hub=db_hubs[0], label="c-0"),
            DbChild(hub=db_hubs[0], label="c-1"),
            DbChild(hub=db_hubs[1], label="c-2"),
        ],
    )
    DbGrandchild.objects.bulk_create(
        [
            DbGrandchild(child=children[0], label="gc-0"),
            DbGrandchild(child=children[1], label="gc-1"),
        ]
    )
    DbNullable.objects.bulk_create(
        [DbNullable(hub=db_hubs[0], label="n-0"), DbNullable(hub=db_hubs[1], label="n-1")]
    )
    if apps.is_installed("harness.pgcatalog"):
        from harness.pgcatalog.models import DbDefaultChild

        DbDefaultChild.objects.bulk_create(
            [
                DbDefaultChild(hub=db_hubs[0], label="d-0"),
                DbDefaultChild(hub=db_hubs[2], label="d-1"),
            ]
        )


_DANGLING_REVIEWS = {1, 4}  # reviews whose book does not exist
MISSING_BOOK_ID = 10**9


def _seed_reviews(books: list[Any]) -> None:
    """`N_REVIEWS` reviews of the first books, the `_DANGLING_REVIEWS` ones pointing at
    `MISSING_BOOK_ID` (the FK has no database constraint). Deterministic (no `rnd`)."""
    from harness.catalog.models import Review

    Review.objects.bulk_create(
        Review(
            book_id=MISSING_BOOK_ID if i in _DANGLING_REVIEWS else books[i % 3].pk,
            rating=1 + i % 5,
        )
        for i in range(N_REVIEWS)
    )


def _seed_passports(authors: list[Author]) -> None:
    """A passport (one-to-one by email) for each author but every third from the second, so
    `author.passport` is missing for some. Deterministic (no `rnd`)."""
    from harness.catalog.models import Passport

    Passport.objects.bulk_create(
        Passport(author=author, number=f"P{i:04d}")
        for i, author in enumerate(authors)
        if i % 3 != 1
    )


def _field_zoo_rows() -> list[FieldZoo]:
    from harness.catalog.models import FieldZoo

    base = {
        "small": 0, "integer": 0, "big": 0, "positive": 0, "floating": 0.0,
        "decimal": Decimal("0"), "boolean": False, "nullable_boolean": None,
        "date": dt.date(2026, 1, 1), "datetime": _EPOCH, "time": dt.time(0, 0),
        "duration": dt.timedelta(0), "json": None, "binary": b"", "slug": "zero",
        "ip": "127.0.0.1", "nullable_char": None,
    }  # fmt: skip
    return [
        FieldZoo(char="zero", text="", uuid=uuid.UUID(int=0), **base),
        FieldZoo(
            char="max", text="x" * 5000, uuid=uuid.UUID(int=2**128 - 1),
            **base | {
                "small": 32767, "integer": 2**31 - 1, "big": 2**63 - 1, "positive": 2**31 - 1,
                "floating": _LARGEST_FLOAT, "decimal": Decimal("99999999999999.999999"),
                "boolean": True, "nullable_boolean": True,
                "datetime": dt.datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=dt.UTC),
                "time": dt.time(23, 59, 59, 999999), "duration": dt.timedelta(days=999_999),
                "json": {"nested": {"list": [1, 2.5, None, True, "s"]}}, "binary": bytes(range(256)),
                "ip": "2001:db8::1", "nullable_char": "set", "file": "zoo/max.txt",
            },
        ),
        FieldZoo(
            char="negative", text="음수 ✓", uuid=uuid.UUID(int=1),
            **base | {
                "small": -32768, "integer": -(2**31), "big": -(2**63), "floating": -0.5,
                "decimal": Decimal("-0.000001"), "nullable_boolean": False,
                "duration": dt.timedelta(microseconds=-1), "json": [], "binary": b"\x00",
            },
        ),
        FieldZoo(
            char="json-scalars", text="\n\t", uuid=uuid.UUID(int=2),
            **base | {"json": "string", "time": dt.time(12, 0, 0, 1)},
        ),
    ]  # fmt: skip


def _seed_pgcatalog() -> None:
    from harness.pgcatalog.models import PgFieldZoo

    PgFieldZoo.objects.bulk_create(
        [
            PgFieldZoo(hstore={}, nullable_hstore=None, citext=""),  # empty containers
            PgFieldZoo(
                hstore={"a": "1", "b": None},
                nullable_hstore=None,
                hstore_list=[{"k": "v"}, {}],
                citext="MiXeD",
                citext_list=["Alpha", "beta"],
            ),
            PgFieldZoo(
                hstore={"한글": "값 ✓", 'q"uote': "c,o=>m\\a", "": ""},
                nullable_hstore={},
                hstore_list=[{"x": None}],
                citext="",
                citext_list=[],
            ),
            PgFieldZoo(
                hstore={"NULL": "null", "space key": " padded "},
                nullable_hstore={"only": None},
                hstore_list=[],
                citext="ÄÖÜ",
                citext_list=["a,b", '"q"'],
            ),
        ]
    )


def reset() -> None:
    """Delete everything and seed again (used after tests that write)."""
    from harness.catalog.models import (
        Author,
        BookEdition,
        Category,
        Comment,
        FieldZoo,
        Order,
        Passport,
        Place,
        Publisher,
        Review,
        Tag,
    )

    with transaction.atomic():
        _reset_writes()
        _reset_ondelete()
        Review.objects.all().delete()  # no database constraint: nothing cascades to it
        Passport.objects.all().delete()
        Category.objects.all().delete()
        Place.objects.all().delete()  # cascades to the restaurants
        Order.objects.all().delete()
        BookEdition.objects.all().delete()
        Author.objects.all().delete()  # cascades to books, profiles, through rows
        Publisher.objects.all().delete()
        Tag.objects.all().delete()
        FieldZoo.objects.all().delete()
        Comment.objects.all().delete()
        if apps.is_installed("harness.pgcatalog"):
            from harness.pgcatalog.models import PgFieldZoo

            PgFieldZoo.objects.all().delete()
    seed()


def _reset_writes() -> None:
    """Delete the write coverage rows; the seed has none."""
    from harness.catalog.models import (
        Account,
        Article,
        Cabin,
        Club,
        Invoice,
        Member,
        Meter,
        Person,
        Post,
        Reply,
        SoftNote,
        Stall,
        Touched,
        Vessel,
        Vote,
    )

    for model in (Post, Reply, Vote, Touched, SoftNote, Account):  # no handler finds a row
        models.QuerySet(model).delete()

    Invoice.objects.all().delete()  # cascades to the lines
    Meter.objects.all().delete()
    Vessel.objects.all().delete()  # cascades to the ships, ferries and houseboats
    Cabin.objects.all().delete()
    Stall.objects.all().delete()
    Article.objects.all().delete()
    Member.objects.all().delete()
    Person.objects.all().delete()  # cascades to the through rows
    models.QuerySet(Club).delete()  # the default manager hides the closed ones


def _reset_ondelete() -> None:
    """Delete the on_delete coverage rows in an order no handler objects to (the PROTECT guards,
    the fallbacks and the RESTRICT songs first, each cascading to its notes; the database cascades
    the `Db*` children)."""
    from harness.catalog.models import (
        Artist,
        DbHub,
        DbNullable,
        Fallback,
        Guard,
        Hub,
        Loose,
        Market,
        Song,
        Spoke,
        Venue,
    )

    Guard.objects.all().delete()  # cascades to the guard notes
    Fallback.objects.all().delete()
    Loose.objects.all().delete()
    Hub.objects.all().delete()  # cascades to the spokes and rims
    Spoke.objects.all().delete()  # the spoke without a hub
    Song.objects.all().delete()  # cascades to the song notes
    Artist.objects.all().delete()  # cascades to the albums
    Market.objects.all().delete()  # cascades to the kiosks
    Venue.objects.all().delete()
    if apps.is_installed("harness.pgcatalog"):
        from harness.pgcatalog.models import DbDefaultChild

        DbDefaultChild.objects.all().delete()
    DbHub.objects.all().delete()  # the database cascades to the children
    DbNullable.objects.all().delete()  # set to NULL by the database, not deleted


def create_database() -> None:
    """Create the configured database if it does not exist (bench/e2e standalone runs)."""
    from django.db import DatabaseError, connection

    if connection.vendor == "oracle":
        return  # the service is there already, and an ordinary user cannot create one

    name = connection.ops.quote_name(connection.settings_dict["NAME"])
    # DatabaseError here means the database already exists.
    with connection._nodb_cursor() as cursor, contextlib.suppress(DatabaseError):  # ty: ignore[missing-attribute] - missing from django-types
        cursor.execute(f"CREATE DATABASE {name}")


def main() -> None:
    import django

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--create-database", action="store_true", help="CREATE DATABASE if missing")
    parser.add_argument("--create", action="store_true", help="create tables (migrate)")
    args = parser.parse_args()
    django.setup()
    if args.create_database:
        create_database()
    if args.create:
        from django.core.management import call_command

        call_command("migrate", verbosity=0)
    reset()


if __name__ == "__main__":
    main()
