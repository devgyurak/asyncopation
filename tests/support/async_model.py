"""Models with ``AsyncModel`` (their own registry, no tables) and what their methods do (ADR-0019)."""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any

from django.apps.registry import Apps
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import models
from django.db.migrations.writer import MigrationWriter

import asyncopation
from asyncopation import AsyncModel, adelete, arefresh_from_db, asave, asave_base, asave_override
from asyncopation.apps import check_async_models, check_save_overrides

_registry = Apps()
CALLS: list[str] = []


def _meta(**options: Any) -> type:
    return type("Meta", (), {"app_label": "async_model", "apps": _registry, **options})


class Named(models.Model):
    name = models.CharField(max_length=20)

    Meta = _meta(abstract=True)

    def __str__(self) -> str:
        return self.name


class WithOwnSync(Named):
    """Django's way: the synchronous methods only."""

    Meta = _meta(abstract=True)

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        return super().delete(*args, **kwargs)

    def refresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        super().refresh_from_db(*args, **kwargs)


class Marked(Named):
    """A base class of a project that used ``asave_override`` before."""

    Meta = _meta(abstract=True)

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)

    @asave_override
    async def asave(self, *, using: str | None = None) -> None:  # ty: ignore[incompatible-method-override] - fewer arguments
        CALLS.append("marked")
        await asave_base(self, using=using)


class Unmarked(Named):
    """A base class whose methods end in Django's."""

    Meta = _meta(abstract=True)

    async def asave(self, *args: Any, **kwargs: Any) -> None:
        await super().asave(*args, **kwargs)

    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        return await super().adelete(*args, **kwargs)

    async def arefresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        await super().arefresh_from_db(*args, **kwargs)


class Plain(AsyncModel, Named):
    Meta = _meta()


class PlainChild(Plain):
    Meta = _meta(proxy=True)


class OwnSync(AsyncModel, WithOwnSync):
    Meta = _meta()


class BehindMarked(AsyncModel, Marked):
    Meta = _meta()


class BehindUnmarked(AsyncModel, Unmarked):
    Meta = _meta()


class Twins(AsyncModel, WithOwnSync):
    """Both spellings; the ``async def`` ones end in ``super()``."""

    Meta = _meta()

    async def asave(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("own asave")
        await super().asave(*args, **kwargs)

    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        CALLS.append("own adelete")
        return await super().adelete(*args, **kwargs)

    async def arefresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("own arefresh_from_db")
        await super().arefresh_from_db(*args, **kwargs)


class BothInOneClass(AsyncModel, Named):
    """The way the guide shows it."""

    Meta = _meta()

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)

    async def asave(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("own asave")
        await super().asave(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        return super().delete(*args, **kwargs)

    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        CALLS.append("own adelete")
        return await super().adelete(*args, **kwargs)

    def refresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        super().refresh_from_db(*args, **kwargs)

    async def arefresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("own arefresh_from_db")
        await super().arefresh_from_db(*args, **kwargs)


class OnlyAsync(AsyncModel, Named):
    """Its own ``async def`` methods and none of the synchronous ones."""

    Meta = _meta()

    async def asave(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("own asave")
        await super().asave(*args, **kwargs)

    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        CALLS.append("own adelete")
        return await super().adelete(*args, **kwargs)

    async def arefresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("own arefresh_from_db")
        await super().arefresh_from_db(*args, **kwargs)


class NewerSync(Twins):
    """Overrides the synchronous methods below the class whose twins it inherits."""

    Meta = _meta(proxy=True)

    save = WithOwnSync.save
    delete = WithOwnSync.delete
    refresh_from_db = WithOwnSync.refresh_from_db


class SyncOnly(AsyncModel, WithOwnSync):
    """A base class that overrides the synchronous methods only, for others to derive from."""

    Meta = _meta(abstract=True)


class BothBelowSyncOnly(SyncOnly):
    """Both spellings: `super().save()` runs the one of `WithOwnSync`, `super().asave()` does not."""

    Meta = _meta()

    save = WithOwnSync.save
    delete = WithOwnSync.delete
    refresh_from_db = WithOwnSync.refresh_from_db

    async def asave(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("own asave")
        await super().asave(*args, **kwargs)

    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        CALLS.append("own adelete")
        return await super().adelete(*args, **kwargs)

    async def arefresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("own arefresh_from_db")
        await super().arefresh_from_db(*args, **kwargs)


class BothOfBoth(Twins):
    """Both spellings below a class that has both."""

    Meta = _meta(proxy=True)

    save = WithOwnSync.save
    delete = WithOwnSync.delete
    refresh_from_db = WithOwnSync.refresh_from_db

    async def asave(self, *args: Any, **kwargs: Any) -> None:
        await super().asave(*args, **kwargs)

    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        return await super().adelete(*args, **kwargs)

    async def arefresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        await super().arefresh_from_db(*args, **kwargs)


class MarkedBelowSyncOnly(SyncOnly):
    """Its `asave()` says that it does the work of every `save()`."""

    Meta = _meta()

    save = WithOwnSync.save

    @asave_override
    async def asave(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("marked")
        await super().asave(*args, **kwargs)


class DjangoSAgain(OwnSync):
    """Django's methods again: nothing behind them runs in Django either."""

    Meta = _meta(proxy=True)

    save = models.Model.save
    delete = models.Model.delete
    refresh_from_db = models.Model.refresh_from_db


class InFrontOfUnmarked(AsyncModel, Unmarked):
    """Its `super().asave()` would reach `Unmarked`'s, and Django's thread."""

    Meta = _meta()

    async def asave(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("own asave")
        await super().asave(*args, **kwargs)

    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        CALLS.append("own adelete")
        return await super().adelete(*args, **kwargs)

    async def arefresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("own arefresh_from_db")
        await super().arefresh_from_db(*args, **kwargs)


class LateMixin(WithOwnSync):
    Meta = _meta()


class Library:
    """A class with twins of its own that knows nothing of ``AsyncModel``, in front of it."""

    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        return await super().adelete(*args, **kwargs)  # ty: ignore[missing-attribute]

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        return super().delete(*args, **kwargs)  # ty: ignore[missing-attribute]


class InFrontOfPlain(Library, Plain):
    Meta = _meta(proxy=True)


class Audit(AsyncModel):
    """A mixin of a project with more to do in the ``async def`` methods, which knows no other class."""

    async def asave(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("audit asave")
        await super().asave(*args, **kwargs)  # ty: ignore[missing-attribute]

    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        CALLS.append("audit adelete")
        return await super().adelete(*args, **kwargs)  # ty: ignore[missing-attribute]

    async def arefresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        CALLS.append("audit arefresh_from_db")
        await super().arefresh_from_db(*args, **kwargs)  # ty: ignore[missing-attribute]


class AuditBesideSyncOnly(Audit, SyncOnly):
    """`super()` of `Audit` passes the synchronous methods of `WithOwnSync`."""

    Meta = _meta()


class TwinsWithAudit(Audit, SyncOnly):
    """The same with methods that stand for those of `WithOwnSync`."""

    Meta = _meta()

    async def asave(self, *args: Any, **kwargs: Any) -> None:
        await super().asave(*args, **kwargs)

    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        return await super().adelete(*args, **kwargs)

    async def arefresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        await super().arefresh_from_db(*args, **kwargs)


class BothInFrontOfPlain(InFrontOfPlain):
    """Twins that derive from `AsyncModel`, in front of the ones that do not."""

    Meta = _meta(proxy=True)

    async def adelete(self, *args: Any, **kwargs: Any) -> Any:
        CALLS.append("own adelete")
        return await super().adelete(*args, **kwargs)


class User(AsyncModel, AbstractBaseUser):
    name = models.CharField(max_length=20)

    USERNAME_FIELD = "name"

    Meta = _meta()


class UserWithBoth(User):
    """Both spellings in front of `AbstractBaseUser.save()`, whose work the port does."""

    Meta = _meta(proxy=True)

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)

    async def asave(self, *args: Any, **kwargs: Any) -> None:
        await super().asave(*args, **kwargs)


MODELS = [
    Plain,
    PlainChild,
    OwnSync,
    BehindMarked,
    BehindUnmarked,
    Twins,
    BothInOneClass,
    OnlyAsync,
    NewerSync,
    BothBelowSyncOnly,
    AuditBesideSyncOnly,
    TwinsWithAudit,
    BothOfBoth,
    MarkedBelowSyncOnly,
    DjangoSAgain,
    InFrontOfUnmarked,
    LateMixin,
    User,
]
FUNCTIONS: dict[str, Any] = {
    "asave": asave,
    "adelete": adelete,
    "arefresh_from_db": arefresh_from_db,
}


def saved(model: Any) -> Any:
    """An instance of ``model`` as if it had been loaded."""
    obj = model(pk=1, name="n")
    obj._state.adding = False
    obj._state.db = "default"
    return obj


def rows_of(model: Any) -> Any:
    return model._base_manager.all()


def call(obj: Any, name: str) -> Any:
    """``obj.<name>()``, with the calls of the model's own methods forgotten first."""
    CALLS.clear()
    return getattr(obj, name)()


async def error_of(awaitable_of: Any) -> str:
    """The message of the ``NotImplementedError`` a call raises, when called or awaited."""
    try:
        await awaitable_of()
    except NotImplementedError as error:
        return str(error)
    return "no error"


def reported() -> list[tuple[str | None, str]]:
    """The id and the model of every message of the two system checks."""
    config: Any = SimpleNamespace(get_models=lambda: MODELS)
    messages = [*check_save_overrides([config]), *check_async_models([config])]
    return [(message.id, message.obj.__name__) for message in messages]


def signature_of(owner: Any, name: str) -> list[tuple[str, Any, Any]]:
    """The names, kinds and defaults of a method's parameters."""
    parameters = inspect.signature(getattr(owner, name)).parameters.values()
    return [(p.name, p.kind, p.default) for p in parameters]


def define_with_the_mixin_last() -> None:
    type("Wrong", (Named, AsyncModel), {"__module__": __name__, "Meta": _meta()})


def migration_text() -> tuple[str, set[str]]:
    """How a migration writes the base class down."""
    return MigrationWriter.serialize(asyncopation.AsyncModel)
