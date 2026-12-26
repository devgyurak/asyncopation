"""The version parsing behind `_django.release.AFTER_6_1` (ADR-0010 Decision 9)."""

import pytest

from asyncopation._django.release import release


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        pytest.param("6.1.3", (6, 1, 3), id="older-patch"),
        pytest.param("6.1.4", (6, 1, 4), id="locked"),
        pytest.param("6.2.dev20261129123456", (6, 2, 0), id="main"),
        pytest.param("6.2a1", (6, 2, 0), id="alpha"),
        pytest.param("2028.1", (2028, 1, 0), id="calendar"),
    ],
)
def test_the_release_of_a_django_version_string_is_three_integers(version, expected):
    # when
    parsed = release(version)
    # then
    assert parsed == expected


def test_a_string_that_is_no_version_is_refused():
    # when / then
    with pytest.raises(ValueError, match="not a Django version"):
        release("main")
