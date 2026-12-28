"""What the system check of ``asyncopation.apps`` asks about the user model and the backends (ADR-0026 Decision 5)."""

# Ported from django/contrib/auth/checks.py::check_user_model @ 6.1.4
# Changes: only the part about a USERNAME_FIELD that is not unique; our backend counts as Django's.

from __future__ import annotations

from typing import Any

from django.conf import settings

__all__ = ["lists_only_model_backends", "lists_ours", "not_unique"]

_OURS = "asyncopation.auth.backends.ModelBackend"
_DJANGO_S = "django.contrib.auth.backends.ModelBackend"


def lists_ours() -> bool:
    return _OURS in settings.AUTHENTICATION_BACKENDS


def lists_only_model_backends() -> bool:
    return set(settings.AUTHENTICATION_BACKENDS) <= {_OURS, _DJANGO_S}


def not_unique(model: Any) -> str | None:
    """Django's words, when neither the field nor a constraint makes the ``USERNAME_FIELD`` unique."""
    name = model.USERNAME_FIELD
    options = model._meta
    if options.get_field(name).unique or any(
        constraint.fields == (name,) for constraint in options.total_unique_constraints
    ):
        return None
    return f"'{options.object_name}.{name}' must be unique because it is named as the 'USERNAME_FIELD'."
