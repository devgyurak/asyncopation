"""Django app config: ``INSTALLED_APPS = ["asyncopation", ...]`` runs ``configure()`` at ``ready()``.

An entry module above every layer (ADR-0004): nothing imports it, and it reaches
``asyncopation.connection`` only inside ``ready()``, and the facade only in the system check, so that importing it
stays light.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

from django.apps import AppConfig, apps
from django.core import checks


class AsyncopationConfig(AppConfig):
    name = "asyncopation"

    def ready(self) -> None:
        from asyncopation.connection.lifecycle import configure

        configure()
        checks.register(check_save_overrides, checks.Tags.models)
        checks.register(check_async_models, checks.Tags.models)


def check_save_overrides(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[checks.CheckMessage]:
    """``asyncopation.W001``: a model with ``aobjects``, or an ``AsyncModel``, that ``asave()`` and ``acreate()``
    refuse, because it overrides ``save()`` without an ``asave()`` of its own (ADR-0014 Decision 2). Other models
    are not reported: a project that never saves them with Asyncopation has nothing to do."""
    from asyncopation._django.overrides import is_async_model
    from asyncopation._django.save import asave_behind_the_mixin, own_asave
    from asyncopation.query import AsyncObjects

    found: list[checks.CheckMessage] = []
    for model in _models(app_configs):
        try:
            if is_async_model(model):
                asave_behind_the_mixin(model)
            elif any(isinstance(v, AsyncObjects) for c in model.__mro__ for v in vars(c).values()):
                own_asave(model, "asave()")
        except NotImplementedError as refused:
            found.append(checks.Warning(str(refused), obj=model, id="asyncopation.W001"))
    return found


def check_async_models(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[checks.CheckMessage]:
    """``asyncopation.W002``: an ``AsyncModel`` whose ``adelete()`` or ``arefresh_from_db()`` is refused, because it
    overrides the synchronous method only (ADR-0019)."""
    from asyncopation._django.overrides import is_async_model, refuse_bypassed

    found: list[checks.CheckMessage] = []
    for model in filter(is_async_model, _models(app_configs)):
        for name in ("delete", "refresh_from_db"):
            try:
                refuse_bypassed(model, name)
            except NotImplementedError as refused:
                found.append(checks.Warning(str(refused), obj=model, id="asyncopation.W002"))
    return found


def _models(app_configs: Sequence[AppConfig] | None) -> Iterator[Any]:
    for config in apps.get_app_configs() if app_configs is None else app_configs:
        yield from config.get_models()
