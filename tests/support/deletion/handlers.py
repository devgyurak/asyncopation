"""Django's ``on_delete`` handlers, typed loosely: the stubs lack Django 6.1's ``DB_*`` handlers
and ``SKIP_COLLECTION`` and type ``SET(...)`` as a bare callable (no ``deconstruct`` or
``lazy_sub_objs``)."""

from __future__ import annotations

import inspect
from typing import Any

from django.db import models as _models
from django.db.models import deletion as _deletion

models: Any = _models
deletion: Any = _deletion


def queryset_only_marker(name: str) -> bool:
    """Whether Django's ``QuerySet.<name>`` carries ``queryset_only = True``."""
    from django.db.models import QuerySet

    return getattr(vars(QuerySet)[name], "queryset_only", False) is True


def parameters_of(owner: Any, name: str, *, without: str = "") -> list[tuple[str, Any]]:
    """The names and the defaults of a method's parameters."""
    found = inspect.signature(getattr(owner, name)).parameters.values()
    return [(one.name, one.default) for one in found if one.name != without]
