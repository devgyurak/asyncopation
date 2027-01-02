"""``AsyncModel``: Django's own spelling of the instance methods, on Asyncopation's connection (ADR-0019)."""

from __future__ import annotations

import sys
from collections.abc import Coroutine, Iterable
from inspect import markcoroutinefunction
from typing import TYPE_CHECKING, Any

from django.db.models import Model

from asyncopation import deletion, writes
from asyncopation._django import overrides
from asyncopation._django import save as ds
from asyncopation._django.versions import Caller, caller_of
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

    # To a type checker the methods are the ones of `Model`: ours are plain functions returning a coroutine
    # (incompatible with its `async def` methods) and set `alters_data` on the function, which is reported.
    if not TYPE_CHECKING:
        # The class a call is written in is that of the calling frame, so each is a function that returns the
        # coroutine: inside of it the frame would be the one that awaits.
        @markcoroutinefunction
        def asave(
            self: Any,
            *,
            force_insert: bool | tuple[Any, ...] = False,
            force_update: bool = False,
            using: str | None = None,
            update_fields: Iterable[str] | None = None,
        ) -> Coroutine[Any, Any, None]:
            """:func:`asyncopation.asave` of this instance."""
            given: dict[str, Any] = {
                "force_insert": force_insert,
                "force_update": force_update,
                "using": using,
                "update_fields": update_fields,
            }
            return _asave(self, given, caller_of(sys._getframe(1), type(self).__mro__))

        asave.alters_data = True  # templates do not call it

        @markcoroutinefunction
        def adelete(
            self: Any, using: str | None = None, keep_parents: bool = False
        ) -> Coroutine[Any, Any, tuple[int, dict[str, int]]]:
            """:func:`asyncopation.adelete` of this instance."""
            given = {"using": using, "keep_parents": keep_parents}
            return _adelete(self, given, caller_of(sys._getframe(1), type(self).__mro__))

        adelete.alters_data = True

        @markcoroutinefunction
        def arefresh_from_db(
            self: Any,
            using: str | None = None,
            fields: Iterable[str] | None = None,
            from_queryset: Any = None,
        ) -> Coroutine[Any, Any, None]:
            """:func:`asyncopation.arefresh_from_db` of this instance."""
            caller = caller_of(sys._getframe(1), type(self).__mro__)
            return _arefresh(self, using, fields, from_queryset, caller)


async def _asave(obj: Any, given: dict[str, Any], caller: Caller) -> None:
    if overrides.next_behind_the_mixin(type(obj), "save", caller, is_ported=ds.is_user_save):
        await super(AsyncModel, obj).asave(**ds.given_options(given))
    else:
        await writes.api.asave_port(obj, **given)


async def _adelete(obj: Any, given: dict[str, Any], caller: Caller) -> tuple[int, dict[str, int]]:
    if overrides.next_behind_the_mixin(type(obj), "delete", caller):
        return await super(AsyncModel, obj).adelete(**ds.given_options(given))
    return await deletion.api.adelete_port(obj, **given)


async def _arefresh(
    obj: Any, using: str | None, fields: Iterable[str] | None, from_queryset: Any, caller: Caller
) -> None:
    overrides.next_behind_the_mixin(type(obj), "refresh_from_db", caller)
    await refresh_base(obj, using, fields, from_queryset)


# Migrations of a model write the class down: as `asyncopation.AsyncModel`.
AsyncModel.__module__ = "asyncopation"
