"""`raw()` with a write that returns rows (#130, ADR-0022)."""

import pytest

from tests.support.backends import DELETE_RETURNING_ONLY, POSTGRESQL_ONLY
from tests.support.raw import compared


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("update", marks=POSTGRESQL_ONLY, id="update"),
        pytest.param("delete", marks=DELETE_RETURNING_ONLY, id="delete"),
    ],
)
async def test_a_raw_write_that_returns_rows_answers_as_django(write_env, name):
    # when
    ours, django = await compared(name)
    # then
    assert (ours.error, ours.rows) == (None, django.rows)
    assert ours.statements == django.statements
