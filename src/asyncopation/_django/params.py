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

from django.core.exceptions import EmptyResultSet, FullResultSet
from django.db.models.expressions import BaseExpression, Col
from django.db.models.fields import related_lookups
from django.db.models.functions.datetime import TimezoneMixin
from django.db.models.lookups import Exact, Lookup
from django.db.models.sql.query import Query

__all__ = [
    "Param",
    "Slot",
    "bind",
    "check_value",
    "compiled",
    "fill",
    "note_compiled",
    "param_names",
    "slots_of",
]

_LOOKUPS = frozenset({"exact", "gt", "gte", "lt", "lte"})
# The modules whose comparisons were read: outside `process_rhs`, their SQL reads the value only for a
# boolean column.
_MODULES = frozenset({Exact.__module__, related_lookups.__name__})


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


def param_names(query: Any) -> frozenset[str]:
    """The names of the ``Param``s in the filters of ``query``. ``NotImplementedError`` for one that is not
    compared with a column (``Param.as_sql`` refuses those in other parts of the query)."""
    names = set()
    for where, index in _places(query.where):
        node = where.children[index]
        if _has_param(node):
            _check_lookup(node)
            names.add(node.rhs.name)
        elif any(isinstance(inner, Param) for inner in _flat(node)):
            raise NotImplementedError(f"a Param inside an expression is not supported: {node!r}")
    return frozenset(names)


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
    if lookup.lhs.conditional:
        raise NotImplementedError(
            f"{lookup.rhs!r} for the boolean {lookup.lhs.target.name!r}: its SQL depends on the value;"
            " declare a query for each"
        )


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
) -> tuple[tuple[Any, ...], tuple[Slot, ...] | None]:
    """The parameters as they are sent, and where the ``Param``s are in them: None when a filter did not
    compile to exactly one parameter, so that nothing can be reused."""
    places: list[list[int]] = [[] for _ in filled]
    sent = list(params)
    for position, param in enumerate(params):
        if isinstance(param, _Noted):
            places[param.slot].append(position)
            sent[position] = param.value
        elif isinstance(param, Param):  # a part of a value, which Django passed on as it is
            param.as_sql(None, None)
    slots = []
    for (name, lookup), positions in zip(filled, places, strict=True):
        del lookup.process_rhs  # a reference to the lookup itself
        sql, count = getattr(lookup, "noted", ("", 0))
        if count == 1:  # `positions` is empty when another filter emptied this part of the query
            slots.append(Slot(name, type(lookup), lookup.lhs, sql, tuple(positions)))
    return tuple(sent), tuple(slots) if len(slots) == len(filled) else None


def note_compiled(compiler: Any) -> list[Any]:
    """The list of what ``compiler`` compiles until :func:`compiled` that another evaluation may compile to
    other SQL."""
    found: list[Any] = []
    compile_ = compiler.compile

    def compile_and_note(node: Any) -> Any:
        found.extend(expression for expression in _flat(node) if _may_change(expression))
        return compile_(node)

    compiler.compile = compile_and_note
    return found


def compiled(compiler: Any, found: list[Any]) -> bool:
    """The end of :func:`note_compiled`: whether every evaluation compiles the same SQL. A filter on a window
    function (``qualify``) and a union have inner queries with compilers of their own, whose expressions
    were not noted."""
    del compiler.compile  # a reference to the compiler itself
    return not found and compiler.qualify is None and not compiler.query.combinator


def _flat(node: Any) -> Iterator[Any]:
    yield node
    sources = getattr(node, "get_source_expressions", None)
    for source in () if sources is None else sources():
        if source is not None:
            yield from _flat(source)


def _may_change(expression: Any) -> bool:
    """Whether ``expression`` is not Django's (its ``as_sql()`` may read anything), has a time zone (the
    active one), is a subquery, which has a compiler of its own, or a column whose field writes SQL itself."""
    if not type(expression).__module__.startswith("django."):
        return True
    if isinstance(expression, Col):
        select_format: Any = getattr(type(expression.output_field), "select_format", None)
        return not getattr(select_format, "__module__", "").startswith("django.")
    return isinstance(expression, (TimezoneMixin, Query))
