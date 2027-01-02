"""Django app config: ``INSTALLED_APPS = ["asyncopation", ...]`` runs ``configure()`` at ``ready()``.

An entry module above every layer (ADR-0004): nothing imports it, and it reaches
``asyncopation.connection`` only inside ``ready()``, and the facade only in the system check, so that importing it
stays light.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

from django.apps import AppConfig, apps
from django.conf import settings
from django.core import checks


class AsyncopationConfig(AppConfig):
    name = "asyncopation"

    def ready(self) -> None:
        from asyncopation.connection.lifecycle import configure

        configure()
        checks.register(check_save_overrides, checks.Tags.models)
        checks.register(check_async_models, checks.Tags.models)
        checks.register(check_skipped_iteration, checks.Tags.models)
        if apps.is_installed("django.contrib.auth"):
            checks.register(check_user_model, checks.Tags.models)


def check_save_overrides(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[checks.CheckMessage]:
    """``asyncopation.W001``: a model with ``aobjects``, or an ``AsyncModel``, that ``asave()`` and ``acreate()``
    refuse, because it overrides ``save()`` without an ``asave()`` of its own (ADR-0014 Decision 2). Other models
    are not reported: a project that never saves them with Asyncopation has nothing to do."""
    from asyncopation._django.overrides import is_async_model
    from asyncopation._django.save import asave_behind_the_mixin, own_asave

    found: list[checks.CheckMessage] = []
    for model in _models(app_configs):
        try:
            if is_async_model(model):
                asave_behind_the_mixin(model)
            elif _has_aobjects(model):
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


def check_skipped_iteration(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[checks.CheckMessage]:
    """``asyncopation.W004``: a model with ``aobjects``, or an ``AsyncModel``, with a manager whose class or QuerySet
    class overrides a method that Asyncopation does not call for the rows of a query (ADR-0023 Decision 11).
    Nothing is refused for it: some of them change no row, or only in some cases."""
    from asyncopation._django.overrides import is_async_model
    from asyncopation._django.own_iteration import skipped_iteration

    return [
        checks.Warning(
            f"{model.__name__}.{manager.name}: {owner.__qualname__} overrides {name}(), which asyncopation does"
            " not call for the rows of a query, so aq() and aobjects can give other rows than Django",
            hint=(
                "Look at what the override does. If it changes no row that you read with asyncopation, silence"
                " this warning with SILENCED_SYSTEM_CHECKS = ['asyncopation.W004']."
            ),
            obj=model,
            id="asyncopation.W004",
        )
        for model in _models(app_configs)
        if is_async_model(model) or _has_aobjects(model)
        for manager, owner, name in skipped_iteration(model)
    ]


def check_user_model(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[checks.CheckMessage]:
    """For projects that list our ``ModelBackend`` or a subclass (ADR-0026 Decision 5). ``asyncopation.W003``: a user model that
    ``aauthenticate()`` and ``alogin()`` refuse. ``auth.E003``: a ``USERNAME_FIELD`` that is not unique, which Django
    lowers to a warning when a backend is not its own."""
    from asyncopation._django.save import own_asave, refuse_steps
    from asyncopation._django.user_model import lists_ours, not_unique, only_model_backends

    if not lists_ours():
        return []
    model = apps.get_model(settings.AUTH_USER_MODEL)
    if model not in _models(app_configs):
        return []
    found: list[checks.CheckMessage] = []
    try:
        if not own_asave(model, "aauthenticate()"):
            refuse_steps(model, "aauthenticate()")
    except NotImplementedError as refused:
        found.append(checks.Warning(str(refused), obj=model, id="asyncopation.W003"))
    if only_model_backends() and (problem := not_unique(model)):
        found.append(checks.Error(problem, obj=model, id="auth.E003"))
    return found


def _models(app_configs: Sequence[AppConfig] | None) -> Iterator[Any]:
    for config in apps.get_app_configs() if app_configs is None else app_configs:
        yield from config.get_models()


def _has_aobjects(model: Any) -> bool:
    from asyncopation.query import AsyncObjects

    attributes: dict[str, Any] = {}
    for klass in reversed(model.__mro__):
        attributes.update(vars(klass))  # `aobjects = None` takes an inherited one away
    return any(isinstance(value, AsyncObjects) for value in attributes.values())
