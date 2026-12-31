"""The ASGI entry point of a project: ``from asyncopation.asgi import get_asgi_application`` (ADR-0018)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import django

if TYPE_CHECKING:
    from asyncopation._django.handler import ASGIHandler

__all__ = ["get_asgi_application"]


def get_asgi_application() -> ASGIHandler:
    """Django's ``get_asgi_application()``, with a handler that starts a thread only for a request that
    needs one."""
    setup: Any = django.setup
    setup(set_prefix=False)
    # Needs the settings, and Django's middlewares need the apps.
    from asyncopation._django.handler import ASGIHandler
    from asyncopation.connection import password_logs, registry

    # Again: an app after ours may have replaced the log record factory since `configure()`.
    password_logs.install_for(config.settings_dict for config in registry.configs().values())
    return ASGIHandler()
