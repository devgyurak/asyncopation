"""Models whose `from_db()` override does not accept `fetch_mode`, which Django 6.1 deprecates
(`RemovedInDjango2028Warning` when an iterable or a `RelatedPopulator` binds it), and, for
comparison, overrides that do accept it. They read the harness `Book` / `Author` / `Publisher`
tables from a private app registry and are unmanaged: no table, no migration, no effect on the
harness catalog."""

from __future__ import annotations

from typing import Any

from django.apps.registry import Apps
from django.db import models
from django.db.models import FETCH_PEERS  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation import AsyncObjects
from harness.catalog.models import Author, Book, Publisher

registry = Apps()
LABEL = "legacy_from_db"


class LegacyFromDbBook(models.Model):
    """The root model of a query has the deprecated `from_db()`."""

    aobjects = AsyncObjects()
    title = models.CharField(max_length=200)

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = Book._meta.db_table

    def __str__(self) -> str:
        return self.title

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any) -> Any:  # no fetch_mode: deprecated
        return super().from_db(db, field_names, values)


class LegacyFromDbPublisher(models.Model):
    """Two `select_related` levels down: a nested populator binds the deprecated `from_db()`."""

    name = models.CharField(max_length=100)

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = Publisher._meta.db_table

    def __str__(self) -> str:
        return self.name

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any) -> Any:  # no fetch_mode: deprecated
        return super().from_db(db, field_names, values)


class LegacyFromDbAuthor(models.Model):
    """A related model (reached through `select_related`) has the deprecated `from_db()`."""

    name = models.CharField(max_length=100)
    publisher = models.ForeignKey(LegacyFromDbPublisher, null=True, on_delete=models.DO_NOTHING)

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = Author._meta.db_table

    def __str__(self) -> str:
        return self.name

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any) -> Any:  # no fetch_mode: deprecated
        return super().from_db(db, field_names, values)


class BookOfLegacyAuthor(models.Model):
    """A root model with Django's own `from_db()` whose author has the deprecated one."""

    aobjects = AsyncObjects()
    title = models.CharField(max_length=200)
    author = models.ForeignKey(LegacyFromDbAuthor, on_delete=models.DO_NOTHING)

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = Book._meta.db_table

    def __str__(self) -> str:
        return self.title


def _book_meta() -> type:
    return type(
        "Meta",
        (),
        {"app_label": LABEL, "apps": registry, "managed": False, "db_table": Book._meta.db_table},
    )


class LegacySelfModeBook(models.Model):
    """A deprecated override that sets a fetch mode of its own (`FETCH_PEERS`)."""

    title = models.CharField(max_length=200)
    Meta = _book_meta()

    def __str__(self) -> str:
        return self.title

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any) -> Any:  # no fetch_mode: deprecated
        instance = super().from_db(db, field_names, values)
        instance._state.fetch_mode = FETCH_PEERS  # ty: ignore[missing-attribute] - missing from django-types
        return instance


class LegacyNoneBook(models.Model):
    """A deprecated override that returns None, which Django's iterable passes through."""

    aobjects = AsyncObjects()
    title = models.CharField(max_length=200)
    Meta = _book_meta()

    def __str__(self) -> str:
        return self.title

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any) -> Any:  # no fetch_mode: deprecated
        return None


class LegacyNoneAuthor(models.Model):
    """A `select_related` model whose deprecated override returns None: Django's
    `RelatedPopulator` caches None on the parent unless the mode tracks peers (`weak_ref(None)`)."""

    name = models.CharField(max_length=100)

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = Author._meta.db_table

    def __str__(self) -> str:
        return self.name

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any) -> Any:  # no fetch_mode: deprecated
        return None


class BookOfLegacyNoneAuthor(models.Model):
    """A root model with Django's own `from_db()` whose author's override returns None."""

    aobjects = AsyncObjects()
    title = models.CharField(max_length=200)
    author = models.ForeignKey(LegacyNoneAuthor, on_delete=models.DO_NOTHING)

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = Book._meta.db_table

    def __str__(self) -> str:
        return self.title


class CurrentNoneBook(models.Model):
    """An override with the current signature (it accepts `fetch_mode`) that returns None."""

    title = models.CharField(max_length=200)
    Meta = _book_meta()

    def __str__(self) -> str:
        return self.title

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any, *, fetch_mode: Any = None) -> Any:
        return None


class CurrentNoneAuthor(models.Model):
    """The same on a `select_related` model: its populator keeps Django's `populate`."""

    name = models.CharField(max_length=100)

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = Author._meta.db_table

    def __str__(self) -> str:
        return self.name

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any, *, fetch_mode: Any = None) -> Any:
        return None


class BookOfCurrentNoneAuthor(models.Model):
    title = models.CharField(max_length=200)
    author = models.ForeignKey(CurrentNoneAuthor, on_delete=models.DO_NOTHING)

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = Book._meta.db_table

    def __str__(self) -> str:
        return self.title


class FetchModeFromDbBook(models.Model):
    """An override that accepts `fetch_mode` as a keyword (not deprecated)."""

    title = models.CharField(max_length=200)
    Meta = _book_meta()

    def __str__(self) -> str:
        return self.title

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any, *, fetch_mode: Any = None) -> Any:
        return super().from_db(db, field_names, values, fetch_mode=fetch_mode)  # ty: ignore[unknown-argument] - missing from django-types


class KwargsFromDbBook(models.Model):
    """An override that accepts `**kwargs` (not deprecated)."""

    title = models.CharField(max_length=200)
    Meta = _book_meta()

    def __str__(self) -> str:
        return self.title

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any, **kwargs: Any) -> Any:
        return super().from_db(db, field_names, values, **kwargs)
