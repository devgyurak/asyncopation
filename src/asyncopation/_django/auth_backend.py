"""Django's ``ModelBackend`` under ours, and what it uses (ADR-0026 Decision 5). Importing this module imports the
models of ``django.contrib.auth``."""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model as django_s_get_user_model
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.base_user import BaseUserManager
from django.contrib.auth.models import Permission as DjangoPermission
from django.views.decorators.debug import sensitive_variables

__all__ = [
    "DjangoModelBackend",
    "Permission",
    "get_user_model",
    "has_own_natural_key",
    "sensitive_variables",
]

# `Any`: django-types knows none of the async methods.
DjangoModelBackend: Any = ModelBackend
Permission: Any = DjangoPermission
get_user_model: Any = django_s_get_user_model


def has_own_natural_key(manager: Any) -> bool:
    """Whether ``aget_by_natural_key()`` is the project's. Then it is called as it is."""
    own = getattr(type(manager), "aget_by_natural_key", None)
    django_s: Any = BaseUserManager
    return own is not django_s.aget_by_natural_key
