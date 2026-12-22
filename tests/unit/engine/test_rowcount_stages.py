"""`ResultKind.ROWCOUNT` (ADR-0002 Decision 2, amended for #22): `compile_statement` compiles a
`DeleteQuery` / `UpdateQuery` without reading `col_count` / `has_extra_select`, an empty one is
EMPTY but keeps `requested`; `execute_rowcount` answers the driver's rowcount, and `None` for EMPTY
without any statement or event."""

import pytest

from asyncopation.engine.compiled import ResultKind
from asyncopation.testing import ExecResult
from tests.support.engine.rowcount import compile_rowcount, execute_rowcount_case, fields_of


def test_result_kind_has_a_rowcount_member():
    # when
    kind = ResultKind("rowcount")
    # then
    assert kind is ResultKind.ROWCOUNT


@pytest.mark.parametrize("name", ["delete", "update"])
def test_a_rowcount_statement_has_no_columns_and_no_extra_select(alias, name):
    # when
    compiled = compile_rowcount(name, alias)
    # then
    assert fields_of(compiled) == (ResultKind.ROWCOUNT, ResultKind.ROWCOUNT, 0, False, ())


@pytest.mark.parametrize(
    ("name", "sql", "params"),
    [
        ("delete", 'DELETE FROM "catalog_book" WHERE "catalog_book"."pages" > %s', (100,)),
        (
            "update",
            'UPDATE "catalog_book" SET "pages" = %s WHERE "catalog_book"."pages" > %s',
            (5, 100),
        ),
    ],
)
def test_a_rowcount_statement_carries_its_sql_and_params(alias, name, sql, params):
    # when
    compiled = compile_rowcount(name, alias)
    # then
    assert (compiled.sql, compiled.params) == (sql, params)


@pytest.mark.parametrize("name", ["delete-of-nothing", "update-without-values"])
def test_an_empty_write_statement_is_empty_and_keeps_rowcount_as_requested(alias, name):
    # when
    compiled = compile_rowcount(name, alias)
    # then
    assert fields_of(compiled) == (ResultKind.EMPTY, ResultKind.ROWCOUNT, 0, False, ())
    assert (compiled.sql, compiled.params) == ("", ())


async def test_execute_rowcount_answers_the_rowcount_of_the_driver(compile_env):
    # when
    executed = await execute_rowcount_case(compile_env, "delete", ExecResult(rowcount=3))
    # then
    assert executed.result == 3


async def test_execute_rowcount_passes_an_unknown_rowcount_through(compile_env):
    # when: the driver does not know (Django's `cursor.rowcount` is -1 then)
    executed = await execute_rowcount_case(compile_env, "update", ExecResult(rowcount=-1))
    # then
    assert executed.result == -1


@pytest.mark.parametrize("name", ["delete", "update"])
async def test_execute_rowcount_executes_the_compiled_sql_once(compile_env, name):
    # when
    executed = await execute_rowcount_case(compile_env, name, ExecResult(rowcount=1))
    # then
    assert executed.statements == [("execute", executed.compiled.sql, executed.compiled.params)]


async def test_execute_rowcount_is_observed_like_any_statement(compile_env):
    # when
    executed = await execute_rowcount_case(compile_env, "delete", ExecResult(rowcount=1))
    # then
    assert executed.events == ["query_started", "query_finished"]


@pytest.mark.parametrize("name", ["delete-of-nothing", "update-without-values"])
async def test_execute_rowcount_of_an_empty_statement_is_none_without_io(compile_env, name):
    # when
    executed = await execute_rowcount_case(compile_env, name)
    # then
    assert (executed.result, executed.statements, executed.events) == (None, [], [])
