"""``Param``: the place of a value in the filters of a declared query, and how a value gets there
(ADR-0020).

The SQL of a filter can depend on its value: ``None`` becomes ``IS NULL``, a number outside the column's
range empties the query. So nothing here writes SQL. The first evaluation compiles the QuerySet with the
values in the place of the ``Param``s, with the lookups Django builds for them (:func:`fill`), and notes
which parameters came from which filter. A later one runs the same lookup's ``process_rhs`` on the new
value (:meth:`Slot.bind`) and the noted SQL is used only when that part of it is the same. No I/O.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from django.core.exceptions import EmptyResultSet, FieldError, FullResultSet
from django.db.models import Q
from django.db.models.expressions import BaseExpression, Col
from django.db.models.fields import related_lookups
from django.db.models.functions.datetime import TimezoneMixin
from django.db.models.lookups import Exact, Lookup
from django.db.models.sql.query import Query

from asyncopation._django import query as dq

__all__ = [
    "Notes",
    "Param",
    "Slot",
    "bind",
    "check_value",
    "end_fill",
    "fill",
    "param_names",
    "slots_of",
]

_LOOKUPS = frozenset({"exact", "gt", "gte", "lt", "lte"})
# The modules whose comparisons were read: outside `process_rhs`, their SQL reads the value only for a
# boolean column.
_MODULES = frozenset({Exact.__module__, related_lookups.__name__})
# What compiling calls on the field of an expression, and on the field of a column that is compared with a
# constant.
_OF_AN_EXPRESSION = (
    "select_format",
    "get_db_prep_value",
    "get_db_prep_save",
    "get_placeholder",
    "get_placeholder_sql",
    "get_internal_type",
    "db_type",
    "cast_db_type",
)
_OF_A_CONSTANT = ("get_db_prep_value", "get_internal_type")


class Param(BaseExpression):
    """The value of a filter that is given at each evaluation of a declared query::

    by_author = declare(Book.objects.filter(author=Param("author"), pages__gt=Param("pages")))
    books = await by_author.alist(author=1, pages=100)
    """

    def __init__(self, name: str) -> None:
        if not isinstance(name, str) or not name.isidentifier():
            raise ValueError(f"Param() takes a name to use as a keyword argument, not {name!r}")
        super().__init__(output_field=None)
        self.name = name

    def __repr__(self) -> str:
        return f"Param({self.name!r})"

    def __eq__(self, other: object) -> bool:
        return self.name == other.name if isinstance(other, Param) else NotImplemented

    def __hash__(self) -> int:
        return hash((Param, self.name))

    def as_sql(self, compiler: Any, connection: Any, **extra_context: Any) -> Any:
        raise NotImplementedError(
            f"{self!r} has no value: it can only be compared with a column in a filter() of a QuerySet"
            " that is evaluated through asyncopation.declare()"
        )


class _Noted:
    """A prepared value on its way through ``as_sql()``, to find its place in the parameters."""

    __slots__ = ("slot", "value")

    def __init__(self, slot: int, value: Any) -> None:
        self.slot = slot
        self.value = value


@dataclass(frozen=True, slots=True)
class Slot:
    """One filter with a ``Param``: how to prepare a value, and where it goes."""

    name: str
    lookup_class: Any
    lhs: Any
    sql: str
    positions: tuple[int, ...]


def bind(
    slots: tuple[Slot, ...],
    params: tuple[Any, ...],
    values: Mapping[str, Any],
    compiler: Any,
    connection: Any,
) -> tuple[Any, ...] | None:
    """``params`` with ``values`` in their places; None when one of them compiles to other SQL."""
    bound = list(params)
    for slot in slots:
        lookup = _lookup(slot.lookup_class, slot.lhs, slot.name, values[slot.name])
        try:
            sql, prepared = lookup.process_rhs(compiler, connection)
        except (EmptyResultSet, FullResultSet):
            return None
        if sql != slot.sql or len(prepared) != 1:
            return None
        for position in slot.positions:
            bound[position] = prepared[0]
    return tuple(bound)


def _lookup(lookup_class: Any, lhs: Any, name: str, value: Any) -> Any:
    lookup = lookup_class(lhs, value)
    if lookup.rhs is None:  # `get_prep_value()` of a field may turn a value into NULL
        raise _null(name)
    return lookup


def _null(name: str) -> ValueError:
    return ValueError(
        f"{name} is NULL: a comparison with NULL is another query (filter(field__isnull=True))"
    )


def check_value(name: str, value: Any) -> None:
    """Refuse what would make another query of the filter than a comparison with one value."""
    if value is None:
        raise _null(name)
    if hasattr(value, "resolve_expression") or hasattr(value, "_meta"):
        raise TypeError(f"{name} takes a value, such as a key, not a {type(value).__name__}")


def _places(where: Any) -> Iterator[tuple[Any, int]]:
    """Every node of a where tree that is not a where tree itself: its parent and its index."""
    for index, child in enumerate(where.children):
        if hasattr(child, "children"):
            yield from _places(child)
        else:
            yield where, index


def param_names(queryset: Any) -> frozenset[str]:
    """The names of the ``Param``s in the filters of ``queryset``. ``NotImplementedError`` for one that is not
    compared with a column there (``Param.as_sql`` refuses what is not found here)."""
    query, names = queryset.query, set()
    for where, index in _places(query.where):
        node = where.children[index]
        if _has_param(node):
            _check_lookup(node)
            names.add(node.rhs.name)
        elif _mentions(node):
            raise NotImplementedError(f"a Param inside an expression is not supported: {node!r}")
    if any(map(_mentions, _outside_the_filters(query))) or _prefetches(queryset):
        raise NotImplementedError(
            "a Param can only be compared with a column in a filter() of the declared QuerySet itself: not in"
            " its annotations, its ordering, a prefetch, a union or an inner query"
        )
    return frozenset(names)


def _outside_the_filters(query: Any) -> Iterator[Any]:
    yield from query.annotations.values()
    yield from query.order_by
    yield from query.combined_queries


def _prefetches(queryset: Any) -> bool:
    """Whether the QuerySet of a ``Prefetch`` of ``queryset`` has a ``Param``."""
    inner = [getattr(lookup, "queryset", None) for lookup in dq.prefetch_lookups(queryset)]
    return any(q is not None and (_mentions(q.query) or _prefetches(q)) for q in inner)


def _mentions(node: Any) -> bool:
    """Whether there is a ``Param`` anywhere in ``node``, inner queries included."""
    for inner in _flat(node):
        if isinstance(inner, Param):
            return True
        if isinstance(inner, Query):
            filters = (where.children[index] for where, index in _places(inner.where))
            if any(map(_mentions, (*filters, *_outside_the_filters(inner)))):
                return True
    return False


def _has_param(node: Any) -> bool:
    return isinstance(node, Lookup) and isinstance(node.rhs, Param)


def _check_lookup(lookup: Any) -> None:
    if (
        lookup.lookup_name not in _LOOKUPS
        or type(lookup).__module__ not in _MODULES
        or not isinstance(lookup.lhs, Col)
    ):
        raise NotImplementedError(
            f"{lookup.rhs!r} in {type(lookup).__name__}({lookup.lhs!r}): a Param can only be compared with a"
            " column, with Django's own exact, gt, gte, lt or lte"
        )
    if not _is_django_s_choice(lookup):
        raise NotImplementedError(
            f"{lookup.rhs!r} in {type(lookup).__name__}(...) as an expression: Django does not prepare its value"
            " as one of the column; write the filter with a keyword, as in filter(field__gte=Param(...))"
        )
    if lookup.lhs.conditional:
        raise NotImplementedError(
            f"{lookup.rhs!r} for the boolean {lookup.lhs.target.name!r}: its SQL depends on the value;"
            " declare a query for each"
        )


def _is_django_s_choice(lookup: Any) -> bool:
    """Whether ``filter(field__gte=...)`` built ``lookup``: with the column. The one of
    ``filter(GreaterThanOrEqual(F("field"), ...))`` was built with an ``F``, which has no field to prepare a value."""
    _path, args, _kwargs = lookup.deconstruct()
    return bool(args) and isinstance(args[0], Col)


def fill(query: Any, values: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """Put ``values`` in the place of the ``Param``s of ``query`` (a private copy): the lookup Django builds
    for each. The filled lookups mark their parameters, which :func:`slots_of` reads back."""
    filled: list[tuple[str, Any]] = []
    for where, index in list(_places(query.where)):
        lookup = where.children[index]
        if _has_param(lookup):
            name = lookup.rhs.name
            own = _lookup(type(lookup), lookup.lhs, name, values[name])
            own.process_rhs = _noting(own.process_rhs, own, len(filled))
            where.children[index] = own
            filled.append((name, own))
    return filled


def _noting(process_rhs: Any, lookup: Any, slot: int) -> Any:
    def noting(compiler: Any, connection: Any) -> Any:
        sql, params = process_rhs(compiler, connection)
        lookup.noted = (sql, len(params))
        return sql, [_Noted(slot, param) for param in params]

    return noting


def slots_of(
    filled: list[tuple[str, Any]], params: tuple[Any, ...]
) -> tuple[tuple[Any, ...], tuple[Any, ...], tuple[Slot, ...] | None]:
    """The parameters as they are sent, the same without the values, and where the ``Param``s are in them: None
    when a filter did not compile to exactly one parameter, so that nothing can be reused."""
    places: list[list[int]] = [[] for _ in filled]
    sent, blank = list(params), list(params)
    for position, param in enumerate(params):
        if isinstance(param, _Noted):
            places[param.slot].append(position)
            sent[position], blank[position] = param.value, None
        elif isinstance(param, Param):  # a part of a value, which Django passed on as it is
            param.as_sql(None, None)
    slots = []
    for (name, lookup), positions in zip(filled, places, strict=True):
        sql, count = getattr(lookup, "noted", ("", 0))
        if count == 1:  # `positions` is empty when another filter emptied this part of the query
            slots.append(Slot(name, type(lookup), lookup.lhs, sql, tuple(positions)))
    return tuple(sent), tuple(blank), tuple(slots) if len(slots) == len(filled) else None


def end_fill(filled: list[tuple[str, Any]]) -> None:
    """Empty the lookups of :func:`fill`, which nothing reads after the compilation: they refer to themselves,
    and the compiler that is kept refers to them and so to the values."""
    for _name, lookup in filled:
        vars(lookup).clear()


class Notes:
    """What one compilation compiled that another evaluation may compile to other SQL."""

    def __init__(self) -> None:
        self._compiler: Any = None
        self._found = False

    def watch(self, compiler: Any) -> None:
        """Note what ``compiler`` compiles from now on."""
        self._compiler = compiler
        compile_ = compiler.compile

        def compile_and_note(node: Any) -> Any:
            self._found = self._found or any(map(_may_change, _flat(node)))
            return compile_(node)

        compiler.compile = compile_and_note

    def end(self) -> None:
        if self._compiler is not None:
            del self._compiler.compile  # a reference to the compiler itself

    @property
    def always_the_same(self) -> bool:
        """Whether every evaluation compiles the same SQL. A filter on a window function (``qualify``) and a
        union have inner queries with compilers of their own, whose expressions were not noted."""
        compiler = self._compiler
        return not self._found and compiler.qualify is None and not compiler.query.combinator


def _flat(node: Any) -> Iterator[Any]:
    if isinstance(node, Q):  # of a `When` that is not resolved yet
        for inner in node.flatten():
            if not isinstance(inner, Q):
                yield from _flat(inner)
        return
    yield node
    sources = getattr(node, "get_source_expressions", None)
    for source in () if sources is None else sources():
        if source is not None:
            yield from _flat(source)


def _may_change(expression: Any) -> bool:
    """Whether another evaluation may compile ``expression`` to something else: it is not Django's (its
    ``as_sql()`` may read anything), has a time zone (the active one), is a subquery, which has a compiler of its
    own, or calls code of a field that is not Django's. The code of the column of a ``Param`` runs for every
    value anyway."""
    if not _is_django_s(type(expression)):
        return True
    if isinstance(expression, (TimezoneMixin, Query)):
        return True
    if isinstance(expression, Lookup):
        # A filled lookup has its own `process_rhs`.
        return "process_rhs" not in vars(expression) and _field_writes(
            expression.lhs, _OF_A_CONSTANT
        )
    return _field_writes(
        expression, ("select_format",) if isinstance(expression, Col) else _OF_AN_EXPRESSION
    )


def _is_django_s(code: Any) -> bool:
    return getattr(code, "__module__", "").startswith("django.")


def _field_writes(expression: Any, names: tuple[str, ...]) -> bool:
    """Whether the field of ``expression``, or the one its foreign key points to, has a method of ``names`` that is
    not Django's."""
    try:
        field = getattr(expression, "_output_field_or_none", None)
    except FieldError:  # mixed types: Django has not asked for it either, or it would raise
        return False
    return any(
        not _is_django_s(getattr(type(f), name))
        for f in (field, getattr(field, "target_field", None))
        for name in names
        if hasattr(type(f), name)
    )
