"""The pure halves of the ported read methods (``_django.reads``, ``_django.in_bulk``) on models the
harness has none of: no ``Meta.ordering``, a ``get_latest_by``, unique constraints, a proxy, and a
QuerySet class whose methods return the QuerySet itself."""

from __future__ import annotations

from typing import Any

from django.apps.registry import Apps
from django.db import models
from django.db.models import (
    FETCH_ONE,  # ty: ignore[missing-module-member] - missing from django-types
    Count,
    QuerySet,
    Sum,
)

from asyncopation import aq
from asyncopation._django import in_bulk, reads
from asyncopation._django import query as dq
from harness.catalog.models import Book
from tests.support.engine.evaluate import CompileEnv
from tests.support.engine.prefetching import BOOK_ROWS, slim_books

_registry = Apps()


class Event(models.Model):
    code = models.CharField(max_length=10)
    place = models.CharField(max_length=10)
    seat = models.IntegerField()
    happened = models.DateField()

    class Meta:
        app_label = "read_halves"
        apps = _registry
        get_latest_by = "happened"
        constraints = (
            models.UniqueConstraint(fields=["code"], name="read_halves_code"),
            models.UniqueConstraint(fields=["place", "seat"], name="read_halves_place_seat"),
        )

    def __str__(self) -> str:
        return self.code


class Festival(Event):
    class Meta:
        app_label = "read_halves"
        apps = _registry
        proxy = True


class _ReturnsItself(QuerySet):
    """A QuerySet class whose methods change and return the QuerySet they are called on."""

    def reverse(self) -> Any:
        return self

    def filter(self, *args: Any, **kwargs: Any) -> Any:
        return self


def raised(call: Any) -> tuple[str, str]:
    """(type, message) of the error ``call()`` raises."""
    try:
        call()
    except Exception as exc:
        return type(exc).__name__, str(exc)
    return "none", ""


def _in_fetch_one(queryset: Any) -> Any:
    dq.set_fetch_mode(queryset, FETCH_ONE)
    return queryset


# -- last / earliest / latest -----------------------------------------------------------------


def last_ordering() -> tuple[tuple[Any, ...], bool]:
    """The ordering ``last()`` gives a QuerySet that has none."""
    query = reads.last_queryset(Event.objects.all()).query
    return query.order_by, query.standard_ordering


def last_of_an_unordered_aggregation() -> tuple[tuple[str, str], tuple[str, str]]:
    """(Django's error, ours) of ``last()`` after an aggregation without an ordering."""
    queryset = Event.objects.values("place").annotate(n=Count("pk"))
    return raised(queryset.last), raised(lambda: reads.last_queryset(queryset))


def latest_ordering() -> tuple[Any, ...]:
    """The ordering of ``latest()`` with a ``get_latest_by`` that is one name."""
    return reads.latest_queryset(Event.objects.all()).query.order_by


def shared_queryset_after(kind: str) -> tuple[bool, str, str]:
    """Build the QuerySet a read evaluates from one whose own methods return it: whether it is
    another one, its fetch mode, and the shared one's mode afterwards."""
    shared = _in_fetch_one(_ReturnsItself(model=Book, query=Book.objects.all().query))
    built = {
        "last": lambda: reads.last_queryset(shared),
        "in-bulk": lambda: in_bulk.batches(_prepared(shared, [1]), 0)[0],
        "in-bulk-of-everything": lambda: in_bulk.whole(_prepared(shared, None)),
    }[kind]()
    modes = [type(dq.queryset_fetch_mode(one)).__name__ for one in (built, shared)]
    return built is not shared, modes[0], modes[1]


class _CountsTheRouter(QuerySet):
    asked = 0

    @property
    def db(self) -> str:
        type(self).asked += 1
        return "default"


def router_calls_of_in_bulk(id_list: Any) -> int:
    """How often preparing ``in_bulk(id_list)`` asks for the QuerySet's alias."""
    _CountsTheRouter.asked = 0
    in_bulk.prepare(_CountsTheRouter(model=Book), id_list)
    return _CountsTheRouter.asked


def _prepared(queryset: Any, id_list: Any) -> in_bulk.InBulk:
    bulk = in_bulk.prepare(queryset, id_list)
    assert bulk is not None
    return bulk


# -- contains / aggregate / explain -----------------------------------------------------------


def contains_a_proxy() -> bool:
    """Whether ``contains()`` of a proxy's instance goes on to a query (a bool answers without one)."""
    answer = reads.contains_queryset(Event.objects.all(), Festival(pk=1))
    return not isinstance(answer, bool)


def aggregate_of_a_distinct_on() -> tuple[tuple[str, str], tuple[str, str]]:
    queryset = Event.objects.distinct("place")
    call = (Sum("seat"),)
    return (
        raised(lambda: queryset.aggregate(*call)),
        raised(lambda: reads.aggregate_query(queryset, call, {})),
    )


def _query_state(query: Any) -> tuple[Any, ...]:
    return query.order_by, query.default_cols, list(query.annotations), query.explain_info


async def query_after(env: CompileEnv, kind: str) -> tuple[Any, Any]:
    """What ``aaggregate`` / ``aexplain`` set on a query, on the wrapper's own before and after."""
    books = aq(Book.objects.order_by("title"))
    before = _query_state(books.queryset.query)
    if kind == "aggregate":
        env.default.queue([(3,)])
        await books.aaggregate(n=Count("pk"))
    else:
        env.default.queue([("Seq Scan",)])
        await books.aexplain()
    return before, _query_state(books.queryset.query)


def explain_option_with_a_comment() -> tuple[tuple[str, str], tuple[str, str]]:
    query = Event.objects.all().query
    options: dict[str, Any] = {"analyze--x": True}
    return (
        raised(lambda: query.explain("default", **options)),
        raised(lambda: reads.explain_query(query, None, options)),
    )


# -- in_bulk ----------------------------------------------------------------------------------


def in_bulk_key(field_name: str) -> tuple[tuple[str, str], str]:
    """(Django's error for an unsliced ``in_bulk`` by ``field_name``, the filter ours builds or its
    error). Django's own check runs before its first query."""
    queryset = Event.objects.none()
    django = raised(lambda: queryset.in_bulk([], field_name=field_name))
    try:
        bulk = in_bulk.prepare(queryset, ["x"], field_name=field_name)
    except ValueError as exc:
        return django, str(exc)
    assert bulk is not None
    return django, bulk.filter_key


def in_bulk_by_a_distinct_on() -> str:
    bulk = in_bulk.prepare(Event.objects.distinct("place"), ["x"], field_name="place")
    assert bulk is not None
    return bulk.filter_key


async def whole_in_bulk(env: CompileEnv) -> tuple[list[int], bool, set[str]]:
    """``ain_bulk()`` without ids: its keys, whether it filled the wrapper's result cache, the modes."""
    books = aq(slim_books())
    env.default.queue(list(BOOK_ROWS))
    found = await books.ain_bulk()
    modes = {type(book._state.fetch_mode).__name__ for book in found.values()}
    return list(found), books.queryset._result_cache is not None, modes
