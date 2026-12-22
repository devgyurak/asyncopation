"""Models whose base manager has its own ``prefetch_related`` lookup: Django runs it whenever it
follows a relation to them, in ``prefetch_related`` (the lookups the related QuerySet adds) and in
the fetch of one relation. They read the harness ``Author`` / ``AuthorProfile`` / ``Book`` tables from
a private app registry and are unmanaged: no table, no migration."""

from __future__ import annotations

from typing import Any

from django.apps.registry import Apps
from django.db import models

from harness.catalog.models import Author, AuthorProfile, Book

registry = Apps()
LABEL = "prefetchinglookups"


class ShelvedManager(models.Manager):
    """The base manager: its QuerySets prefetch the author's books."""

    def get_queryset(self) -> Any:
        return super().get_queryset().prefetch_related("books")


class ShelvedAuthor(models.Model):
    name = models.CharField(max_length=100)

    objects = models.Manager()
    shelved = ShelvedManager()

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = Author._meta.db_table
        base_manager_name = "shelved"

    def __str__(self) -> str:
        return self.name


class ShelvedBook(models.Model):
    title = models.CharField(max_length=200)
    author = models.ForeignKey(ShelvedAuthor, on_delete=models.DO_NOTHING, related_name="books")

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = Book._meta.db_table

    def __str__(self) -> str:
        return self.title


class ShelvedProfile(models.Model):
    bio = models.TextField()
    author = models.OneToOneField(
        ShelvedAuthor, on_delete=models.DO_NOTHING, related_name="profile"
    )

    class Meta:
        app_label = LABEL
        apps = registry
        managed = False
        db_table = AuthorProfile._meta.db_table

    def __str__(self) -> str:
        return self.bio
