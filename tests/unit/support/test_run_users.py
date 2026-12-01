"""Names of the database users a test run creates on the shared MySQL/MariaDB servers."""

import pytest

from tests.support.run_users import run_user_name, stale_run_users


def test_a_run_user_name_longer_than_mysqls_limit_is_refused():
    # when / then
    with pytest.raises(ValueError, match="32 characters"):
        run_user_name("a_prefix_far_too_long_", 1_764_547_200, suffix_length=10)


@pytest.mark.parametrize(
    ("user", "stale"),
    [
        pytest.param("pre_1764540000_0a1b2c", True, id="older-than-an-hour"),
        pytest.param("pre_1764547000_0a1b2c", False, id="recent"),
        # now is 1_764_547_200: an hour exactly is kept, one second more is stale
        pytest.param("pre_1764543600_0a1b2c", False, id="exactly-an-hour"),
        pytest.param("pre_1764543599_0a1b2c", True, id="an-hour-and-a-second"),
        pytest.param("pre_1764540000_", False, id="empty-suffix"),
        pytest.param("pre_1764540000_0a1b_2c", False, id="extra-part"),
        pytest.param("other_1764540000_0a1b2c", False, id="another-prefix"),
    ],
)
def test_only_names_of_the_prefix_older_than_the_stale_age_are_stale(user, stale):
    # when
    found = stale_run_users([user], "pre_", now=1_764_547_200)
    # then
    assert (found == [user]) is stale
