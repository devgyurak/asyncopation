"""What the system check of ``asyncopation.apps`` asks about the user model and the backends (ADR-0026 Decision 5)."""

# Ported from django/contrib/auth/checks.py::check_user_model @ 6.1.4
# Changes: only the part about a USERNAME_FIELD that is not unique; our backend counts as Django's.

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.contrib.auth.checks import _subclass_index  # ty: ignore[missing-module-member] - missing from django-types

__all__ = ["lists_ours", "not_unique", "only_model_backends"]

_OURS = "asyncopation.auth.backends.ModelBackend"
_DJANGO_S = "django.contrib.auth.backends.ModelBackend"


def lists_ours() -> bool:
    """Our backend or a subclass of it."""
    listed = settings.AUTHENTICATION_BACKENDS
    return _OURS in listed or any(_is_subclass(path) for path in listed if path != _DJANGO_S)


def _is_subclass(path: str) -> bool:
    try:
        return _subclass_index(_OURS, [path]) >= 0
    except Exception:
        # Not only `ImportError`: a backend may need settings that only the server has, and `migrate` and `check` of a
        # project that does not use ours must not fail for that. A login raises the error.
        return False


def only_model_backends() -> bool:
    """Not a subclass: it may handle names that are not unique."""
    listed = set(settings.AUTHENTICATION_BACKENDS)
    return _OURS in listed and listed <= {_OURS, _DJANGO_S}


def not_unique(model: Any) -> str | None:
    """Django's words, when neither the field nor a constraint makes the ``USERNAME_FIELD`` unique."""
    name = model.USERNAME_FIELD
    options = model._meta
    if options.get_field(name).unique or any(
        constraint.fields == (name,) for constraint in options.total_unique_constraints
    ):
        return None
    return f"'{options.object_name}.{name}' must be unique because it is named as the 'USERNAME_FIELD'."
