"""Test model set covering every relation kind and the field types that differ between drivers.

Relations: FK (Book.author, Author.publisher), O2O (AuthorProfile.author), an O2O to a non-pk
unique field (Passport.author, `to_field="email"`), M2M (Book.tags), reverse FK (Author.books),
GenericForeignKey (Comment.target), self-referential FK (Category.parent), multi-table inheritance
(Restaurant extends Place, whose FK Place.owner the child inherits), an FK without a database
constraint whose seeded value may dangle (Review.book).
Composite primary key: BookEdition (book FK + number).
FieldZoo exists to catch per-driver type conversion differences (datetime/Decimal/JSON/UUID/bytes).
on_delete coverage (#22, ADR-0013): every built-in handler in two groups that share no model,
because Django forbids mixing database-level (`DB_*`) and Python-level handlers in one model or
along one reference chain (checks models.E050, fields.E323). Python group: `Hub` with `Spoke`
(nullable CASCADE) -> `Rim` (CASCADE), `Guard` (PROTECT) <- `GuardNote` (CASCADE), `Fallback`
(SET_NULL, SET_DEFAULT, `SET(value)`), `Loose` (DO_NOTHING, no constraint); the RESTRICT diamond
`Artist` / `Album` / `Song` (Django's documentation example) with `SongNote` (CASCADE from a song);
the notes make Django defer the guards and songs it loads (the objects of a `ProtectedError` /
`RestrictedError`); `Kiosk`, a multi-table child of `Venue` whose own FK to
`Market` cascades. Database group: `DbHub` with `DbChild` (DB_CASCADE) -> `DbGrandchild`
(DB_CASCADE) and `DbNullable` (DB_SET_NULL); `harness.pgcatalog.DbDefaultChild` adds DB_SET_DEFAULT
(PostgreSQL only: MySQL and MariaDB do not support ON DELETE SET DEFAULT).
Write coverage (#20, ADR-0014), empty in the seed: `Invoice` (a pk with a Python default, database
defaults, a generated field, `auto_now`) and its ordered lines `InvoiceLine`
(`order_with_respect_to`); `Meter` (`select_on_save`); `Vessel` <- `Ship` <- `Ferry` (two levels of
multi-table inheritance, `auto_now_add` at the top and the bottom) and `Houseboat` (two parents: `Vessel` and
`Cabin`); `Stall`, whose base manager joins; `Article` (its own `save()` and the
async twin); `Member` (`AbstractBaseUser`).
Relation writes (#129, ADR-0021), empty in the seed: `Person` with a symmetrical many-to-many to itself, one
to itself through `Admiration`, and one to `Club` through `Membership`, which has fields of its own and refers
to a club by its unique `code`; the default manager of `Club` hides the closed ones.
"""

from __future__ import annotations

import uuid
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import F
from django.db.models.functions import Now

from asyncopation import (
    AsyncFetch,
    AsyncModel,
    AsyncObjects,
    adelete_base,
    aq,
    aq_base,
    asave_base,
    async_override,
    async_version_of,
)
from harness.catalog.fields import comparable_json, comparable_text
from harness.settings import STORES_GENERATED_COLUMNS


class PublisherManager(models.Manager):
    """A default manager with a manager-only chaining method and an `all()` override (ADR-0009).
    It overrides neither `get_queryset` nor `use_in_migrations`, so it needs no migration and
    every read through `get_queryset()` (filter, get, counts, the evaluators) is unchanged. The
    only other caller of `Publisher.objects.all()` is `harness/seed.py`'s `reset()`, whose
    `delete()` clears the ordering."""

    def from_country(self, code: str) -> models.QuerySet[Publisher]:
        return self.get_queryset().filter(country=code)

    def all(self) -> models.QuerySet[Publisher]:
        return super().all().order_by("-pk")


class Publisher(models.Model):
    aobjects = AsyncObjects()

    name = models.CharField(max_length=100)
    country = models.CharField(max_length=2)

    objects = PublisherManager()

    class Meta:
        ordering = ["pk"]


class Author(models.Model):
    aobjects = AsyncObjects()

    name = models.CharField(max_length=100)
    email = models.EmailField(unique=True)
    birth_date = models.DateField(null=True)
    publisher = models.ForeignKey(
        Publisher, null=True, on_delete=models.SET_NULL, related_name="authors"
    )
    comments = GenericRelation("Comment", related_query_name="author")

    class Meta:
        ordering = ["pk"]


class AuthorProfile(models.Model):
    aobjects = AsyncObjects()

    author = models.OneToOneField(Author, on_delete=models.CASCADE, related_name="profile")
    bio = comparable_text()
    website = models.URLField(blank=True)


class Passport(models.Model):
    """A one-to-one to a non-pk unique field (`to_field="email"`): the reverse accessor
    `author.passport` filters on the author's email, a value that `only()` can defer (ADR-0010
    Decision 2's nested load before the reverse one-to-one query). Some authors have none."""

    aobjects = AsyncObjects()

    author = models.OneToOneField(
        Author, to_field="email", on_delete=models.CASCADE, related_name="passport"
    )
    number = models.CharField(max_length=20, unique=True)

    class Meta:
        ordering = ["pk"]


class Tag(models.Model):
    aobjects = AsyncObjects()

    name = models.SlugField(unique=True)

    class Meta:
        ordering = ["pk"]


class Book(models.Model):
    aobjects = AsyncObjects()
    afetch = AsyncFetch()

    title = models.CharField(max_length=200)
    author = models.ForeignKey(Author, on_delete=models.CASCADE, related_name="books")
    tags = models.ManyToManyField(Tag, related_name="books")
    price = models.DecimalField(max_digits=8, decimal_places=2)
    pages = models.PositiveIntegerField()
    published = models.BooleanField(default=False)
    published_at = models.DateTimeField(null=True)
    metadata = comparable_json(default=dict)
    comments = GenericRelation("Comment", related_query_name="book")

    class Meta:
        ordering = ["pk"]


class BookEdition(models.Model):
    """Composite primary key (FK + integer)."""

    aobjects = AsyncObjects()

    pk = models.CompositePrimaryKey("book", "number")
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="editions")
    number = models.PositiveSmallIntegerField()
    isbn = models.CharField(max_length=13, unique=True)
    released = models.DateField(null=True)

    class Meta:
        ordering = ["pk"]


class Comment(models.Model):
    aobjects = AsyncObjects()
    afetch = AsyncFetch()

    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveBigIntegerField()
    target = GenericForeignKey("content_type", "object_id")
    body = models.TextField()
    created_at = models.DateTimeField()

    class Meta:
        ordering = ["pk"]
        indexes = [models.Index(fields=["content_type", "object_id"])]


class Order(models.Model):
    """Write-path benchmark/e2e target."""

    aobjects = AsyncObjects()

    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="orders")
    quantity = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)


class FieldZoo(models.Model):
    aobjects = AsyncObjects()

    char = models.CharField(max_length=50)
    text = models.TextField()
    small = models.SmallIntegerField()
    integer = models.IntegerField()
    big = models.BigIntegerField()
    positive = models.PositiveIntegerField()
    floating = models.FloatField()
    decimal = models.DecimalField(max_digits=20, decimal_places=6)
    boolean = models.BooleanField()
    nullable_boolean = models.BooleanField(null=True)
    date = models.DateField()
    datetime = models.DateTimeField()
    time = models.TimeField()
    duration = models.DurationField()
    uuid = models.UUIDField()
    json = models.JSONField(null=True)
    binary = models.BinaryField()
    slug = models.SlugField()
    ip = models.GenericIPAddressField()
    nullable_char = models.CharField(max_length=10, null=True)
    # Its descriptor converts what is assigned: instances are built by Django (ADR-0017).
    file = models.FileField(upload_to="zoo", blank=True)

    class Meta:
        ordering = ["pk"]


class Category(models.Model):
    """Self-referential FK: a root has no parent and a child of a root no grandparent, so
    `select_related("parent__parent")` meets NULL at the first or at the second level."""

    aobjects = AsyncObjects()

    name = models.CharField(max_length=50)
    parent = models.ForeignKey("self", null=True, on_delete=models.CASCADE, related_name="children")

    class Meta:
        ordering = ["pk"]


class Place(models.Model):
    """Multi-table inheritance parent. Some places have no `Restaurant` row, so the reverse
    one-to-one `place.restaurant` is loaded as None for them; `owner` is NULL for some rows."""

    aobjects = AsyncObjects()

    name = models.CharField(max_length=50)
    owner = models.ForeignKey(Author, null=True, on_delete=models.SET_NULL, related_name="places")

    class Meta:
        ordering = ["pk"]


class Restaurant(Place):
    """Multi-table inheritance child (implicit `place_ptr` parent link); inherits `owner`."""

    aobjects = AsyncObjects()

    serves_pizza = models.BooleanField()
    seats = models.PositiveSmallIntegerField(null=True)


# -- on_delete coverage (#22, ADR-0013) ------------------------------------------------------------
HUB_FALLBACK_DEFAULT = -1
"""The pk of the `Hub` that `Fallback.defaulted` falls back to (SET_DEFAULT); negative, so that it
never collides with an auto-generated pk."""
HUB_FALLBACK_SET = -2
"""The pk of the `Hub` that `Fallback.set_to` is set to (`SET(value)`)."""
DB_HUB_FALLBACK = -1
"""The pk of the `DbHub` the database sets `pgcatalog.DbDefaultChild.hub` to (DB_SET_DEFAULT)."""


class Hub(models.Model):
    """The target of the Python-level handlers other than RESTRICT."""

    aobjects = AsyncObjects()

    name = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class Spoke(models.Model):
    """CASCADE through a nullable FK (on MySQL / MariaDB the collector also sets it to NULL first,
    `can_defer_constraint_checks` being False there)."""

    aobjects = AsyncObjects()

    hub = models.ForeignKey(Hub, null=True, on_delete=models.CASCADE, related_name="spokes")
    position = models.PositiveIntegerField()

    class Meta:
        ordering = ["pk"]


class Rim(models.Model):
    """A second CASCADE level (a cascade of a cascade)."""

    aobjects = AsyncObjects()

    spoke = models.ForeignKey(Spoke, on_delete=models.CASCADE, related_name="rims")
    label = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class Guard(models.Model):
    """PROTECT: a hub that a guard references cannot be deleted (`ProtectedError`)."""

    aobjects = AsyncObjects()

    hub = models.ForeignKey(Hub, on_delete=models.PROTECT, related_name="guards")
    label = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class GuardNote(models.Model):
    """Cascades from a guard: a model references `Guard`, so Django's collector defers every guard
    field but `id` when it loads the guards of a hub (the objects of its `ProtectedError`)."""

    aobjects = AsyncObjects()

    guard = models.ForeignKey(Guard, on_delete=models.CASCADE, related_name="notes")
    label = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class Fallback(models.Model):
    """SET_NULL, SET_DEFAULT and `SET(value)`: field updates instead of deletes."""

    aobjects = AsyncObjects()

    nulled = models.ForeignKey(
        Hub, null=True, on_delete=models.SET_NULL, related_name="nulled_fallbacks"
    )
    defaulted = models.ForeignKey(
        Hub,
        default=HUB_FALLBACK_DEFAULT,  # ty: ignore[invalid-argument-type] - django-types lacks Django 6.1's on_delete API
        on_delete=models.SET_DEFAULT,
        related_name="defaulted_fallbacks",
    )
    set_to = models.ForeignKey(
        Hub,
        on_delete=models.SET(HUB_FALLBACK_SET),  # ty: ignore[invalid-argument-type] - django-types lacks SET(value)
        related_name="set_fallbacks",
    )
    label = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class Loose(models.Model):
    """DO_NOTHING without a database constraint: the row keeps the id of a deleted hub."""

    aobjects = AsyncObjects()

    hub = models.ForeignKey(
        Hub, on_delete=models.DO_NOTHING, db_constraint=False, related_name="loose"
    )
    label = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class Artist(models.Model):
    """The RESTRICT diamond of Django's documentation: deleting an artist deletes its albums and
    songs; a song RESTRICTs the deletion of its album unless the song is deleted too (through its
    artist)."""

    aobjects = AsyncObjects()

    name = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class Album(models.Model):
    aobjects = AsyncObjects()

    artist = models.ForeignKey(Artist, on_delete=models.CASCADE, related_name="albums")
    title = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class Song(models.Model):
    aobjects = AsyncObjects()

    artist = models.ForeignKey(Artist, on_delete=models.CASCADE, related_name="songs")
    album = models.ForeignKey(Album, on_delete=models.RESTRICT, related_name="songs")
    title = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class SongNote(models.Model):
    """Cascades from a song: a model references `Song`, so Django's collector defers every song
    field but `id` when it loads the songs of an album (the objects of its `RestrictedError`)."""

    aobjects = AsyncObjects()

    song = models.ForeignKey(Song, on_delete=models.CASCADE, related_name="notes")
    label = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class Venue(AsyncModel, models.Model):
    """Multi-table inheritance parent of `Kiosk` (its own model, so the `Place` seed stays as is). Both have
    the instance methods of `AsyncModel` (#120)."""

    aobjects = AsyncObjects()

    name = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class Market(models.Model):
    aobjects = AsyncObjects()

    name = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class Kiosk(Venue):
    """A multi-table child reached by CASCADE: deleting a market collects its kiosks, and each
    kiosk's parent `Venue` row (the parent pointer, ADR-0013 Decision 9)."""

    aobjects = AsyncObjects()

    market = models.ForeignKey(Market, on_delete=models.CASCADE, related_name="kiosks")


class DbHub(models.Model):
    """The target of the database-level handlers: the collector skips them, the database applies
    them, so a hub is deleted with one DELETE (fast delete)."""

    aobjects = AsyncObjects()

    name = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class DbChild(models.Model):
    aobjects = AsyncObjects()

    hub = models.ForeignKey(DbHub, on_delete=models.DB_CASCADE, related_name="children")  # ty: ignore[missing-attribute] - django-types lacks Django 6.1's on_delete API
    label = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class DbGrandchild(models.Model):
    aobjects = AsyncObjects()

    child = models.ForeignKey(DbChild, on_delete=models.DB_CASCADE, related_name="grandchildren")  # ty: ignore[missing-attribute] - django-types lacks Django 6.1's on_delete API
    label = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class DbNullable(models.Model):
    aobjects = AsyncObjects()

    hub = models.ForeignKey(
        DbHub,
        null=True,
        on_delete=models.DB_SET_NULL,  # ty: ignore[missing-attribute] - django-types lacks Django 6.1's DB_SET_NULL
        related_name="nullables",
    )
    label = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]


class Review(models.Model):
    """A non-null FK without a database constraint (`db_constraint=False`): the seed points some
    reviews at a Book that does not exist, the dangling key on which Django's `fetch_one` and
    `fetch_many` differ (ADR-0010 Context: `DoesNotExist` vs. `None` cached)."""

    aobjects = AsyncObjects()

    book = models.ForeignKey(
        Book, on_delete=models.DO_NOTHING, db_constraint=False, related_name="reviews"
    )
    rating = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ["pk"]


# -- write coverage (#20, ADR-0014) ------------------------------------------------------------------
class Invoice(models.Model):
    aobjects = AsyncObjects()

    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    quantity = models.IntegerField()
    unit_price = models.IntegerField()
    total = models.GeneratedField(
        expression=F("quantity") * F("unit_price"),
        output_field=models.IntegerField(),
        db_persist=STORES_GENERATED_COLUMNS,
    )
    number = models.IntegerField(db_default=7)
    issued_at = models.DateTimeField(db_default=Now())
    updated_at = models.DateTimeField(auto_now=True)
    entered_at = models.DateTimeField(auto_now_add=True)
    note = models.CharField(max_length=50, default="")


class InvoiceLine(models.Model):
    aobjects = AsyncObjects()

    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    label = models.CharField(max_length=50)

    class Meta:
        order_with_respect_to = "invoice"


class Meter(models.Model):
    aobjects = AsyncObjects()

    name = models.CharField(max_length=50, unique=True)
    value = models.IntegerField(db_default=5)

    class Meta:
        ordering = ["pk"]
        select_on_save = True


class Vessel(models.Model):
    aobjects = AsyncObjects()

    name = models.CharField(max_length=50)
    tonnage = models.IntegerField(db_default=1)
    built_at = models.DateTimeField(auto_now_add=True)


class Ship(Vessel):
    aobjects = AsyncObjects()

    masts = models.IntegerField()


class Ferry(Ship):
    aobjects = AsyncObjects()

    route = models.CharField(max_length=50)
    licensed_at = models.DateTimeField(auto_now_add=True)


class Cabin(models.Model):
    aobjects = AsyncObjects()

    cabin_id = models.BigAutoField(primary_key=True)
    beds = models.IntegerField()


class Houseboat(Vessel, Cabin):
    """Two parents: the link to the second one is no primary key, so it can be deferred."""

    aobjects = AsyncObjects()

    mooring = models.CharField(max_length=50)


class StallManager(models.Manager):
    def get_queryset(self) -> models.QuerySet[Any]:
        # Every stall, on Oracle too: nothing is greater than `""` there.
        return super().get_queryset().filter(market__name__isnull=False)


class Stall(models.Model):
    """The UPDATE of a save goes through the base manager, which joins here: on MySQL that needs a
    SELECT of the pks first."""

    aobjects = AsyncObjects()

    market = models.ForeignKey(Market, on_delete=models.CASCADE, related_name="stalls")
    label = models.CharField(max_length=50)

    objects = StallManager()

    class Meta:
        base_manager_name = "objects"


class Article(models.Model):
    """Its own `save()` and the async twin of it."""

    aobjects = AsyncObjects()

    title = models.CharField(max_length=50)
    slug = models.CharField(max_length=50)

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.slug = self.title.lower().replace(" ", "-")
        super().save(*args, **kwargs)

    @async_override
    async def asave(self, *args: Any, **kwargs: Any) -> None:
        self.slug = self.title.lower().replace(" ", "-")
        await asave_base(self, *args, **kwargs)


class Member(AbstractBaseUser):
    """A user model: `AbstractBaseUser` overrides `save()` too."""

    aobjects = AsyncObjects()

    email = models.EmailField(unique=True)

    USERNAME_FIELD = "email"


class OpenClubManager(models.Manager):
    def get_queryset(self) -> models.QuerySet[Any]:
        return super().get_queryset().filter(closed=False)


class Club(models.Model):
    aobjects = AsyncObjects()

    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=50, default="")
    closed = models.BooleanField(default=False)

    objects = OpenClubManager()


class Person(models.Model):
    aobjects = AsyncObjects()

    name = models.CharField(max_length=50)
    friends = models.ManyToManyField("self")
    admires = models.ManyToManyField(
        "self",
        symmetrical=False,
        through="Admiration",
        through_fields=("fan", "idol"),
        related_name="admirers",
    )
    clubs = models.ManyToManyField(Club, through="Membership", related_name="members")


class Admiration(models.Model):
    """A through table without a unique constraint: the same pair may be there twice."""

    aobjects = AsyncObjects()

    fan = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")
    idol = models.ForeignKey(Person, null=True, on_delete=models.CASCADE, related_name="+")


class Membership(models.Model):
    aobjects = AsyncObjects()

    person = models.ForeignKey(Person, on_delete=models.CASCADE)
    club = models.ForeignKey(Club, to_field="code", on_delete=models.CASCADE)
    role = models.CharField(max_length=20)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["person", "club"], name="one_membership")]


# -- deletions that run code of the project (#132, ADR-0023) ------------------------------------------------
class Account(models.Model):
    """What the rows below refer to; ``notes`` are deleted softly by a relation write, physically by a cascade."""

    aobjects = AsyncObjects()

    name = models.CharField(max_length=30, unique=True)
    notes = GenericRelation("SoftNote")


def get_sentinel_account() -> Account:
    """The function of Django's documentation of ``SET()``: it queries, and creates the row it answers."""
    return Account.objects.get_or_create(name="deleted")[0]


@async_version_of(get_sentinel_account)
async def aget_sentinel_account() -> Account:
    account, _ = await Account.aobjects.aget_or_create(name="deleted")
    return account


def default_account() -> Any:
    """The default of a foreign key may be an object: Django takes its key."""
    return Account.objects.get(name="default")


@async_version_of(default_account)
async def adefault_account() -> Any:
    return await Account.aobjects.aget(name="default")


def keep_published(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    """Deletes the drafts and gives what is published to the sentinel."""
    published = _collect_drafts(collector, field, sub_objs)
    if published:
        collector.add_field_update(field, get_sentinel_account(), published)


@async_version_of(keep_published)
async def akeep_published(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    published = _collect_drafts(collector, field, sub_objs)
    if published:
        collector.add_field_update(field, await aget_sentinel_account(), published)


def _collect_drafts(collector: Any, field: Any, sub_objs: Any) -> list[Any]:
    drafts = [post for post in sub_objs if not post.published]
    collector.collect(drafts, source=field.remote_field.model, source_attr=field.name)
    return [post for post in sub_objs if post.published]


def protect_published(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    """Queries nothing, so it needs no async version; it calls two of Django's handlers."""
    handler = models.PROTECT if any(post.published for post in sub_objs) else models.CASCADE
    handler(collector, field, sub_objs, using)


class Post(models.Model):
    aobjects = AsyncObjects()

    author = models.ForeignKey(Account, on_delete=models.SET(get_sentinel_account))  # ty: ignore[invalid-argument-type] - django-types lacks SET(function)
    editor = models.ForeignKey(
        Account,
        default=default_account,
        on_delete=models.SET_DEFAULT,
        related_name="edited",
    )
    title = models.CharField(max_length=30)


class Reply(models.Model):
    aobjects = AsyncObjects()

    account = models.ForeignKey(Account, on_delete=keep_published, related_name="replies")
    published = models.BooleanField(default=False)


class Vote(models.Model):
    aobjects = AsyncObjects()

    account = models.ForeignKey(Account, on_delete=protect_published, related_name="votes")
    published = models.BooleanField(default=False)


class TouchedQuerySet(models.QuerySet):
    def update(self, **kwargs: Any) -> int:
        return super().update(touched=True, **kwargs)

    @async_override
    async def aupdate(self, **kwargs: Any) -> int:
        return await aq_base(self).aupdate(touched=True, **kwargs)


class Touched(models.Model):
    """Its rows are set to NULL through the QuerySet class of its base manager."""

    aobjects = AsyncObjects()

    account = models.ForeignKey(
        Account, null=True, on_delete=models.SET_NULL, related_name="touched"
    )
    touched = models.BooleanField(default=False)

    objects = TouchedQuerySet.as_manager()

    class Meta:
        base_manager_name = "objects"


class SoftQuerySet(models.QuerySet):
    """``delete()`` marks the rows."""

    def delete(self) -> Any:
        rows = self.update(removed=True)
        return rows, {self.model._meta.label: rows}

    @async_override
    async def adelete(self) -> Any:
        rows = await aq(self).aupdate(removed=True)
        return rows, {self.model._meta.label: rows}


class SoftNote(models.Model):
    aobjects = AsyncObjects()

    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveBigIntegerField()
    target = GenericForeignKey()
    removed = models.BooleanField(default=False)

    objects = SoftQuerySet.as_manager()

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        """A row that is marked already is deleted."""
        if self.removed:
            return super().delete(*args, **kwargs)
        return type(self).objects.filter(pk=self.pk).delete()

    @async_override
    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        if self.removed:
            return await adelete_base(self, *args, **kwargs)
        return await type(self).aobjects.filter(pk=self.pk).adelete()
