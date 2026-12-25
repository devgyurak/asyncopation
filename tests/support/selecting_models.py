"""Models whose base manager follows a relation (`select_related`), so that Django's
`refresh_from_db(fields=[key])` caches the related object on its temporary instance and the
write-back copies it (ADR-0010 Decision 2's nested load: Django's `__get__` still runs the
relation's own query, whose object it caches). They read the harness `Book` / `Author` /
`AuthorProfile` tables from a private app registry and are unmanaged: no table, no migration, no
effect on the harness catalog."""

from __future__ import annotations

from typing import Any

from django.apps.registry import Apps
from django.db import models

from harness.catalog.models import Author, AuthorProfile, Book

registry = Apps()
LABEL = "selecting"


class SelectedAuthor(models.Model):
    name = models.CharField(max_length=100)
    email = models.EmailField(unique=True)

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = Author._meta.db_table

    def __str__(self) -> str:
        return self.name


class SelectingManager(models.Manager):
    """The base manager: its QuerySets follow `author`."""

    def get_queryset(self) -> Any:
        return super().get_queryset().select_related("author")


class SelectingBook(models.Model):
    """A foreign key whose base manager follows it."""

    title = models.CharField(max_length=200)
    author = models.ForeignKey(SelectedAuthor, on_delete=models.DO_NOTHING, related_name="+")

    objects = models.Manager()
    selecting = SelectingManager()

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = Book._meta.db_table
        base_manager_name = "selecting"

    def __str__(self) -> str:
        return self.title


class SelectingProfile(models.Model):
    """A one-to-one whose base manager follows it: the copied author's reverse cache holds
    `refresh_from_db`'s instance, the loaded one's the requester."""

    bio = models.TextField()
    author = models.OneToOneField(
        SelectedAuthor, on_delete=models.DO_NOTHING, related_name="profile"
    )

    objects = models.Manager()
    selecting = SelectingManager()

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = AuthorProfile._meta.db_table
        base_manager_name = "selecting"

    def __str__(self) -> str:
        return self.bio
