"""Models for the system check ``asyncopation.W001`` (their own registry, no tables)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from django.apps.registry import Apps
from django.db import models

from asyncopation import AsyncObjects, asave_base, asave_override
from asyncopation.apps import check_save_overrides

_registry = Apps()


def _meta(**options: Any) -> type:
    return type("Meta", (), {"app_label": "save_check", "apps": _registry, **options})


class Named(models.Model):
    name = models.CharField(max_length=20)

    Meta = _meta(abstract=True)

    def __str__(self) -> str:
        return self.name


class Plain(Named):
    aobjects = AsyncObjects()

    Meta = _meta()


class OwnSave(Named):
    aobjects = AsyncObjects()

    Meta = _meta()

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)


class WithoutAobjects(Named):
    Meta = _meta()

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)


class Twin(Named):
    aobjects = AsyncObjects()

    Meta = _meta()

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)

    @asave_override
    async def asave(self, *args: Any, **kwargs: Any) -> None:
        await asave_base(self, *args, **kwargs)


class Base(Named):
    aobjects = AsyncObjects()

    Meta = _meta(abstract=True)


class Inherited(Base):
    Meta = _meta()

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)


def reported() -> list[tuple[str | None, str]]:
    """The id and the model of every message for the models above."""
    config: Any = SimpleNamespace(
        get_models=lambda: [Plain, OwnSave, WithoutAobjects, Twin, Inherited]
    )
    return [(message.id, message.obj.__name__) for message in check_save_overrides([config])]
