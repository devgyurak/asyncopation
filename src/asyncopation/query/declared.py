"""``declare()``: a QuerySet that is compiled once and evaluated with other values (ADR-0020)."""

from __future__ import annotations

import copy
from functools import cached_property
from typing import Any

from asyncopation._django import params as dp
from asyncopation._django import query as dq
from asyncopation._django.own_reads import refuse_own_reads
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
    wrapper = copy.copy(aq(queryset))
    return DeclaredQuery(wrapper.queryset, wrapper._manager)


class DeclaredQuery:
    """What :func:`declare` returns. Every method takes one keyword argument for each ``Param`` and gives what the
    method of the same name gives for the QuerySet with those values; nothing is cached but the SQL."""

    def __init__(self, queryset: Any, manager: Any = None) -> None:
        dq.iterable_kind(queryset)  # refuse unsupported iterables before any I/O
        self._names = dp.param_names(queryset)
        self._model = queryset.model
        self._all = Declared(queryset)
        self._manager = manager

    # At the first call: Django refuses `get()` or `first()` of some QuerySets it evaluates.
    @cached_property
    def _get(self) -> tuple[Declared, int | None]:
        refuse_own_reads(self._manager, self._all.queryset, "get", "aget() of a declared query")
        clone = dq.get_clone(self._all.queryset, (), {})
        # On a server that cannot limit `SELECT ... FOR UPDATE` (none of ours) Django would leave it out.
        limit = dq.get_limit(clone, supports_limit=True)
        return Declared(clone), limit

    @cached_property
    def _first(self) -> Declared:
        refuse_own_reads(self._manager, self._all.queryset, "first", "afirst() of a declared query")
        return Declared(dq.first_queryset(self._all.queryset)[:1])

    def __repr__(self) -> str:
        return f"<DeclaredQuery of {self._model._meta.label} with {sorted(self._names)}>"

    async def alist(self, /, **values: Any) -> list[Any]:
        """The rows, as ``alist()``."""
        return await self._all.evaluate(self._checked(values))

    async def aget(self, /, **values: Any) -> Any:
        """The one object, as ``aget()``, or Django's ``DoesNotExist`` / ``MultipleObjectsReturned``."""
        given = self._checked(values)
        declared, limit = self._get
        return dq.get_result(self._model, await declared.evaluate(given), limit)

    async def afirst(self, /, **values: Any) -> Any:
        """The first object or None, as ``afirst()``."""
        given = self._checked(values)
        rows = await self._first.evaluate(given)
        return rows[0] if rows else None

    def _checked(self, values: dict[str, Any]) -> dict[str, Any]:
        if values.keys() != self._names:
            raise TypeError(f"{self!r} was called with {sorted(values)}")
        for name, value in values.items():
            dp.check_value(name, value)
        return values
