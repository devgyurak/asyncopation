"""`peers_level`: the shape of the peers lists the `alist()` peers tests compare."""

import pytest

from tests.support.peers import LEVEL_SHAPES, peers_level


@pytest.mark.parametrize(("build", "expected"), LEVEL_SHAPES)
def test_peers_level_reports_the_lists_their_size_and_whether_they_hold_the_objects(
    build, expected
):
    # given
    objects = build()
    # when
    level = peers_level(objects)
    # then
    assert level == expected
