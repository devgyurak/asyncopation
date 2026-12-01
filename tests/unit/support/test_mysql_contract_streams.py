"""The stream-scenario row reader refuses a source it does not know instead of reading a default one."""

import pytest

from tests.support.mysql_contract_streams import row_types, rows_through


async def test_an_unknown_row_source_is_refused_before_borrowing():
    # when / then: the driver is never touched (None would fail on `.connection()`)
    with pytest.raises(ValueError, match="unknown source 'fetchall'"):
        await rows_through(None, "fetchall", "SELECT 1")


def test_row_types_lists_every_row_type_once():
    # when
    kinds = row_types([(1,), [2], (3,)])
    # then
    assert kinds == {tuple, list}
