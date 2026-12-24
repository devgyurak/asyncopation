"""Django app config: ``INSTALLED_APPS = ["asyncopation", ...]`` runs ``configure()`` at ``ready()``.

An entry module above every layer (ADR-0004): nothing imports it, and it reaches
``asyncopation.connection`` only inside ``ready()``, and the facade only in the system check, so that importing it
stays light.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from django.apps import AppConfig, apps
from django.core import checks


class AsyncopationConfig(AppConfig):
    name = "asyncopation"

    def ready(self) -> None:
        from asyncopation.connection.lifecycle import configure

        configure()
        checks.register(check_save_overrides, checks.Tags.models)


def check_save_overrides(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[checks.CheckMessage]:
    """``asyncopation.W001``: a model with ``aobjects`` that ``asave()`` and ``acreate()`` refuse, because it overrides
    ``save()`` without an ``@asave_override`` twin (ADR-0014 Decision 2). Models without ``aobjects`` are not
    reported: a project that never saves them with Asyncopation has nothing to do."""
    from asyncopation._django.save import own_asave
    from asyncopation.query import AsyncObjects

    found: list[checks.CheckMessage] = []
    for config in apps.get_app_configs() if app_configs is None else app_configs:
        for model in config.get_models():
            if not any(
                isinstance(v, AsyncObjects) for c in model.__mro__ for v in vars(c).values()
            ):
                continue
            try:
                own_asave(model, "asave()")
            except NotImplementedError as refused:
                found.append(checks.Warning(str(refused), obj=model, id="asyncopation.W001"))
    return found
