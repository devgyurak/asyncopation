"""The update cores beside Django's own UPDATE path on the same compile-only wrapper (review m7 of
#22): Django's `QuerySet.update` / `SQLUpdateCompiler.execute_sql` runs with a recording cursor
(no database), the core with the same answers; statements (SQL and params, in order), results and
the QuerySet's write flag must agree. The cases pin what `pre_sql_setup`'s pk SELECT drops (the
ordering, the `extra` select) and what `QuerySet.update` clears (the annotations), on the MySQL
wrapper (`update_can_self_select` is False: the pk SELECT runs) and the PostgreSQL one."""

import pytest

from tests.support.engine.update_oracle import UPDATES, compare_compiler, compare_update

NAMES = sorted(UPDATES)
BACKENDS = ["postgresql", "mysql"]


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("name", NAMES)
def test_update_queryset_core_executes_the_statements_of_django_s_update(alias, name, backend):
    # when
    compared = compare_update(name, alias, backend, {"pages": 5})
    # then
    assert compared.ours == compared.django


@pytest.mark.parametrize("backend", BACKENDS)
def test_update_queryset_core_marks_the_queryset_for_write_like_django_s_update(alias, backend):
    # when
    compared = compare_update("ordered-through-a-join", alias, backend, {"pages": 5})
    # then: Django sets `_for_write` on the QuerySet it updates
    assert compared.for_write == (True, True)


def test_the_pk_select_of_an_ordered_update_through_a_join_on_mysql_is_not_ordered(alias):
    # when
    compared = compare_update("ordered-through-a-join", alias, "mysql", {"pages": 5})
    # then: the pk SELECT drops the ordering (`clear_ordering(force=True)`); the UPDATE keeps it
    select, update = compared.ours.executed
    assert select[0].startswith("SELECT ")
    assert "ORDER BY" not in select[0]
    assert update[0].endswith("ORDER BY `catalog_book`.`title` ASC")


def test_an_annotated_update_through_a_join_on_mysql_selects_and_sets_no_annotation(alias):
    # when
    compared = compare_update("annotated-through-a-join", alias, "mysql", {"pages": 5})
    # then: `QuerySet.update` cleared the SELECT clause (`clear_select_clause()`)
    select, update = compared.ours.executed
    assert "UPPER" not in select[0]
    assert "UPPER" not in update[0]


@pytest.mark.parametrize("backend", BACKENDS)
def test_update_core_of_a_query_keeping_an_extra_select_executes_django_s_statements(
    alias, backend
):
    # given: `QuerySet._update`'s query keeps the QuerySet's `extra(select=...)` unmasked
    # when
    compared = compare_compiler(alias, backend)
    # then
    assert compared.ours == compared.django


def test_the_pk_select_of_a_query_keeping_an_extra_select_on_mysql_selects_only_the_pk(alias):
    # when
    compared = compare_compiler(alias, "mysql")
    # then: `pre_sql_setup` empties `extra` on its pk query
    assert compared.ours.executed[0][0] == (
        "SELECT `catalog_book`.`id` FROM `catalog_book` INNER JOIN `catalog_author` "
        "ON (`catalog_book`.`author_id` = `catalog_author`.`id`) WHERE `catalog_author`.`name` = %s"
    )
