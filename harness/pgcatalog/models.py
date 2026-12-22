"""PostgreSQL-only models: the ``hstore`` and ``citext`` extensions (#43) and DB_SET_DEFAULT (#22)."""

from __future__ import annotations

from django.contrib.postgres.fields import ArrayField, HStoreField
from django.db import models

from asyncopation import AsyncObjects
from harness.catalog.models import DB_HUB_FALLBACK, DbHub


class CITextField(models.TextField):
    """``citext`` column. Django removed its own ``CIText*`` fields in 5.1; the type is still
    usable through ``db_type``."""

    def db_type(self, connection):
        return "citext"


class PgFieldZoo(models.Model):
    hstore = HStoreField()
    nullable_hstore = HStoreField(null=True)
    hstore_list = ArrayField(HStoreField(), default=list)
    citext = CITextField()
    citext_list = ArrayField(CITextField(), default=list)

    class Meta:
        ordering = ["pk"]


class DbDefaultChild(models.Model):
    """DB_SET_DEFAULT (#22, ADR-0013): the database sets `hub` back to its `db_default` when the
    hub is deleted. PostgreSQL only: MySQL and MariaDB have no ON DELETE SET DEFAULT (Django's
    `supports_on_delete_db_default`), so it lives here and not in `catalog`; nothing references
    it."""

    aobjects = AsyncObjects()

    hub = models.ForeignKey(  # ty: ignore[no-matching-overload] - django-types lacks Django 6.1's on_delete API
        DbHub,
        db_default=DB_HUB_FALLBACK,
        on_delete=models.DB_SET_DEFAULT,  # ty: ignore[missing-attribute] - django-types lacks Django 6.1's on_delete API
        related_name="default_children",
    )
    label = models.CharField(max_length=50)

    class Meta:
        ordering = ["pk"]
