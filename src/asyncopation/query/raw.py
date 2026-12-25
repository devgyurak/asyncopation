"""``AsyncRawQuerySet``: what ``aq(qs).raw()`` and ``aq(Model.objects.raw(...))`` answer (ADR-0022)."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from typing import Any

from asyncopation._django import raw
from asyncopation.engine.raw import evaluate_raw
from asyncopation.errors import SyncEvaluationError

__all__ = ["AsyncRawQuerySet"]


class AsyncRawQuerySet:
    """Wraps a Django ``RawQuerySet``: model instances from a SQL statement of your own. Nothing runs before
    ``alist()`` or ``async for``."""

    __slots__ = ("_queryset",)

    # What Django's `Prefetch()` asks a QuerySet: the rows are not those of a QuerySet it can filter, so it
    # refuses this one as it refuses a `RawQuerySet`.
    _iterable_class = object

    def __init__(self, queryset: Any) -> None:
        self._queryset = raw.raising(queryset)

    @property
    def queryset(self) -> Any:
        """The wrapped ``RawQuerySet``."""
        return self._queryset

    @property
    def model(self) -> Any:
        return self._queryset.model

    @property
    def db(self) -> str:
        """The alias the statement runs on."""
        return self._queryset.db

    @property
    def raw_query(self) -> str:
        return self._queryset.raw_query

    @property
    def params(self) -> Any:
        return self._queryset.params

    @property
    def translations(self) -> Mapping[str, str]:
        return self._queryset.translations

    async def alist(self) -> list[Any]:
        """Run the statement and return its rows as model instances. A second call returns the same instances
        without a statement."""
        return await evaluate_raw(self._queryset)

    def __aiter__(self) -> AsyncGenerator[Any]:
        return self._iterate()

    async def _iterate(self) -> AsyncGenerator[Any]:
        for obj in await self.alist():
            yield obj

    def prefetch_related(self, *lookups: Any) -> AsyncRawQuerySet:
        """As ``RawQuerySet.prefetch_related()``: the relations are loaded after the rows."""
        return AsyncRawQuerySet(self._queryset.prefetch_related(*lookups))

    def using(self, alias: str) -> AsyncRawQuerySet:
        """The same statement on another database. As in Django, the lookups of an earlier
        ``prefetch_related()`` are not kept."""
        return AsyncRawQuerySet(self._queryset.using(alias))

    def iterator(self) -> Any:
        raise _blocked("iterator()")

    def __iter__(self) -> Any:
        raise _blocked("`for`")

    def __len__(self) -> int:
        raise _blocked("len()")

    def __bool__(self) -> bool:
        raise _blocked("bool()")

    def __getitem__(self, key: Any) -> Any:
        raise _blocked("indexing")

    @property
    def columns(self) -> Any:
        raise _blocked("the columns")

    def __reduce__(self) -> Any:
        raise _blocked("pickling or copying")

    def __repr__(self) -> str:
        return f"<AsyncRawQuerySet: {self.raw_query}>"


def _blocked(what: str) -> SyncEvaluationError:
    return SyncEvaluationError(
        f"{what} on a raw() query would run a blocking database query on the event loop;"
        " await alist() or use `async for` instead"
    )
