"""One benchmark result out of several runs (bench/combine.py)."""

import pytest

from bench.combine import SAME, combine
from tests.support.bench_settings import load_run, missing_lines, readme_cells, report_rows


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


@pytest.mark.parametrize("key", SAME)
def test_runs_with_another_set_up_are_not_combined(key):
    # when / then
    with pytest.raises(ValueError, match="the runs differ"):
        combine([load_run(), load_run(**{key: "other"})])


def test_a_combined_result_is_not_combined_again():
    # when / then
    with pytest.raises(ValueError, match="cannot be combined again"):
        combine([load_run(), combine([load_run()])])


def test_the_highest_error_rate_is_kept():
    # when
    combined = combine([load_run(), load_run(), load_run(error_rate=0.001)])
    # then
    assert combined["results"][0]["error_rate"] == 0.001


@pytest.mark.parametrize("backend", ["postgresql", "mysql", "mariadb"])
def test_the_report_quotes_the_baseline(backend):
    # when
    rows = report_rows(backend)
    # then
    assert missing_lines(rows, "docs/benchmarks.md") == []


@pytest.mark.parametrize("readme", ["README.md", "README-KO.md"])
@pytest.mark.parametrize("backend", ["postgresql", "mysql"])
def test_the_readme_quotes_the_baseline(backend, readme):
    # when
    cells = readme_cells(backend)
    # then
    assert missing_lines(cells, readme) == []


def test_runs_with_other_rows_are_not_combined():
    # when / then
    with pytest.raises(ValueError, match="different rows"):
        combine([load_run(), load_run(config="asyncopation")])
