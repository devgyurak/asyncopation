"""The return-contract helper refuses a case it does not know instead of running a default one."""

import pytest

from tests.support.mysql_txn import release_inside_a_transaction


async def test_an_unknown_release_case_is_refused():
    # when / then
    with pytest.raises(ValueError, match="unknown case 'after-eror'"):
        await release_inside_a_transaction("unused", "after-eror")
