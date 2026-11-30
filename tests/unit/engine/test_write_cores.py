"""The write cores of `engine.write` (ADR-0013 Decision 8) driven without a runner: the requests they
yield, the SQL the compile stage makes of them on a compile-only wrapper (which refuses cursors, so
a compile that would run `pre_sql_setup`'s SELECT fails) and the count they return."""

import pytest
from django.db.models.sql import Query

from asyncopation.engine.compiled import ResultKind
from asyncopation.engine.write import (
    delete_batch_core,
    raw_delete_core,
    update_batch_core,
    update_core,
    update_queryset_core,
)
from harness.catalog.models import Book, Restaurant
from tests.support.engine.writes import (
    books_by_author_name,
    books_over,
    chunked_answers,
    core_update_trace,
    delete_counts,
    django_update_error,
    drive_scripted,
    editions_by_author_name,
    evaluated_books,
    leaf_categories,
    mariadb_wrapper,
    mysql_join_update_trace,
    mysql_wrapper,
    no_books,
    no_restaurants,
    ordered_by_annotation,
    pk_rows,
    pks,
    query_shape,
    related_update_answers,
    restaurants,
    routed_update_alias,
    update_alias_error_of_a_sliced_queryset,
    update_query,
)

SELF_REFERENCING_DELETE_MYSQL = (
    "DELETE FROM `catalog_category` WHERE `catalog_category`.`id` IN (SELECT * FROM ("
    "SELECT `catalog_category`.`id` FROM `catalog_category` WHERE `catalog_category`.`id` IN ("
    "SELECT `U0`.`id` FROM `catalog_category` `U0` LEFT OUTER JOIN `catalog_category` `U1` "
    "ON (`U0`.`id` = `U1`.`parent_id`) WHERE `U1`.`id` IS NULL) "
    "ORDER BY `catalog_category`.`id` ASC) subquery)"
)
SELF_REFERENCING_DELETE_MARIADB = (
    "DELETE FROM `catalog_category` WHERE `catalog_category`.`id` IN ("
    "SELECT `V0`.`id` FROM `catalog_category` `V0` WHERE `V0`.`id` IN ("
    "SELECT `U0`.`id` FROM `catalog_category` `U0` LEFT OUTER JOIN `catalog_category` `U1` "
    "ON (`U0`.`id` = `U1`.`parent_id`) WHERE `U1`.`id` IS NULL))"
)
SELF_REFERENCING_DELETE_POSTGRESQL = (
    'DELETE FROM "catalog_category" WHERE "catalog_category"."id" IN ('
    'SELECT "U0"."id" FROM "catalog_category" "U0" LEFT OUTER JOIN "catalog_category" "U1" '
    'ON ("U0"."id" = "U1"."parent_id") WHERE "U1"."id" IS NULL)'
)
COMPOSITE_UPDATE = (
    "UPDATE `catalog_bookedition` SET `released` = %s "
    "WHERE (`catalog_bookedition`.`book_id`, `catalog_bookedition`.`number`) IN ((%s, %s), (%s, %s))"
)


# --------------------------------------------------------------------------- raw_delete_core
def test_raw_delete_core_compiles_one_rowcount_delete_and_executes_it(alias):
    # when
    trace = drive_scripted(raw_delete_core(books_over(alias)), alias, [4])
    # then
    assert trace.request_names == ["Compile", "Execute"]
    assert trace.compile_kinds == [ResultKind.ROWCOUNT]


def test_raw_delete_core_deletes_from_the_queryset_s_table_with_its_filter(alias):
    # when
    trace = drive_scripted(raw_delete_core(books_over(alias)), alias, [4])
    # then
    assert trace.sqls == ['DELETE FROM "catalog_book" WHERE "catalog_book"."pages" > %s']


def test_raw_delete_core_returns_the_rowcount(alias):
    # when
    trace = drive_scripted(raw_delete_core(books_over(alias)), alias, [4])
    # then
    assert (trace.result, trace.error) == (4, None)


def test_raw_delete_core_of_an_empty_queryset_returns_none_without_a_statement(alias):
    # when
    trace = drive_scripted(raw_delete_core(no_books(alias)), alias)
    # then
    assert trace.result is None
    assert trace.compiled_kinds == [ResultKind.EMPTY]
    assert trace.statements == []


def test_raw_delete_core_leaves_the_queryset_s_query_untouched(alias):
    # given
    queryset = books_over(alias)
    before = str(queryset.query)
    # when
    drive_scripted(raw_delete_core(queryset), alias, [4])
    # then
    assert (type(queryset.query), str(queryset.query)) == (Query, before)


@pytest.mark.parametrize(
    ("wrapper", "expected"),
    [
        pytest.param(mysql_wrapper, SELF_REFERENCING_DELETE_MYSQL, id="mysql-derived-table"),
        pytest.param(mariadb_wrapper, SELF_REFERENCING_DELETE_MARIADB, id="mariadb-pk-subquery"),
    ],
)
def test_raw_delete_core_of_a_self_referencing_subquery_on_mysql_and_mariadb_wraps_it(
    alias, wrapper, expected
):
    # when: `delete_can_self_reference_subquery` is False on both; MySQL also cannot select from
    # the table it deletes from (`update_can_self_select`), so the pks are materialized
    trace = drive_scripted(
        raw_delete_core(leaf_categories(alias)), alias, [4], wrapper=wrapper(alias)
    )
    # then
    assert trace.sqls == [expected]


def test_raw_delete_core_of_a_self_referencing_subquery_on_postgresql_keeps_the_subquery(alias):
    # when
    trace = drive_scripted(raw_delete_core(leaf_categories(alias)), alias, [4])
    # then
    assert trace.sqls == [SELF_REFERENCING_DELETE_POSTGRESQL]


# --------------------------------------------------------------------------- delete_batch_core
@pytest.mark.parametrize(
    ("count", "statements"),
    [(1, 1), (100, 1), (101, 2), (250, 3)],
    ids=["one", "one-chunk", "one-over-a-chunk", "three-chunks"],
)
def test_delete_batch_core_runs_one_delete_per_hundred_pks(alias, count, statements):
    # when
    trace = drive_scripted(
        delete_batch_core(Book, pks(count)), alias, chunked_answers(count, delete_counts)
    )
    # then
    assert trace.compile_kinds == [ResultKind.ROWCOUNT] * statements
    assert len(trace.statements) == statements


def test_delete_batch_core_cuts_the_pks_in_chunks_of_a_hundred(alias):
    # when
    trace = drive_scripted(
        delete_batch_core(Book, pks(250)), alias, chunked_answers(250, delete_counts)
    )
    # then
    assert trace.param_counts == [100, 100, 50]


def test_delete_batch_core_sums_the_rowcounts_of_its_deletes(alias):
    # when
    trace = drive_scripted(delete_batch_core(Book, pks(250)), alias, [100, 98, 50])
    # then
    assert (trace.result, trace.error) == (248, None)


def test_delete_batch_core_filters_on_the_pk_attname(alias):
    # when: Restaurant's pk is the parent link `place_ptr` (column `place_ptr_id`)
    trace = drive_scripted(delete_batch_core(Restaurant, pks(2)), alias, [2])
    # then
    assert trace.sqls == [
        'DELETE FROM "catalog_restaurant" WHERE "catalog_restaurant"."place_ptr_id" IN (%s, %s)'
    ]


def test_delete_batch_core_of_no_pks_returns_zero_without_any_request(alias):
    # when
    trace = drive_scripted(delete_batch_core(Book, []), alias)
    # then
    assert (trace.result, trace.requests) == (0, [])


# --------------------------------------------------------------------------- update_core
def test_update_core_of_one_table_compiles_one_rowcount_update(alias):
    # given
    query = update_query(books_over(alias), {"pages": 5})
    # when
    trace = drive_scripted(update_core(query, alias), alias, [7])
    # then
    assert trace.request_names == ["Compile", "Execute"]
    assert trace.sqls == [
        'UPDATE "catalog_book" SET "pages" = %s WHERE "catalog_book"."pages" > %s'
    ]


def test_update_core_returns_the_rowcount_of_the_update(alias):
    # given
    query = update_query(books_over(alias), {"pages": 5})
    # when
    trace = drive_scripted(update_core(query, alias), alias, [7])
    # then
    assert (trace.result, trace.error) == (7, None)


def test_update_core_of_an_update_without_sql_returns_zero_not_none(alias):
    # given: no values, so the UPDATE compiles to nothing (ResultKind.EMPTY); Django's count rule: None -> 0
    query = update_query(books_over(alias), {})
    # when
    trace = drive_scripted(update_core(query, alias), alias)
    # then
    assert (trace.result, type(trace.result)) == (0, int)
    assert trace.statements == []


def test_update_core_of_a_join_on_postgresql_runs_no_pk_select(alias):
    # given: two tables, but PostgreSQL updates through a subquery (`update_can_self_select`)
    query = update_query(books_by_author_name(alias), {"pages": 5})
    # when
    trace = drive_scripted(update_core(query, alias), alias, [3])
    # then
    assert trace.compile_kinds == [ResultKind.ROWCOUNT]
    assert '"catalog_book"."id" IN (SELECT' in trace.sqls[0]


def test_update_core_of_a_join_on_mysql_selects_the_pks_first(alias):
    # given: MySQL cannot select from the table it updates (`must_pre_select`)
    query = update_query(books_by_author_name(alias), {"pages": 5})
    # when
    trace = drive_scripted(
        update_core(query, alias), alias, [pk_rows([10, 11]), 2], wrapper=mysql_wrapper(alias)
    )
    # then
    assert (trace.compile_kinds, trace.error) == ([ResultKind.MULTI, ResultKind.ROWCOUNT], None)
    assert trace.sqls[0].startswith("SELECT ")


def test_update_core_of_a_join_on_mysql_filters_the_update_by_the_selected_pks(alias):
    # when
    trace = mysql_join_update_trace(alias)
    # then
    assert (
        trace.sqls[1]
        == "UPDATE `catalog_book` SET `pages` = %s WHERE `catalog_book`.`id` IN (%s, %s)"
    )


def test_update_core_of_a_join_on_mysql_passes_the_selected_pks_as_params(alias):
    # when
    trace = mysql_join_update_trace(alias)
    # then
    assert trace.statements[1].params == (5, 10, 11)


def test_update_core_of_a_join_on_mysql_returns_the_update_count(alias):
    # when
    trace = mysql_join_update_trace(alias)
    # then
    assert trace.result == 2


def test_update_core_of_a_join_on_mariadb_runs_no_pk_select(alias):
    # given: MariaDB can select from the table it updates
    query = update_query(books_by_author_name(alias), {"pages": 5})
    # when
    trace = drive_scripted(update_core(query, alias), alias, [3], wrapper=mariadb_wrapper(alias))
    # then
    assert (trace.compile_kinds, trace.result) == ([ResultKind.ROWCOUNT], 3)


def test_update_core_of_one_table_on_mysql_runs_no_pk_select(alias):
    # given
    query = update_query(books_over(alias), {"pages": 5})
    # when
    trace = drive_scripted(update_core(query, alias), alias, [7], wrapper=mysql_wrapper(alias))
    # then
    assert (trace.compile_kinds, trace.result) == ([ResultKind.ROWCOUNT], 7)


def test_update_core_of_an_mti_related_update_compiles_without_io(alias):
    # given: `name` is a field of the parent Place, so the update has a related (ancestor) update
    query = update_query(restaurants(alias), {"name": "renamed"})
    # when
    trace = drive_scripted(update_core(query, alias), alias, [pk_rows([1, 3]), 2])
    # then: the compile-only wrapper refuses cursors, so `pre_sql_setup`'s SELECT was split out
    assert trace.error is None


def test_update_core_of_an_mti_related_update_asks_for_the_pk_select_then_two_updates(alias):
    # given
    query = update_query(restaurants(alias), {"name": "renamed"})
    # when
    trace = drive_scripted(update_core(query, alias), alias, [pk_rows([1, 3]), 2])
    # then: the pk SELECT, the child's own UPDATE, the ancestor's
    assert trace.compile_kinds == [ResultKind.MULTI, ResultKind.ROWCOUNT, ResultKind.ROWCOUNT]


def test_update_core_of_an_mti_update_of_a_parent_field_compiles_an_empty_child_update(alias):
    # given
    query = update_query(restaurants(alias), {"name": "renamed"})
    # when
    trace = drive_scripted(update_core(query, alias), alias, [pk_rows([1, 3]), 2])
    # then: the child has no values of its own
    assert trace.compiled_kinds == [ResultKind.MULTI, ResultKind.EMPTY, ResultKind.ROWCOUNT]


def test_update_core_executes_every_statement_it_compiled_even_an_empty_one(alias):
    # given
    query = update_query(restaurants(alias), {"name": "renamed"})
    # when
    trace = drive_scripted(update_core(query, alias), alias, [pk_rows([1, 3]), 2])
    # then: the runner answers the EMPTY one without a statement
    assert trace.request_names == ["Compile", "Execute", "Compile", "Execute", "Compile", "Execute"]


def test_update_core_of_an_mti_queryset_matching_nothing_returns_zero_without_statements(alias):
    # given: `pk__in=[]`: the pk SELECT is EMPTY (answered `[]`), so are both UPDATEs
    query = update_query(no_restaurants(alias), {"name": "renamed"})
    # when
    trace = drive_scripted(update_core(query, alias), alias)
    # then
    assert (trace.result, trace.error, trace.statements) == (0, None, [])
    assert trace.compiled_kinds == [ResultKind.EMPTY, ResultKind.EMPTY, ResultKind.EMPTY]


def test_update_core_of_a_composite_pk_join_on_mysql_selects_the_pk_tuples(alias):
    # given: BookEdition's pk is `(book, number)`
    query = update_query(editions_by_author_name(alias), {"released": None})
    # when
    trace = drive_scripted(
        update_core(query, alias), alias, [[(10, 1), (10, 2)], 2], wrapper=mysql_wrapper(alias)
    )
    # then
    assert trace.compile_kinds == [ResultKind.MULTI, ResultKind.ROWCOUNT]
    assert trace.result == 2


def test_update_core_of_a_composite_pk_join_on_mysql_filters_by_the_pk_tuples(alias):
    # given
    query = update_query(editions_by_author_name(alias), {"released": None})
    # when
    trace = drive_scripted(
        update_core(query, alias), alias, [[(10, 1), (10, 2)], 2], wrapper=mysql_wrapper(alias)
    )
    # then
    assert trace.sqls[1] == COMPOSITE_UPDATE
    assert trace.statements[1].params == (None, 10, 1, 10, 2)


def test_update_core_updates_the_ancestor_rows_the_pk_select_returned(alias):
    # given
    query = update_query(restaurants(alias), {"name": "renamed"})
    # when
    trace = drive_scripted(update_core(query, alias), alias, [pk_rows([1, 3]), 2])
    # then: `related_ids` come from the SELECT's rows
    ancestor = trace.statements_on('UPDATE "catalog_place"')
    assert len(ancestor) == 1
    assert ancestor[0].sql == (
        'UPDATE "catalog_place" SET "name" = %s WHERE "catalog_place"."id" IN (%s, %s)'
    )
    assert ancestor[0].params == ("renamed", 1, 3)


def test_update_core_of_an_mti_update_of_both_tables_updates_the_child_by_the_selected_pks(alias):
    # given
    query = update_query(restaurants(alias), {"name": "renamed", "seats": 9})
    # when
    trace = drive_scripted(update_core(query, alias), alias, [pk_rows([1, 3]), 2, 2])
    # then
    assert trace.sqls[1] == (
        'UPDATE "catalog_restaurant" SET "seats" = %s '
        'WHERE "catalog_restaurant"."place_ptr_id" IN (%s, %s)'
    )
    assert trace.statements[1].params == (9, 1, 3)
    assert trace.sqls[2].startswith('UPDATE "catalog_place" SET "name" = %s')


@pytest.mark.parametrize(
    ("values", "answers", "expected"),
    [
        ({"name": "n", "seats": 9}, [pk_rows([1, 3]), 2, 5], 2),
        ({"name": "n", "seats": 9}, [pk_rows([1, 3]), 0, 5], 0),
        ({"name": "n"}, [pk_rows([1, 3]), 5], 5),
        ({"name": "n"}, [pk_rows([1, 3]), 0], 0),
    ],
    ids=[
        "the-main-count-wins",
        "a-zero-main-count-is-kept",
        "an-empty-main-update-takes-the-ancestor-count",
        "an-empty-main-update-and-no-ancestor-row-is-zero",
    ],
)
def test_update_core_counts_like_django_s_update_compiler(alias, values, answers, expected):
    # given
    query = update_query(restaurants(alias), values)
    # when
    trace = drive_scripted(update_core(query, alias), alias, answers)
    # then
    assert (trace.result, trace.error) == (expected, None)


@pytest.mark.parametrize(
    ("build", "values", "answers"),
    [
        pytest.param(books_over, {"pages": 5}, [7], id="one-table"),
        pytest.param(restaurants, {"name": "n"}, [pk_rows([1, 3]), 2], id="mti-related-update"),
    ],
)
def test_update_core_leaves_the_query_it_was_given_untouched(alias, build, values, answers):
    # given
    query = update_query(build(alias), values)
    before = query_shape(query)
    # when
    drive_scripted(update_core(query, alias), alias, answers)
    # then
    assert query_shape(query) == before


# --------------------------------------------------------------------------- update_batch_core
def test_update_batch_core_runs_one_update_per_hundred_pks(alias):
    # when
    trace = drive_scripted(update_batch_core(Book, pks(150), {"pages": 1}, alias), alias, [100, 50])
    # then
    assert trace.compile_kinds == [ResultKind.ROWCOUNT, ResultKind.ROWCOUNT]
    assert trace.param_counts == [101, 51]


def test_update_batch_core_returns_none(alias):
    # when
    trace = drive_scripted(update_batch_core(Book, pks(150), {"pages": 1}, alias), alias, [100, 50])
    # then
    assert (trace.result, trace.error) == (None, None)


def test_update_batch_core_keeps_the_related_updates_for_every_chunk(alias):
    # when
    trace = drive_scripted(
        update_batch_core(Restaurant, pks(150), {"name": "n"}, alias),
        alias,
        chunked_answers(150, related_update_answers),
    )
    # then: each chunk selects its pks and updates the ancestor
    assert trace.compile_kinds == [
        ResultKind.MULTI,
        ResultKind.ROWCOUNT,
        ResultKind.ROWCOUNT,
        ResultKind.MULTI,
        ResultKind.ROWCOUNT,
        ResultKind.ROWCOUNT,
    ]
    assert len(trace.statements_on('UPDATE "catalog_place"')) == 2


def test_update_batch_core_updates_each_chunk_s_ancestor_rows_by_that_chunk_s_pks(alias):
    # when: the SELECT of each chunk answers that chunk's pks
    trace = drive_scripted(
        update_batch_core(Restaurant, pks(150), {"name": "n"}, alias),
        alias,
        chunked_answers(150, related_update_answers),
    )
    # then
    ancestor = trace.statements_on('UPDATE "catalog_place"')
    assert ancestor[0].params == ("n", *pks(100))
    assert ancestor[1].params == ("n", *pks(50, start=101))


def test_update_batch_core_of_no_pks_makes_no_request(alias):
    # when
    trace = drive_scripted(update_batch_core(Book, [], {"pages": 1}, alias), alias)
    # then
    assert (trace.result, trace.requests) == (None, [])


# --------------------------------------------------------------------------- update_queryset_core
def test_update_queryset_core_runs_the_update_inside_mark_for_rollback_on_error(alias):
    # when
    trace = drive_scripted(update_queryset_core(books_over(alias), {"pages": 5}, alias), alias, [7])
    # then
    assert trace.request_names == ["MarkForRollbackOnError", "Compile", "Execute"]
    assert trace.sqls == [
        'UPDATE "catalog_book" SET "pages" = %s WHERE "catalog_book"."pages" > %s'
    ]


def test_update_queryset_core_returns_the_rowcount(alias):
    # when
    trace = drive_scripted(update_queryset_core(books_over(alias), {"pages": 5}, alias), alias, [7])
    # then
    assert (trace.result, trace.error) == (7, None)


def test_update_queryset_core_resets_the_result_cache(alias):
    # given
    queryset = evaluated_books(alias)
    # when
    drive_scripted(update_queryset_core(queryset, {"pages": 5}, alias), alias, [7])
    # then
    assert queryset._result_cache is None


def test_update_queryset_core_leaves_the_queryset_s_query_untouched(alias):
    # given
    queryset = books_by_author_name(alias)
    before = str(queryset.query)
    # when
    drive_scripted(update_queryset_core(queryset, {"pages": 5}, alias), alias, [3])
    # then
    assert str(queryset.query) == before


async def test_update_core_given_another_alias_than_its_run_raises_before_any_request(alias):
    # given: driven on `alias`, told to update on `default`, inside an event loop (outside one,
    # Django's own connection is what a synchronous runner uses)
    query = update_query(books_over(alias), {"pages": 5})
    # when
    trace = drive_scripted(update_core(query, "default"), alias)
    # then
    assert type(trace.error) is RuntimeError
    assert "using='default'" in str(trace.error)
    assert trace.requests == []


def test_update_core_given_another_alias_outside_an_event_loop_runs_on_it(alias):
    # given: no running loop, as in the sync runner on Django's own connection (ADR-0007
    # Decision 7): Django's wrapper of `default` is what Django itself would use
    query = update_query(books_over(alias), {"pages": 5})
    # when
    trace = drive_scripted(update_core(query, "default"), alias, [3])
    # then
    assert (trace.error, trace.request_names, trace.result) == (None, ["Compile", "Execute"], 3)


async def test_update_queryset_core_given_another_alias_than_its_run_compiles_nothing(alias):
    # when
    trace = drive_scripted(update_queryset_core(books_over(alias), {"pages": 5}, "default"), alias)
    # then
    assert type(trace.error) is RuntimeError
    assert trace.request_names == ["MarkForRollbackOnError"]


def test_update_alias_is_the_write_router_s_alias():
    # when: the router reads from `replica` and writes to `primary`
    routed = routed_update_alias()
    # then
    assert (routed.read_alias, routed.alias) == ("replica", "primary")


def test_update_alias_leaves_the_queryset_untouched():
    # when: Django sets `_for_write` only once its refusal checks passed, inside the update
    routed = routed_update_alias()
    # then
    assert routed.for_write is False


def test_update_alias_refuses_a_sliced_queryset_before_asking_the_router():
    # when
    error = update_alias_error_of_a_sliced_queryset()
    # then: Django's message, and the raising router was never asked
    assert (type(error), str(error)) == (
        TypeError,
        "Cannot update a query once a slice has been taken.",
    )


def test_update_queryset_core_inlines_an_ordering_annotation(alias):
    # given: MySQL keeps the ORDER BY of an UPDATE
    queryset = ordered_by_annotation(alias)
    # when
    trace = drive_scripted(
        update_queryset_core(queryset, {"pages": 5}, alias),
        alias,
        [100],
        wrapper=mysql_wrapper(alias),
    )
    # then
    assert trace.sqls == [
        "UPDATE `catalog_book` SET `pages` = %s ORDER BY `catalog_book`.`pages` DESC"
    ]


@pytest.mark.parametrize(
    "name", ["combined", "sliced", "distinct-fields", "ordered-by-an-aggregate"]
)
def test_update_queryset_core_refuses_what_django_s_update_refuses_with_its_error(alias, name):
    # given
    expected = django_update_error(name, alias, {"pages": 5})
    # when
    trace = core_update_trace(name, alias, {"pages": 5})
    # then
    assert trace.error_shape == expected
    assert expected is not None


@pytest.mark.parametrize(
    "name", ["combined", "sliced", "distinct-fields", "ordered-by-an-aggregate"]
)
def test_update_queryset_core_refuses_before_any_request(alias, name):
    # when
    trace = core_update_trace(name, alias, {"pages": 5})
    # then
    assert trace.requests == []
