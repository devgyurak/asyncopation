import pytest

from harness.catalog.models import Book, Category
from tests.support.deprecations import build_recording
from tests.support.differential import Outcome
from tests.support.select_related_cases import (
    annotation_set_flags,
    none_depths,
    select_related_paths,
)
from tests.support.select_related_graphs import (
    categories_with_attribute,
    category_chain,
    category_rows,
)
from tests.support.snapshot import snapshot_result
from tests.support.snapshot_graphs import make_one_to_one_cycle


@pytest.mark.parametrize(
    ("chains", "expected"),
    [
        pytest.param([(None,)], {1}, id="first-level"),
        pytest.param([("loaded", None)], {2}, id="second-level"),
        pytest.param([(None,), ("loaded", None), ("loaded", "loaded")], {1, 2}, id="mixed"),
        pytest.param([("loaded", "loaded")], set(), id="no-none"),
        pytest.param([("not-loaded",)], set(), id="not-loaded"),
        pytest.param([("loaded", "not-loaded")], set(), id="second-level-not-loaded"),
    ],
)
def test_none_depths_reports_the_depths_loaded_as_none(chains, expected):
    # given
    outcome = Outcome(snapshot_result(category_rows(*chains)), None, ())
    # when
    depths = none_depths(outcome, "parent", "parent")
    # then
    assert depths == expected


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        pytest.param(lambda: Book.objects.all(), set(), id="none"),
        pytest.param(
            lambda: build_recording(Book.objects.select_related)[0], set(), id="no-arguments"
        ),
        pytest.param(lambda: Book.objects.select_related("author"), {"author"}, id="one"),
        pytest.param(
            lambda: Book.objects.select_related("author__publisher", "author__profile"),
            {"author", "author__publisher", "author__profile"},
            id="branches-with-intermediate",
        ),
        pytest.param(
            lambda: Category.objects.select_related("parent__parent"),
            {"parent", "parent__parent"},
            id="self-referential",
        ),
    ],
)
def test_select_related_paths_lists_every_followed_path(build, expected):
    # when
    paths = select_related_paths(build())
    # then
    assert paths == expected


def test_none_depths_reads_the_one_row_of_a_single_outcome():
    # given
    outcome = Outcome(snapshot_result(category_chain("loaded", None)), None, ())
    # when
    depths = none_depths(outcome, "parent", "parent")
    # then
    assert depths == {2}


def test_none_depths_stops_at_a_back_reference():
    # given: author -> profile -> author is a back-reference to the root
    outcome = Outcome(snapshot_result([make_one_to_one_cycle()]), None, ())
    # when
    depths = none_depths(outcome, "profile", "author", "profile")
    # then
    assert depths == set()


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        pytest.param((True, False), {True, False}, id="mixed"),
        pytest.param((True, True), {True}, id="all-set"),
        pytest.param((False,), {False}, id="none-set"),
    ],
)
def test_annotation_set_flags_tells_which_rows_carry_the_attribute(flags, expected):
    # given
    outcome = Outcome(snapshot_result(categories_with_attribute("matched", *flags)), None, ())
    # when
    present = annotation_set_flags(outcome, "matched")
    # then
    assert present == expected
