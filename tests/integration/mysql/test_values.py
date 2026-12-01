"""Row-by-row value comparison with mysqlclient (Django conversions): values AND types."""

import pytest

from tests.support.mysql_contract_streams import (
    TYPED_ROWS_SQL,
    TzCase,
    compare_typed_rows_under,
    row_types,
    rows_through,
)
from tests.support.mysql_env import MYSQL_FAMILY
from tests.support.mysql_reference import compare_outcomes
from tests.support.mysql_values import (
    TYPED_COLUMNS,
    compare_all_columns,
    compare_column,
    zero_date_row,
)

pytestmark = MYSQL_FAMILY


@pytest.mark.parametrize("column", TYPED_COLUMNS)
async def test_a_column_decodes_like_mysqlclient(typed, column):
    # when
    result = await compare_column(column)
    # then
    assert result.async_rows == result.sync_rows


async def test_a_whole_typed_row_decodes_like_mysqlclient(typed):
    # when
    result = await compare_all_columns()
    # then
    assert result.async_rows == result.sync_rows


async def test_zero_dates_decode_as_none(typed):
    # when
    row = await zero_date_row()
    # then
    assert row == (None, None, None)


async def test_a_time_column_decodes_as_a_datetime_time(typed):
    # when
    result = await compare_column("c_time")
    # then
    assert result.async_rows[0] == (("time", "datetime.time(12, 34, 56, 123456)"),)


@pytest.mark.parametrize("source", ["fetch_all", "execute", "stream"])
async def test_rows_are_plain_tuples(driver, typed, source):
    # when
    rows = await rows_through(driver, source, TYPED_ROWS_SQL)
    # then
    assert row_types(rows) == {tuple}
    assert len(rows) == 6


async def test_an_empty_result_is_an_empty_list(driver):
    # given
    async with driver.connection() as conn:
        # when
        rows = await conn.fetch_all("SELECT 1 FROM DUAL WHERE 0", None)
    # then
    assert rows == []


async def test_no_params_leaves_percent_signs_alone(driver):
    # given
    async with driver.connection() as conn:
        # when
        rows = await conn.fetch_all("SELECT '100%'", None)
    # then
    assert rows == [("100%",)]


async def test_an_empty_params_tuple_behaves_like_mysqlclient(readonly_db):
    # when
    result = await compare_outcomes("SELECT '100%'", ())
    # then
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(TzCase(True, None, "UTC"), id="use-tz-utc"),
        pytest.param(TzCase(True, None, "Asia/Seoul"), id="use-tz-settings-seoul"),
        pytest.param(TzCase(True, "Asia/Seoul", "UTC"), id="use-tz-db-seoul"),
        pytest.param(TzCase(False, None, "Asia/Seoul"), id="no-tz-seoul"),
        pytest.param(TzCase(False, None, "UTC"), id="no-tz-utc"),
    ],
)
async def test_typed_rows_decode_like_mysqlclient_under_every_time_zone_setting(typed, case):
    # when
    result = await compare_typed_rows_under(case)
    # then
    assert result.async_rows == result.sync_rows
    assert len(result.sync_rows) == 6
