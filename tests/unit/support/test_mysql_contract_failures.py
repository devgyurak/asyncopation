"""The temporary-login sweep of the MySQL/MariaDB contract scenarios drops only its own stale
users."""

import pytest

from tests.support.mysql_contract_failures import new_login_name, stale_logins


@pytest.mark.parametrize(
    ("user", "stale"),
    [
        pytest.param("aotmp_1764540000_0a1b2c", True, id="older-than-an-hour"),
        pytest.param("aotmp_1764547000_0a1b2c", False, id="recent"),
        pytest.param("aotmp_4f3e2d1c_0a1b", False, id="not-an-epoch"),
        pytest.param("aotmp_1764540000", False, id="no-suffix"),
        pytest.param("e2e_1764540000_0123456789", False, id="an-e2e-user"),
        pytest.param("asyncopation", False, id="the-test-account"),
    ],
)
def test_only_temporary_logins_older_than_the_stale_age_are_swept(user, stale):
    # when
    found = stale_logins([user], now=1_764_547_200)
    # then
    assert (found == [user]) is stale


def test_a_new_login_name_carries_its_creation_time_and_fits_mysqls_limit():
    # when
    user = new_login_name(1_764_547_200.7)
    # then
    assert user.startswith("aotmp_1764547200_")
    assert len(user) <= 32
