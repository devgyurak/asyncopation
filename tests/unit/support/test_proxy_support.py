"""The pure helpers of the proxy measurement scenarios (tests/support/proxy.py, issue #89)."""

import pytest

from tests.support.proxy import (
    POOL_COUNTERS,
    classify_rows,
    outcome_name,
    pool_counters_of,
    pool_delta,
)

ZEROS = dict.fromkeys(POOL_COUNTERS, 0)


@pytest.mark.parametrize(
    ("error", "rows", "expected"),
    [
        pytest.param(None, [(1,)], "correct", id="as-expected"),
        pytest.param(None, [(2000,)], "wrong:[(2000,)]", id="other-rows"),
        pytest.param(None, [], "wrong:[]", id="no-rows"),
        pytest.param(LookupError("x"), [(1,)], "LookupError", id="error-wins"),
    ],
)
def test_classify_rows_names_the_outcome(error, rows, expected):
    # when
    outcome = classify_rows(error, rows, [(1,)])
    # then
    assert outcome == expected


def test_outcome_name_is_ok_without_an_error_and_the_class_name_with_one():
    # when
    names = (outcome_name(None), outcome_name(ValueError("x")))
    # then
    assert names == ("ok", "ValueError")


def test_pool_counters_of_reads_the_matching_pool_row():
    # given
    pools = [
        {"database": "other", "user": "u", **dict.fromkeys(POOL_COUNTERS, 9)},
        {"database": "db", "user": "u", **dict.fromkeys(POOL_COUNTERS, 2)},
        {"database": "db", "user": "someone", **dict.fromkeys(POOL_COUNTERS, 7)},
    ]
    # when
    counters = pool_counters_of(pools, "db", "u")
    # then
    assert counters == dict.fromkeys(POOL_COUNTERS, 2)


def test_pool_counters_of_is_zero_without_a_pool_row():
    # when
    counters = pool_counters_of([], "db", "u")
    # then
    assert counters == ZEROS


def test_pool_delta_subtracts_per_counter():
    # given
    before = {**ZEROS, "cl_active": 1, "sv_idle": 2}
    after = {**ZEROS, "cl_active": 5, "sv_active": 3}
    # when
    delta = pool_delta(after, before)
    # then
    assert delta == {**ZEROS, "cl_active": 4, "sv_active": 3, "sv_idle": -2}
