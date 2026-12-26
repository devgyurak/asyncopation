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
from django.db.models import ForeignKey, OneToOneField, Q, Transform, Value, lookups
from django.db.models.expressions import BaseExpression, Col, OrderBy
from django.db.models.fields import related_lookups
from django.db.models.fields.reverse_related import ForeignObjectRel
from django.db.models.functions.datetime import TimezoneMixin
from django.db.models.sql.datastructures import Join
from django.db.models.sql.query import Query

from asyncopation._django import query as dq

__all__ = [
    "Notes",
    "Param",
    "Slot",
    "bind",
    "check_joins",
    "check_value",
    "end_fill",
    "fill",
    "may_change",
    "param_names",
    "slots_of",
]

_LOOKUPS = frozenset({"exact", "gt", "gte", "lt", "lte"})
# The modules whose comparisons were read: outside `process_rhs`, their SQL reads the value only for a
# boolean column.
_MODULES = frozenset({lookups.Exact.__module__, related_lookups.__name__})


# The lookups whose conditions are false for a row that is missing. Not the ones that compare a whole number by size:
# for a number the column cannot hold they are always true, without SQL.
_PLAIN = frozenset(
    {
        lookups.Exact,
        lookups.IntegerFieldExact,  # ty: ignore[missing-attribute]
        lookups.IExact,
        lookups.GreaterThan,
        lookups.GreaterThanOrEqual,
        lookups.LessThan,
        lookups.LessThanOrEqual,
        lookups.In,
        lookups.Contains,
        lookups.IContains,
        lookups.StartsWith,
        lookups.IStartsWith,
        lookups.EndsWith,
        lookups.IEndsWith,
        lookups.IsNull,
        lookups.Range,
        lookups.Regex,
        lookups.IRegex,
        related_lookups.RelatedExact,
        related_lookups.RelatedIn,
        related_lookups.RelatedIsNull,
    }
)


class Param(BaseExpression):
    """The value of a filter that is given at each evaluation of a declared query::

    by_author = declare(Book.objects.filter(author=Param("author"), pages__gt=Param("pages")))
    books = await by_author.alist(author=1, pages=100)
    """

    beside_columns_only = False  # also for one that an earlier version pickled

    def __init__(self, name: str) -> None:
        if not isinstance(name, str) or not name.isidentifier():
            raise ValueError(f"Param() takes a name to use as a keyword argument, not {name!r}")
        super().__init__(output_field=None)
        self.name = name

    def resolve_expression(self, query: Any = None, *args: Any, **kwargs: Any) -> Any:
        """``filter()`` calls this before it builds the comparison, with the query it is called on. Whether that one had
        names that are no columns is noted here, because ``qs1 & qs2`` keeps the filters of ``qs2`` without them."""
        resolved = super().resolve_expression(query, *args, **kwargs)
        resolved.beside_columns_only = not (query.annotations or query._filtered_relations)
        return resolved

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
        if _is_null(compiler.query, lookup, values[slot.name]) is not None:
            return None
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


def _is_null(query: Any, lookup: Any, value: Any) -> Any:
    """The ``IS NULL`` Django makes of the comparison ``lookup`` with ``value``, or None: on Oracle an empty string
    is NULL. ``Query.build_lookup()`` asks the features of the ``default`` alias, whatever the query runs on."""
    if lookup.lookup_name != "exact" or lookup.rhs != "":
        return None
    made = query.build_lookup([lookup.lookup_name], lookup.lhs, value)
    return None if made.lookup_name == lookup.lookup_name else made


def _follow_is_null(
    query: Any, where: Any, index: int, param: Param
) -> tuple[Any, list[str], bool]:
    """What ``filter()`` builds otherwise around the ``IS NULL`` at ``index`` of ``where`` than around a comparison,
    which is what the query was built for: the condition of ``where`` that has to go, or None, the joins that may have
    to be outer ones, and whether a relation on the way may be missing.

    - In a negated filter Django adds ``IS NOT NULL`` to a comparison, right after it.
    - A comparison finds no row through a relation that may be missing, so Django joins it with an inner join, and
      ``IS NULL`` needs an outer one. The relation whose key the column is counts too: its join is not in the filter,
      but another part of the query (``select_related()``, the ordering) takes it as the filter left it. The outer
      join may stay where another condition makes Django choose an inner one: that condition is false for a missing row.

    That holds for the queries that were read for it, and :func:`_obstacle` names what is in no such query. Everything
    else is refused: a wrong guess would be a wrong row, without an error.
    """
    column = where.children[index].lhs
    joins = [*_joins_to(query, column.alias), *_joins_over(query, column.alias, column.target)]
    missing = {alias for alias in joins if query.alias_map[alias].nullable}
    negated = _is_negated(query.where, where)
    if not negated and not missing:
        return None, [], False
    obstacle = _obstacle(query, param, column, missing, negated)
    if obstacle is not None:
        raise _cannot_follow(param.name, obstacle)
    if not negated:
        return None, joins, True
    added = where.children[index + 1] if query.is_nullable(column.target) else None
    return added, [], bool(missing)


def check_joins(query: Any, name: str | None) -> None:
    """Refuse the compiled ``query`` when it follows ``name`` for a relation that may be missing (:func:`fill`) and has a
    relation whose key may refer to no row: whether such a row is found depends on the kind of the joins. After the
    compilation, because ``select_related()`` and the ordering join theirs in it."""
    if name is not None and not all(map(_refers_to_a_row, query.alias_map.values())):
        raise _cannot_follow(
            name,
            "a relation that is not a foreign key with a constraint in the database, where one may be missing",
        )


def _cannot_follow(name: str, obstacle: str) -> ValueError:
    return ValueError(
        f"{name} is an empty string, which is NULL on Oracle. A declared query cannot follow that with {obstacle}:"
        " use filter() for this value"
    )


def _obstacle(
    query: Any, param: Param, column: Any, missing: set[str], negated: bool
) -> str | None:
    """What keeps ``query`` from being one of the queries :func:`_follow_is_null` was read for, or None. ``missing``
    are the joins on the way to ``column`` that may find no row."""
    if query.annotations or query._filtered_relations or not param.beside_columns_only:
        # A filter on an alias of a column looks like one on the column, but Django adds nothing to it. A condition
        # in an annotation is built by the kind that the joins have at that moment.
        return "annotate(), alias() or an aggregate"
    if not missing:
        return None
    if query.select_for_update:
        return "select_for_update() and a relation that may be missing"
    if negated and not query.is_nullable(column.target):
        return (
            "a negated condition on a column that is never NULL, of a relation that may be missing"
        )
    if not _are_plain(query, query.where, missing):
        return (
            "a relation that may be missing beside an XOR, an expression, or a condition on that relation that depends on"
            " the kind of its join (such as a whole number compared by size, or a negated column that is never NULL)"
        )
    return None


def _refers_to_a_row(join: Any) -> bool:
    """Whether a key of the relation of ``join`` that is not NULL surely has its row."""
    if join.parent_alias is None:
        return True
    field = join.join_field
    if isinstance(field, ForeignObjectRel):
        field = field.field
    return type(field) in (ForeignKey, OneToOneField) and field.db_constraint


def _are_plain(query: Any, node: Any, missing: set[str], negated: bool = False) -> bool:
    """Whether Django builds every condition of the where tree ``node`` in the same way whatever kind the joins
    ``missing`` have, and those on them are false for a missing row, or not NULL when they are negated."""
    if node.connector == Q.XOR:  # ty: ignore[missing-attribute]
        return False  # its joins are chosen by the number of conditions, and Django 6.1 loses rows
    negated = negated != node.negated
    return all(
        _are_plain(query, child, missing, negated)
        if hasattr(child, "children")
        else _is_plain(query, child, missing, negated)
        for child in node.children
    )


def _is_plain(query: Any, lookup: Any, missing: set[str], negated: bool) -> bool:
    if not isinstance(lookup, lookups.Lookup) or _has_more_than_values(lookup):
        return False
    parts = [part for part in _flat(lookup) if part is not lookup]
    if not all(isinstance(part, (Col, Transform, Param, Value)) for part in parts):
        return False
    if not any(isinstance(part, Col) and _is_of(query, part, missing) for part in parts):
        return True
    if type(lookup) not in _PLAIN:
        return False
    if not all(part is lookup.lhs or isinstance(part, Param) for part in parts):
        return False
    # Django adds `IS NOT NULL` to a negated comparison: for a column that is never NULL only if the join is an outer
    # one just then, which conditions around it change on the way.
    return (
        not negated
        or lookup.lookup_name == "isnull"
        or missing.isdisjoint(_joins_to(query, lookup.lhs.alias))
        or query.is_nullable(lookup.lhs.target)
    )


def _has_more_than_values(lookup: Any) -> bool:
    """Whether the list of ``lookup`` has an expression in it, which is no source expression of the lookup, or None,
    for which Django 6.2 adds ``IS NULL`` (and keeps only ``rhs_contains_none``)."""
    values = lookup.rhs
    return getattr(lookup, "rhs_contains_none", False) or (
        isinstance(values, (list, tuple, set, frozenset))
        and any(item is None or hasattr(item, "resolve_expression") for item in values)
    )


def _is_of(query: Any, column: Any, missing: set[str]) -> bool:
    """Whether ``column`` is behind one of the joins ``missing``, or the key of one."""
    joins = [*_joins_to(query, column.alias), *_joins_over(query, column.alias, column.target)]
    return not missing.isdisjoint(joins)


def _joins_to(query: Any, alias: str) -> Iterator[str]:
    """The joins that lead to ``alias``."""
    while query.alias_map[alias].parent_alias is not None:
        yield alias
        alias = query.alias_map[alias].parent_alias


def _joins_over(query: Any, alias: str, field: Any) -> Iterator[str]:
    """The joins from ``alias`` over its column ``field``, and those from there over the same key."""
    for join in query.alias_map.values():
        if join.parent_alias == alias:
            # A relation seen from its other side has no `related_fields`.
            for local, remote in getattr(join.join_field, "related_fields", ()):
                if local is field:
                    yield join.table_alias
                    yield from _joins_over(query, join.table_alias, remote)


def _is_negated(node: Any, wanted: Any, negated: bool = False) -> bool:
    """Whether the node ``wanted`` of the where tree ``node`` is negated, by itself and those above it."""
    negated = negated != node.negated
    if node is wanted:
        return negated
    return any(
        _is_negated(child, wanted, negated) for child in node.children if hasattr(child, "children")
    )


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
    inner: list[Any] = []
    for lookup in dq.prefetch_lookups(queryset):
        inner += getattr(lookup, "querysets", None) or [getattr(lookup, "queryset", None)]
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
    return isinstance(node, lookups.Lookup) and isinstance(node.rhs, Param)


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


def _is_built_by_hand(lookup: Any) -> bool:
    """Whether ``lookup`` was given to ``filter()`` as an expression, with a column of ``Field.get_col()``. Django does
    not make ``IS NULL`` of it, and adds nothing to it. Only an expression has what ``resolve_expression()`` leaves."""
    return "is_summary" in vars(lookup)


def fill(query: Any, values: Mapping[str, Any]) -> tuple[list[tuple[str, Any]], str | None]:
    """Put ``values`` in the place of the ``Param``s of ``query`` (a private copy): the lookup Django builds
    for each. The filled lookups mark their parameters, which :func:`slots_of` reads back. The name is one that is
    NULL for a relation that may be missing, for :func:`check_joins` after the compilation."""
    filled: list[tuple[str, Any]] = []
    extra: list[tuple[Any, Any]] = []
    outer: list[str] = []
    missing: str | None = None
    for where, index in list(_places(query.where)):
        lookup = where.children[index]
        if _has_param(lookup):
            name = lookup.rhs.name
            own = _lookup(type(lookup), lookup.lhs, name, values[name])
            filled.append((name, own))
            by_hand = _is_built_by_hand(lookup)
            is_null = None if by_hand else _is_null(query, own, values[name])
            if is_null is not None:  # `own` stays without a note, so that nothing is reused
                where.children[index] = is_null
                condition, joins, may_be_missing = _follow_is_null(query, where, index, lookup.rhs)
                extra.append((where, condition))
                outer += joins
                missing = name if may_be_missing else missing
                continue
            own.process_rhs = _noting(own.process_rhs, own, len(filled) - 1)
            where.children[index] = own
    # At the end: the places above are indexes, and the joins tell what Django added when they were built.
    for where, condition in extra:
        where.children[:] = [child for child in where.children if child is not condition]
    query.promote_joins(outer)
    return filled, missing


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
            self._found = self._found or any(map(may_change, _flat(node)))
            return compile_(node)

        compiler.compile = compile_and_note

    def end(self) -> None:
        if self._compiler is not None:
            del self._compiler.compile  # a reference to the compiler itself

    @property
    def always_the_same(self) -> bool:
        """Whether every evaluation compiles the same SQL. A filter on a window function (``qualify``, which is
        not set when the ordering alone empties the query) and a union have inner queries with compilers of their
        own, whose expressions were not noted. A query class of the project may bring a compiler that writes anything."""
        compiler = self._compiler
        return (
            not self._found
            and getattr(compiler, "qualify", None) is None
            and not compiler.query.combinator
            and _is_django_s(type(compiler.query))
        )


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


def may_change(expression: Any) -> bool:
    """Whether another evaluation may compile ``expression`` to something else: it has a time zone (the active
    one), is a subquery, which has a compiler of its own, or runs code that is not Django's: its own, or that of the
    field of a value, of a relation that is joined, or of the column a constant is compared with. Such code may read
    anything, so the class decides and not what it overrides. Only a column that is selected runs one known method
    of its field, an ordering has the type of what it orders by (which is seen itself) but runs nothing of it, and the
    column of a ``Param`` runs its field's code for every value anyway."""
    if not _is_django_s(type(expression)) or isinstance(expression, (TimezoneMixin, Query)):
        return True
    if isinstance(expression, Join):
        relation = expression.join_field
        return not all(
            _is_django_s(type(f)) for f in (relation, getattr(relation, "field", relation))
        )
    if isinstance(expression, OrderBy):
        return False
    if isinstance(expression, Col):
        select_format = getattr(type(expression.output_field), "select_format", BaseExpression)
        return not _is_django_s(select_format)
    if isinstance(expression, lookups.Lookup):
        # A filled lookup has its own `process_rhs`.
        return "process_rhs" not in vars(expression) and _runs_project_code(expression.lhs)
    return _runs_project_code(expression)


def _is_django_s(code: Any) -> bool:
    return getattr(code, "__module__", "").startswith("django.")


def _runs_project_code(expression: Any) -> bool:
    """Whether a field that prepares or writes the values of ``expression`` is not Django's."""
    try:
        field = getattr(expression, "_output_field_or_none", None)
    except FieldError:  # mixed types: Django has not asked for it either, or it would raise
        return False
    return any(not _is_django_s(type(f)) or _has_own_encoder(f) for f in _behind(field))


def _has_own_encoder(field: Any) -> bool:
    """Whether a ``JSONField`` writes its values with a class of the project."""
    encoder = getattr(field, "encoder", None)
    return encoder is not None and not _is_django_s(encoder)


def _behind(field: Any) -> Iterator[Any]:
    """``field`` and the fields it hands a value on to: a relation, from either side, to the key it is compared with,
    which may be a relation itself, an array to the field of its items. (The column of a generated field has the type of its expression already.)"""
    seen: list[Any] = []
    waiting = [field]
    while waiting:
        one = waiting.pop()
        if one is None or any(one is known for known in seen):
            continue
        seen.append(one)
        yield one
        waiting.append(getattr(one, "base_field", None))
        path = getattr(one, "path_infos", None)
        waiting += path[-1].target_fields if path else ()
