"""Where Django's own connections pass by: a wrapper around every statement of every connection Django opens
(ADR-0016).

``connection_created`` hands over the ``DatabaseWrapper``, so ``django.db.connections`` is not read
(non-negotiable 1). ``execute_wrappers`` is the list behind the public ``connection.execute_wrapper()``.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

import django
from django.db.backends.signals import connection_created

__all__ = ["DJANGO_FILES", "wrap_statements"]

DJANGO_FILES = os.path.join(os.path.dirname(django.__file__), "")


def wrap_statements(wrapper: Callable[..., Any]) -> None:
    """Have ``wrapper`` (in the form of ``connection.execute_wrapper()``) called around every statement of the
    connections Django opens from now on, in every thread."""

    def installed(connection: Any, **kwargs: Any) -> None:
        # Sent for every reconnect of the same object. First in the list, so outermost, and because
        # `execute_wrapper()` removes the *last* entry on its exit: a connection that is opened inside such
        # a block would otherwise lose this wrapper and keep the user's.
        if wrapper not in connection.execute_wrappers:
            connection.execute_wrappers.insert(0, wrapper)

    connection_created.connect(installed, weak=False, dispatch_uid=wrapper)
