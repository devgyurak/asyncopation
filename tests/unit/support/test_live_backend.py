"""The backend vocabulary of the live connection tests (`tests.support.live_backend`)."""

import pytest

from tests.support.live_backend import Sessions, series_sql, slow_sql


@pytest.mark.parametrize("count", [0, 1001])
def test_a_series_outside_what_with_recursive_allows_everywhere_is_refused(count):
    # when / then: MySQL and MariaDB stop a recursive CTE at 1000 rows
    with pytest.raises(ValueError, match=r"1\.\.1000"):
        series_sql(count)


@pytest.mark.parametrize("count", [1, 1000])
def test_a_series_of_one_to_a_thousand_rows_is_accepted(count):
    # when
    sql = series_sql(count)
    # then
    assert sql.endswith(f"WHERE n < {count}) SELECT n FROM series ORDER BY n")


def test_a_series_counts_from_one_in_order():
    # when
    sql = series_sql(25)
    # then
    assert sql == (
        "WITH RECURSIVE series (n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM series "
        "WHERE n < 25) SELECT n FROM series ORDER BY n"
    )


def test_a_slow_statement_carries_its_marker_as_a_literal():
    # when
    sql = slow_sql("asyncopation-live-abc", seconds=2)
    # then
    assert sql.endswith("(2), 'asyncopation-live-abc'")


async def test_counting_the_sessions_of_a_pool_that_opened_none_is_an_error():
    # given: MySQL / MariaDB sessions are the thread ids the pool opened; none were recorded
    sessions = Sessions(thread_ids=[])
    # when / then: "no session left" must not pass because nothing was tracked
    with pytest.raises(AssertionError, match="opened no connection"):
        await sessions.count()
