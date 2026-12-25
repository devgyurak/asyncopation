"""``AsyncModel``: Django's own spelling of the instance methods, on Asyncopation's connection (ADR-0019)."""

from __future__ import annotations

import sys
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from django.db.models import Model

from asyncopation import deletion, writes
from asyncopation._django import overrides
from asyncopation._django import save as ds
from asyncopation.query.refresh import refresh_base

__all__ = ["AsyncModel"]


class AsyncModel:
    """A mixin whose ``asave()``, ``adelete()`` and ``arefresh_from_db()`` replace Django's, which run the
    synchronous method in a thread, on Django's own connection::

        class Book(AsyncModel, models.Model):
            ...

        await book.asave()

    It comes before ``models.Model``. A model that overrides ``save()``, ``delete()`` or ``refresh_from_db()``
    defines the ``async def`` method as well, which ends in ``await super().asave(...)``; without one the
    method raises ``NotImplementedError``. It adds no field and no migration."""

    _asyncopation_async_model = True

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        mro = cls.__mro__
        if Model in mro and mro.index(Model) < mro.index(AsyncModel):
            raise TypeError(
                f"{cls.__name__}: Django's methods come before AsyncModel's; write AsyncModel first, as in"
                f" `class {cls.__name__}(AsyncModel, models.Model)`"
            )

    # To a type checker the methods are the ones of `Model`, whose stubs differ from Django 6.1: with ours in
    # front of them it would report every model.
    if not TYPE_CHECKING:

        async def asave(
            self: Any,
            *,
            force_insert: bool | tuple[Any, ...] = False,
            force_update: bool = False,
            using: str | None = None,
            update_fields: Iterable[str] | None = None,
        ) -> None:
            """:func:`asyncopation.asave` of this instance."""
            given: dict[str, Any] = {
                "force_insert": force_insert,
                "force_update": force_update,
                "using": using,
                "update_fields": update_fields,
            }
            caller = sys._getframe(1)
            if overrides.next_behind_the_mixin(
                type(self), "save", caller, is_ported=ds.is_user_save
            ):
                await super().asave(**ds.given_options(given))
            else:
                await writes.api.asave_port(self, **given)

        asave.alters_data = True  # templates do not call it

        async def adelete(
            self: Any, using: str | None = None, keep_parents: bool = False
        ) -> tuple[int, dict[str, int]]:
            """:func:`asyncopation.adelete` of this instance."""
            if overrides.next_behind_the_mixin(type(self), "delete", sys._getframe(1)):
                given = {"using": using, "keep_parents": keep_parents}
                return await super().adelete(**ds.given_options(given))
            return await deletion.api.adelete_port(self, using=using, keep_parents=keep_parents)

        adelete.alters_data = True

        async def arefresh_from_db(
            self: Any,
            using: str | None = None,
            fields: Iterable[str] | None = None,
            from_queryset: Any = None,
        ) -> None:
            """:func:`asyncopation.arefresh_from_db` of this instance."""
            overrides.next_behind_the_mixin(type(self), "refresh_from_db", sys._getframe(1))
            await refresh_base(self, using, fields, from_queryset)


# Migrations of a model write the class down: as `asyncopation.AsyncModel`.
AsyncModel.__module__ = "asyncopation"
