"""`afetch()` of a generic foreign key on a cold ContentType cache opens no synchronous connection
(ADR-0010 Validation); its results are compared with Django's in `test_afetch_differential.py`."""

import pytest

from asyncopation import AFETCH_ONE, AFETCH_PEERS
from tests.support.generic_live import cold_target_read


@pytest.mark.parametrize(
    ("mode", "models"),
    [
        pytest.param(AFETCH_ONE, {("catalog", "book")}, id="one"),
        # the six comments have targets of two models
        pytest.param(AFETCH_PEERS, {("catalog", "book"), ("catalog", "author")}, id="peers"),
    ],
)
async def test_a_cold_generic_target_loads_without_a_synchronous_connection(
    async_env, mode, models
):
    # when
    read = await cold_target_read(mode)
    # then: not for the content types, the targets or the plain read that follows
    assert read.sync_connects == 0
    assert read.plain_read_is_the_target is True
    assert read.cached_models == models
    assert read.row_modes == {"FetchOne"}
