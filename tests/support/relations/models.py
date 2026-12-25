"""Models (their own registry, no tables) whose classes override what a relation write would run."""

from __future__ import annotations

import sys
from typing import Any

from django.apps import AppConfig
from django.apps.registry import Apps
from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.db import models

from asyncopation import asave_base, async_override

APP_LABEL = "relation_refusals"


def _registry_with_an_app() -> Apps:
    """An isolated registry that lists its models: without an app config a model does not see the
    many-to-many relations that point at it."""
    registry = Apps()
    config = AppConfig(APP_LABEL, sys.modules[__name__])
    config.apps = registry
    config.models = registry.all_models[APP_LABEL]
    registry.app_configs[APP_LABEL] = config
    return registry


_registry = _registry_with_an_app()


def _meta(**options: Any) -> type:
    return type("Meta", (), {"app_label": APP_LABEL, "apps": _registry, **options})


class InsertingQuerySet(models.QuerySet):
    def bulk_create(self, *args: Any, **kwargs: Any) -> Any:
        return super().bulk_create(*args, **kwargs)


class DeletingQuerySet(models.QuerySet):
    def delete(self) -> Any:
        return super().delete()


class UpdatingQuerySet(models.QuerySet):
    def update(self, **kwargs: Any) -> int:
        return super().update(**kwargs)


class OwnMethodQuerySet(models.QuerySet):
    """Has a method of the application with the name of a relation write."""

    async def aadd(self, *objs: Any) -> tuple[Any, ...]:
        return objs

    async def aremove(self, first: int, second: int) -> tuple[Any, ...]:
        return first, second

    async def aclear(self, first: int, second: int) -> tuple[Any, ...]:
        return first, second

    async def aset(self, key: int, value: int) -> tuple[Any, ...]:
        return key, value

    def add(self, *objs: Any) -> tuple[Any, ...]:
        return objs

    def clear(self, *objs: Any) -> tuple[Any, ...]:
        return objs


class Named(models.Model):
    name = models.CharField(max_length=20)

    Meta = _meta(abstract=True)

    def __str__(self) -> str:
        return self.name


class Group(Named):
    Meta = _meta()


class Holder(Named):
    inserted = models.ManyToManyField(Group, through="InsertedLink", related_name="+")
    deleted = models.ManyToManyField(Group, through="DeletedLink", related_name="+")
    own_delete = GenericRelation("OwnDelete")
    notes = GenericRelation("Note")

    Meta = _meta()


class InsertedLink(models.Model):
    holder = models.ForeignKey(Holder, models.CASCADE)
    group = models.ForeignKey(Group, models.CASCADE)

    objects = InsertingQuerySet.as_manager()

    Meta = _meta()

    def __str__(self) -> str:
        return str(self.pk)


class DeletedLink(models.Model):
    holder = models.ForeignKey(Holder, models.CASCADE)
    group = models.ForeignKey(Group, models.CASCADE)

    objects = DeletingQuerySet.as_manager()

    Meta = _meta()

    def __str__(self) -> str:
        return str(self.pk)


class Updated(Named):
    holder = models.ForeignKey(Holder, models.CASCADE, null=True, related_name="updated")

    objects = UpdatingQuerySet.as_manager()

    Meta = _meta(base_manager_name="objects")


class Plain(Named):
    holder = models.ForeignKey(Holder, models.CASCADE, null=True, related_name="plain")

    Meta = _meta()


class OwnSave(Named):
    holder = models.ForeignKey(Holder, models.CASCADE, null=True, related_name="own_save")

    Meta = _meta()

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)


class ProxyWithOwnSave(Plain):
    """A proxy: an object of it may be given where a ``Plain`` is expected."""

    Meta = _meta(proxy=True)

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)


class Twin(Named):
    """Its ``save()`` has an async twin."""

    holder = models.ForeignKey(Holder, models.CASCADE, null=True, related_name="twins")

    Meta = _meta()

    def save(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("save() ran")

    @async_override
    async def asave(self, **kwargs: Any) -> None:  # ty: ignore[incompatible-method-override]
        self.name = self.name.upper()
        await asave_base(self, **kwargs)


class OwnDelete(Named):
    """The object of a generic relation with its own ``delete()``."""

    content_type = models.ForeignKey(ContentType, models.CASCADE)
    object_id = models.IntegerField()
    target = GenericForeignKey()

    Meta = _meta()

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        return super().delete(*args, **kwargs)


class Note(Named):
    """The object of a generic relation whose default manager deletes softly; the other one does not."""

    content_type = models.ForeignKey(ContentType, models.CASCADE)
    object_id = models.IntegerField()
    target = GenericForeignKey()

    all_objects = models.Manager()
    objects = DeletingQuerySet.as_manager()

    Meta = _meta(default_manager_name="objects")


class Kept(Named):
    """Its key is not nullable, so Django's manager has no ``aremove()`` and ``aclear()`` of its own."""

    holder = models.ForeignKey(Holder, models.CASCADE, related_name="kept")

    objects = OwnMethodQuerySet.as_manager()

    Meta = _meta()


class Loose(Named):
    holder = models.ForeignKey(Holder, models.CASCADE, null=True, related_name="loose")

    objects = OwnMethodQuerySet.as_manager()

    Meta = _meta()


class OwnMethod(Named):
    objects = OwnMethodQuerySet.as_manager()

    Meta = _meta()


class OtherRelatedManager(models.Manager):
    """A related manager of another package: not one of the classes Django makes."""

    def add(self, *objs: Any) -> None: ...

    async def aadd(self, *objs: Any) -> None: ...


class Tagged(Named):
    tags = OtherRelatedManager()

    Meta = _meta()
