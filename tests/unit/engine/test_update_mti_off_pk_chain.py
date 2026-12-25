"""`update_core` of an MTI update whose ancestor is OFF the primary-key chain (review M6 of #22).

`Kid(Base, Extra)`: `Kid`'s pk is the parent link to `Base`, the parent link to `Extra` is a
plain column. `pre_sql_setup` then selects `Extra`'s pk beside `Kid`'s and filters the `Extra`
UPDATE by the ids of that column (`related_ids_index` points past column 0), while the `Base`
UPDATE uses `Kid`'s pk (column 0). On the PostgreSQL and MySQL compile-only wrappers."""

import pytest

from asyncopation.engine.compiled import ResultKind
from tests.support.engine.mti_models import table
from tests.support.engine.mti_writes import kid_update_trace

KID, BASE, EXTRA = table("kid"), table("base"), table("extra")


@pytest.mark.parametrize(
    ("backend", "expected"),
    [
        (
            "postgresql",
            f'SELECT "{KID}"."base_ptr_id", "{KID}"."extra_ptr_id" FROM "{KID}" '
            f'WHERE "{KID}"."seats" >= %s',
        ),
        (
            "mysql",
            f"SELECT `{KID}`.`base_ptr_id`, `{KID}`.`extra_ptr_id` FROM `{KID}` "
            f"WHERE `{KID}`.`seats` >= %s",
        ),
    ],
)
def test_update_core_of_an_off_chain_ancestor_selects_that_ancestor_s_pk_column(
    alias, backend, expected
):
    # when
    trace = kid_update_trace(alias, {"label": "x"}, [2], backend)
    # then
    assert trace.compile_kinds[0] is ResultKind.MULTI
    assert trace.sqls[0] == expected


@pytest.mark.parametrize(
    ("backend", "expected"),
    [
        (
            "postgresql",
            f'UPDATE "{EXTRA}" SET "label" = %s WHERE "{EXTRA}"."extra_id" IN (%s, %s)',
        ),
        ("mysql", f"UPDATE `{EXTRA}` SET `label` = %s WHERE `{EXTRA}`.`extra_id` IN (%s, %s)"),
    ],
)
def test_update_core_of_an_off_chain_ancestor_filters_its_update_by_that_column(
    alias, backend, expected
):
    # when: the pk SELECT answers (kid pk, extra pk) = (1, 11), (2, 12)
    trace = kid_update_trace(alias, {"label": "x"}, [2], backend)
    # then: the Extra ids, not the Kid pks
    assert trace.sqls[-1] == expected
    assert trace.statements[-1].params == ("x", 11, 12)


@pytest.mark.parametrize("backend", ["postgresql", "mysql"])
def test_update_core_of_both_ancestors_filters_each_by_its_own_column(alias, backend):
    # when
    trace = kid_update_trace(alias, {"title": "t", "label": "x"}, [2, 2], backend)
    # then: Base by Kid's pk (column 0), Extra by its own pk (column 1)
    assert trace.compiled_kinds == [
        ResultKind.MULTI,
        ResultKind.EMPTY,
        ResultKind.ROWCOUNT,
        ResultKind.ROWCOUNT,
    ]
    assert trace.params[1:] == [
        ("t", 1, 2),
        ("x", 11, 12),
    ]


@pytest.mark.parametrize("backend", ["postgresql", "mysql"])
def test_update_core_of_an_on_chain_ancestor_only_selects_the_pk(alias, backend):
    # when: `title` is a field of Base, on the pk chain
    trace = kid_update_trace(alias, {"title": "t"}, [2], backend)
    # then: one column, and the Base UPDATE filtered by it
    assert "extra_ptr_id" not in trace.sqls[0]
    assert trace.statements[-1].params == ("t", 1, 2)


@pytest.mark.parametrize("backend", ["postgresql", "mysql"])
def test_update_core_of_the_child_and_both_ancestors_returns_the_child_s_count(alias, backend):
    # when
    trace = kid_update_trace(alias, {"title": "t", "label": "x", "seats": 3}, [2, 5, 7], backend)
    # then
    assert (trace.result, trace.error) == (2, None)
    assert trace.statements[1].params == (3, 1, 2)
