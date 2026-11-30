"""Throwaway models with the ``on_delete`` handlers the collect core refuses (``SET(callable)``, a
custom function, a ``SET`` look-alike), in a private app registry (no tables, no effect on the
harness catalog)."""

from __future__ import annotations

import functools
from typing import Any

from django.apps.registry import Apps
from django.db import models

from tests.support.deletion import lookalike


class _Registry(Apps):
    """A private registry without app configs whose ``get_models()`` still lists its models, so
    Django finds the reverse relations ``Collector.collect`` follows."""

    @functools.cache  # noqa: B019 - Django's own get_models is cached the same way (clear_cache)
    def get_models(self, include_auto_created: bool = False, include_swapped: bool = False) -> Any:
        return [model for models in self.all_models.values() for model in models.values()]


registry = _Registry()
LABEL = "deletion_unit"


def _handler(handler: Any) -> Any:
    """``handler`` typed loosely: the stubs' ``on_delete`` protocol does not cover every callable
    Django accepts."""
    return handler


class _Labelled(models.Model):
    class Meta:
        app_label = LABEL
        apps = registry
        abstract = True

    def __str__(self) -> str:
        return type(self).__name__


class Target(_Labelled):
    """Referenced by every refused relation below."""

    name = models.CharField(max_length=10)

    class Meta:
        app_label = LABEL
        apps = registry


class ByCallable(_Labelled):
    target = models.ForeignKey(
        Target, on_delete=_handler(models.SET(lookalike.sentinel_value)), related_name="by_callable"
    )

    class Meta:
        app_label = LABEL
        apps = registry


class CustomTarget(_Labelled):
    """Referenced only through a custom handler."""

    class Meta:
        app_label = LABEL
        apps = registry


class ByCustom(_Labelled):
    target = models.ForeignKey(
        CustomTarget, on_delete=_handler(lookalike.custom_handler), related_name="children"
    )

    class Meta:
        app_label = LABEL
        apps = registry


class LookalikeTarget(_Labelled):
    """Referenced only through the ``SET`` look-alike."""

    class Meta:
        app_label = LABEL
        apps = registry


class ByLookalike(_Labelled):
    target = models.ForeignKey(
        LookalikeTarget, on_delete=_handler(lookalike.SET(0)), related_name="children"
    )

    class Meta:
        app_label = LABEL
        apps = registry
