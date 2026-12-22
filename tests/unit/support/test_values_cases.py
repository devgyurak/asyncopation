from collections import namedtuple

import pytest

from tests.support.differential import Outcome
from tests.support.snapshot import snapshot_result
from tests.support.values_cases import rows_with_none

Row = namedtuple("Row", ["title", "name"])


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        pytest.param([{"title": "a", "name": None}], 1, id="dict-row"),
        pytest.param([("a", None)], 1, id="values-list-row"),
        pytest.param([None], 1, id="flat-row"),
        pytest.param([Row("a", None)], 1, id="named-row"),
        pytest.param([{"title": "a", "name": "b"}, ("a", "b"), "a"], 0, id="rows-without-none"),
        pytest.param([("a", None), ("a", "b"), {"x": None}, None], 3, id="mixed"),
    ],
)
def test_rows_with_none_counts_the_rows_holding_a_none_in_any_row_shape(rows, expected):
    # given
    outcome = Outcome(snapshot_result(rows), None, ())
    # when
    count = rows_with_none(outcome)
    # then
    assert count == expected
