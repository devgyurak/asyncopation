"""The pure halves of Django's UPDATE path, split at its I/O (ADR-0013 Decision 8), and
``QuerySet.bulk_update`` up to its UPDATEs.

``QuerySet.update`` builds an ``UpdateQuery`` and runs ``execute_sql(ROW_COUNT)``;
``SQLUpdateCompiler.as_sql`` starts with ``pre_sql_setup``, which runs a ``SELECT`` of the pks
(``execute_sql(MULTI)``) when the update has related (MTI ancestor) updates or spans more than one
table on a backend without ``update_can_self_select`` (MySQL), and ``execute_sql`` then runs one
UPDATE per ancestor. The generator in ``engine/write.py`` yields those statements as requests;
this module holds everything around them: the query preparation, the decision whether the pk
``SELECT`` does I/O, and the UPDATE that is compiled after it (a copy on which ``pre_sql_setup``
returns early, so compiling it does no I/O). No request, no ``await``.
"""

# Ported from django/db/models/query.py::QuerySet.update, QuerySet.bulk_update @ 6.1.3
# Ported from django/db/models/sql/compiler.py::SQLUpdateCompiler.pre_sql_setup, SQLUpdateCompiler.execute_sql @ 6.1.3
# Ported from django/db/models/sql/subqueries.py::UpdateQuery.update_batch @ 6.1.3
# Changes: `QuerySet.update` stops before `mark_for_rollback_on_error` / `execute_sql` (the core
# yields them; the caller resolves the alias, `self.db`, with `update_alias`, which runs the same
# checks first and asks the router through a clone, before `add_update_values`' field checks, so an
# update Django refuses for an unknown field still makes one router call); `pre_sql_setup` runs on a
# probe clone up to the point where it would execute the pk SELECT, which the core yields as
# `Compile` + `Execute` (its rows are one chunk), and returns before building the pk query on the
# subquery path (no related updates and `update_can_self_select`: Django's own pre_sql_setup runs it
# at compile time); the rest is applied to a copy of the query that is compiled for the UPDATE, with
# the related updates taken out and only the base alias referenced, so that Django's own
# `pre_sql_setup` returns early at compile time; `execute_sql`'s related-update loop and count rule
# live in the core; `update_batch`'s chunk loop lives in the core; `bulk_update` is cut at the read of
# the features (inside `compile_scope`) and before its transaction, and a deferred field is loaded by the
# caller before the statements are built.

from __future__ import annotations

import collections
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from django.core import exceptions
from django.db.models import Case, Value, When
from django.db.models.functions import Cast
from django.db.models.sql.compiler import SQLUpdateCompiler
from django.db.models.sql.query import Query
from django.db.models.sql.subqueries import UpdateQuery

from asyncopation._django.query import drop_extra
from asyncopation._django.save import deferred_among

__all__ = [
    "BulkUpdate",
    "PreSelect",
    "batch_query",
    "bulk_deferred_attname",
    "bulk_update_limits",
    "bulk_updates",
    "clear_result_cache",
    "filter_chunk",
    "pre_select",
    "prepare_bulk_update",
    "prepared_update",
    "update_alias",
    "update_query",
]


def update_alias(queryset: Any) -> str:
    """The alias ``queryset.update()`` writes to, for the caller of ``update_queryset_core`` (read
    outside ``compile_scope``: routers are user code). Django runs its refusal checks, sets
    ``_for_write = True`` and then reads ``self.db``, so the write router answers; here the checks
    run first too and the router is asked through a clone, so ``queryset`` is not touched (the core
    sets ``_for_write`` on it after the same checks, as Django does)."""
    _refuse_update(queryset)
    clone = queryset._clone()
    clone._for_write = True
    return clone.db


def _refuse_update(queryset: Any) -> None:
    """The checks ``QuerySet.update`` runs before anything else."""
    self = queryset
    self._not_support_combined_queries("update")
    if self.query.is_sliced:
        raise TypeError("Cannot update a query once a slice has been taken.")
    if self.query.distinct_fields:
        raise TypeError("Cannot call update() after .distinct(*fields).")


def update_query(queryset: Any, values: dict[str, Any]) -> Any:
    """The ``UpdateQuery`` that ``queryset.update(**values)`` executes, built as Django builds it
    (the combined / slice / ``distinct(*fields)`` checks first, then ``_for_write``)."""
    self = queryset
    kwargs = values
    _refuse_update(self)
    self._for_write = True
    query = self.query.chain(UpdateQuery)
    query.add_update_values(kwargs)

    # Inline annotations in order_by(), if possible.
    new_order_by = []
    for col in query.order_by:
        alias = col
        descending = False
        if isinstance(alias, str) and alias.startswith("-"):
            alias = alias.removeprefix("-")
            descending = True
        if annotation := query.annotations.get(alias):
            if getattr(annotation, "contains_aggregate", False):
                raise exceptions.FieldError(
                    f"Cannot update when ordering by an aggregate: {annotation}"
                )
            if descending:
                annotation = annotation.desc()
            new_order_by.append(annotation)
        else:
            new_order_by.append(col)
    query.order_by = tuple(new_order_by)

    # Clear SELECT clause as all annotation references were inlined by
    # add_update_values() already.
    query.clear_select_clause()
    return query


def clear_result_cache(queryset: Any) -> None:
    """``self._result_cache = None`` at the end of ``QuerySet.update`` / ``delete``."""
    queryset._result_cache = None


@dataclass(frozen=True, slots=True)
class PreSelect:
    """The pk ``SELECT`` of ``SQLUpdateCompiler.pre_sql_setup`` that does I/O, with what applying
    its rows needs."""

    query: Any
    """A plain ``Query`` selecting the pk (and the ancestor pks off the pk chain)."""
    related_ids_index: tuple[tuple[Any, int], ...]
    is_composite_pk: bool


def pre_select(
    query: Any, using: str, check_connection: Callable[[Any], None]
) -> tuple[Any, PreSelect | None]:
    """A clone of ``query`` and the pk ``SELECT`` that ``pre_sql_setup`` of its compiler would
    execute, or ``None`` when it executes none (no related updates and one table, or the
    subquery path; the clone is then the UPDATE to compile: only its base alias was referenced
    once more, which Django's own ``pre_sql_setup`` does again at compile time); ``query`` is
    not touched. Runs inside ``compile_scope`` of ``using``: ``check_connection`` is given the
    compiler's ``connection`` before anything reads it and must raise unless it is that scope's
    compile-only wrapper, whose features carry the server's (``update_can_self_select``)."""
    self = query.clone().get_compiler(using)
    check_connection(self.connection)
    self.query.get_initial_alias()
    count = self.query.count_active_tables()
    if not self.query.related_updates and count == 1:
        return self.query, None
    if not self.query.related_updates and self.connection.features.update_can_self_select:
        # The fast path (filters and updates in one query, a subquery): Django's own
        # pre_sql_setup does it at compile time, without I/O (must_pre_select is False).
        return self.query, None
    query = self.query.chain(klass=Query)
    query.select_related = False
    query.clear_ordering(force=True)
    drop_extra(query)
    query.select = []
    meta = query.get_meta()
    fields = [meta.pk.name]
    related_ids_index = []
    for related in self.query.related_updates:
        if all(path.join_field.primary_key for path in meta.get_path_to_parent(related)):
            # If a primary key chain exists to the targeted related update,
            # then the meta.pk value can be used for it.
            related_ids_index.append((related, 0))
        else:
            # This branch will only be reached when updating a field of an
            # ancestor that is not part of the primary key chain of a MTI
            # tree.
            related_ids_index.append((related, len(fields)))
            fields.append(related._meta.pk.name)
    query.add_fields(fields)
    super(SQLUpdateCompiler, self).pre_sql_setup()

    is_composite_pk = meta.is_composite_pk
    must_pre_select = count > 1 and not self.connection.features.update_can_self_select
    # Either we're using the idents in multiple update queries (so don't want them to change), or
    # the db backend doesn't support selecting from the updating table (e.g. MySQL): the subquery
    # path returned above, so `related_updates or must_pre_select` holds here.
    assert self.query.related_updates or must_pre_select
    return self.query, PreSelect(query, tuple(related_ids_index), is_composite_pk)


def prepared_update(query: Any, pre: PreSelect, rows: Sequence[Any]) -> tuple[Any, list[Any]]:
    """``pre_sql_setup`` after its pk ``SELECT`` returned ``rows``, applied to a copy of ``query``:
    the UPDATE to compile (``pk__in`` the selected pks, no related updates, only the base alias
    referenced, so Django's ``pre_sql_setup`` returns early when it is compiled) and the ancestor
    updates (``get_related_updates()``, filtered by the selected ``related_ids``)."""
    work = query.clone()
    refcounts_before = work.alias_refcount.copy()
    # Ensure base table is in the query
    work.get_initial_alias()
    # Now we adjust the current query: reset the where clause and get rid
    # of all the tables we don't need (since they're in the sub-select).
    work.clear_where()
    idents = []
    related_ids = collections.defaultdict(list)
    pks = [row if pre.is_composite_pk else row[0] for row in rows]
    idents.extend(pks)
    for parent, index in pre.related_ids_index:
        related_ids[parent].extend(r[index] for r in rows)
    work.add_filter("pk__in", idents)
    work.related_ids = related_ids
    work.reset_refcounts(refcounts_before)
    related = work.get_related_updates()
    update = work.clone()
    update.related_updates = {}
    base = update.base_table
    update.alias_refcount = {
        alias: refcount if alias == base else 0 for alias, refcount in update.alias_refcount.items()
    }
    return update, related


def batch_query(model: Any, values: dict[str, Any]) -> Any:
    """``UpdateQuery(model)`` with ``add_update_values(values)``, as ``update_batch`` starts."""
    query = UpdateQuery(model)
    query.add_update_values(values)
    return query


def filter_chunk(query: Any, chunk: Sequence[Any]) -> None:
    """One chunk of ``update_batch``: ``clear_where()`` and ``add_filter("pk__in", chunk)``."""
    query.clear_where()
    query.add_filter("pk__in", chunk)


# -- QuerySet.bulk_update ---------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class BulkUpdate:
    """One ``bulk_update`` call that has objects."""

    queryset: Any  # on the write alias
    using: str
    objs: tuple[Any, ...]
    fields: list[Any]
    batch_size: int | None


def prepare_bulk_update(
    queryset: Any, objs: Any, fields: Any, batch_size: int | None
) -> BulkUpdate | None:
    """The checks of ``bulk_update`` and its write alias (it asks the router: outside any scope); None
    when there is no object."""
    if batch_size is not None and batch_size <= 0:
        raise ValueError("Batch size must be a positive integer.")
    if not fields:
        raise ValueError("Field names must be given to bulk_update().")
    objs = tuple(objs)
    if not all(obj._is_pk_set() for obj in objs):
        raise ValueError("All bulk_update() objects must have a primary key set.")
    opts = queryset.model._meta
    fields = [opts.get_field(name) for name in fields]
    if any(not f.concrete for f in fields):
        raise ValueError("bulk_update() can only be used with concrete fields.")
    all_pk_fields = set(opts.pk_fields)
    for parent in opts.all_parents:
        all_pk_fields.update(parent._meta.pk_fields)
    if any(f in all_pk_fields for f in fields):
        raise ValueError("bulk_update() cannot be used with primary key fields.")
    if not objs:
        return None
    for obj in objs:
        obj._prepare_related_fields_for_save(operation_name="bulk_update", fields=fields)
    queryset._for_write = True
    using = queryset.db
    return BulkUpdate(queryset.using(using), using, objs, fields, batch_size)


def bulk_deferred_attname(bulk: BulkUpdate, obj: Any) -> str | None:
    """The first attname ``bulk_updates`` reads on ``obj`` that is deferred."""
    return next(iter(deferred_among(obj, [f.attname for f in bulk.fields])), None)


def bulk_update_limits(bulk: BulkUpdate, connection: Any) -> tuple[int, bool]:
    """The batch size, and whether a ``CASE`` needs a cast. ``connection`` is the compile-only wrapper of
    the alias."""
    # PK is used twice in the resulting update query, once in the filter and once in the WHEN. Each field
    # will also have one CAST.
    pk = bulk.queryset.model._meta.pk
    max_batch_size = connection.ops.bulk_batch_size([pk, pk, *bulk.fields], bulk.objs)
    batch_size = min(bulk.batch_size, max_batch_size) if bulk.batch_size else max_batch_size
    return batch_size, connection.features.requires_casted_case_in_updates


def bulk_updates(
    bulk: BulkUpdate, batch_size: int, *, requires_casting: bool
) -> list[tuple[list[Any], dict[str, Any]]]:
    """The pks and the ``update()`` arguments of each batch."""
    objs = bulk.objs
    updates = []
    for batch_objs in (objs[i : i + batch_size] for i in range(0, len(objs), batch_size)):
        update_kwargs = {}
        for field in bulk.fields:
            when_statements = []
            for obj in batch_objs:
                attr = getattr(obj, field.attname)
                if not hasattr(attr, "resolve_expression"):
                    attr = Value(attr, output_field=field)
                when_statements.append(When(pk=obj.pk, then=attr))
            case_statement: Any = Case(*when_statements, output_field=field)
            if requires_casting:
                case_statement = Cast(case_statement, output_field=field)
            update_kwargs[field.attname] = case_statement
        updates.append(([obj.pk for obj in batch_objs], update_kwargs))
    return updates
