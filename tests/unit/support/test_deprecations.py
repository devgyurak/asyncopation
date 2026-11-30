import warnings

import pytest
from django.utils.deprecation import RemovedInDjango2028Warning  # ty: ignore[missing-module-member] - missing from django-types

from harness.catalog.models import Book
from tests.support.deprecations import (
    FLAT_WITHOUT_FIELD,
    NO_ARGUMENTS,
    build_lines,
    build_locations,
    build_recording,
    evaluation_locations,
    recording,
    repository_path,
)


def warn_then_fail():
    warnings.warn("first", RemovedInDjango2028Warning, stacklevel=1)
    raise LookupError("then fails")


def warn_here():
    warnings.warn("here", RemovedInDjango2028Warning, stacklevel=1)
    warnings.warn("dropped", ResourceWarning, stacklevel=1)


async def awarn_here():
    warn_here()


def test_build_recording_records_the_deprecation_of_a_build():
    # when
    _qs, caught = build_recording(lambda: Book.objects.values_list(flat=True))
    # then
    assert caught == (FLAT_WITHOUT_FIELD,)


def test_build_recording_records_the_select_related_deprecation():
    # when
    _qs, caught = build_recording(Book.objects.select_related)
    # then
    assert caught == (NO_ARGUMENTS,)


def test_build_recording_returns_what_the_build_returns():
    # when
    qs, _caught = build_recording(lambda: Book.objects.values_list(flat=True))
    # then
    assert qs._fields == ("id",)


def test_build_recording_records_nothing_for_a_build_without_warnings():
    # when
    _qs, caught = build_recording(lambda: Book.objects.values_list("pk", flat=True))
    # then
    assert caught == ()


def test_recording_keeps_the_warnings_of_a_block_that_raises():
    # given
    sink = []
    # when
    with pytest.raises(LookupError), recording(sink):
        warn_then_fail()
    # then
    assert sink == [("RemovedInDjango2028Warning", "first")]


def test_recording_drops_warnings_that_are_not_deprecations():
    # given
    sink = []
    # when
    with recording(sink):
        warnings.warn("unrelated", ResourceWarning, stacklevel=1)
    # then
    assert sink == []


def test_build_recording_leaves_warnings_as_errors_afterwards():
    # given
    build_recording(lambda: Book.objects.values_list(flat=True))
    # when / then
    with pytest.raises(RemovedInDjango2028Warning):
        Book.objects.values_list(flat=True)


def test_repository_path_is_relative_inside_the_repository():
    # when
    path = repository_path(__file__)
    # then
    assert path == "tests/unit/support/test_deprecations.py"


def test_repository_path_leaves_a_file_outside_the_repository_unchanged():
    # when
    path = repository_path("/elsewhere/module.py")
    # then
    assert path == "/elsewhere/module.py"


def test_build_locations_records_the_file_of_each_deprecation():
    # when
    located = build_locations(warn_here)
    # then
    assert located == (("RemovedInDjango2028Warning", "tests/unit/support/test_deprecations.py"),)


def test_build_locations_leaves_warnings_as_errors_afterwards():
    # given
    build_locations(warn_here)
    # when / then
    with pytest.raises(RemovedInDjango2028Warning):
        warn_here()


async def test_evaluation_locations_records_the_file_of_each_deprecation():
    # when
    located = await evaluation_locations(awarn_here)
    # then
    assert located == (("RemovedInDjango2028Warning", "tests/unit/support/test_deprecations.py"),)


async def test_evaluation_locations_leaves_warnings_as_errors_afterwards():
    # given
    await evaluation_locations(awarn_here)
    # when / then
    with pytest.raises(RemovedInDjango2028Warning):
        warn_here()


def test_build_locations_propagates_the_error_of_a_build_that_raises():
    # when / then
    with pytest.raises(LookupError):
        build_locations(warn_then_fail)


def test_build_lines_records_the_file_and_line_of_each_deprecation():
    # when
    lines = build_lines(warn_here)
    # then
    assert lines == (
        ("tests/unit/support/test_deprecations.py", warn_here.__code__.co_firstlineno + 1),
    )
