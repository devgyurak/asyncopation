"""One benchmark result out of several runs (bench/combine.py)."""

import pytest

from bench.combine import combine
from tests.support.bench_settings import load_run


def test_a_row_is_the_median_of_the_runs_with_their_range():
    # when
    combined = combine([load_run(rps=10.0), load_run(rps=30.0), load_run(rps=11.0)])
    # then
    row = combined["results"][0]
    assert (row["rps"], row["rps_range"]) == (11.0, [10.0, 30.0])
    assert combined["meta"]["runs"] == 3


def test_the_machine_can_be_described():
    # when
    combined = combine([load_run()], machine="a quiet one")
    # then
    assert combined["meta"]["machine"] == "a quiet one"


def test_a_row_that_failed_in_one_run_is_no_result():
    # when
    combined = combine([load_run(), load_run(status="failed-requests")])
    # then
    assert combined["results"][0]["status"] == "failed-requests"


def test_runs_with_another_set_up_are_not_combined():
    # when / then
    with pytest.raises(ValueError, match="workers"):
        combine([load_run(), load_run(workers=8)])


def test_runs_with_other_rows_are_not_combined():
    # when / then
    with pytest.raises(ValueError, match="different rows"):
        combine([load_run(), load_run(config="asyncopation")])
