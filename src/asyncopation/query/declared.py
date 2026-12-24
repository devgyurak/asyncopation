"""``declare()``: a QuerySet that is compiled once and evaluated with other values (ADR-0020)."""

from __future__ import annotations

import copy
from typing import Any

from asyncopation._django import params as dp
from asyncopation._django import query as dq
from asyncopation._django.params import Param
from asyncopation.engine.declared import Declared
from asyncopation.query.queryset import aq

__all__ = ["DeclaredQuery", "Param", "declare"]

Param.__module__ = "asyncopation"


def declare(queryset: Any) -> DeclaredQuery:
    """``queryset`` as a query that is evaluated many times, with a value for each :class:`Param` in it::

        book_by_pk = declare(Book.objects.filter(pk=Param("pk")))
        book = await book_by_pk.aget(pk=1)

    ``queryset`` is a QuerySet, a manager or what ``aq()`` / ``aobjects`` give. It is copied and stays as it is
    now: a manager whose ``get_queryset()`` depends on the request does so only for this call."""
    return DeclaredQuery(copy.copy(aq(queryset)).queryset)


class DeclaredQuery:
    """What :func:`declare` returns. Every method takes one keyword argument for each ``Param`` and gives what the
    method of the same name gives for the QuerySet with those values; nothing is cached but the SQL."""

    __slots__ = ("_all", "_first", "_get", "_limit", "_model", "_names")

    def __init__(self, queryset: Any) -> None:
        dq.iterable_kind(queryset)  # refuse unsupported iterables before any I/O
        self._names = dp.param_names(queryset.query)
        self._model = queryset.model
        self._all = Declared(queryset)
        clone = dq.get_clone(queryset, (), {})
        # On a server that cannot limit `SELECT ... FOR UPDATE` (none of ours) Django would leave it out.
        self._limit = dq.get_limit(clone, supports_limit=True)
        self._get = Declared(clone)
        self._first = Declared(dq.first_queryset(queryset)[:1])

    def __repr__(self) -> str:
        return f"<DeclaredQuery of {self._model._meta.label} with {sorted(self._names)}>"

    async def alist(self, /, **values: Any) -> list[Any]:
        """The rows, as ``alist()``."""
        return await self._all.evaluate(self._checked(values))

    async def aget(self, /, **values: Any) -> Any:
        """The one object, as ``aget()``, or Django's ``DoesNotExist`` / ``MultipleObjectsReturned``."""
        rows = await self._get.evaluate(self._checked(values))
        return dq.get_result(self._model, rows, self._limit)

    async def afirst(self, /, **values: Any) -> Any:
        """The first object or None, as ``afirst()``."""
        rows = await self._first.evaluate(self._checked(values))
        return rows[0] if rows else None

    def _checked(self, values: dict[str, Any]) -> dict[str, Any]:
        if values.keys() != self._names:
            raise TypeError(f"{self!r} was called with {sorted(values)}")
        for name, value in values.items():
            dp.check_value(name, value)
        return values
