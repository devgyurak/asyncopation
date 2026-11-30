import warnings

import pytest
from django.utils.deprecation import RemovedInDjango2028Warning  # ty: ignore[missing-module-member] - missing from django-types

from harness.catalog.models import Book
from tests.support.deprecations import FLAT_WITHOUT_FIELD, NO_ARGUMENTS, build_recording, recording


def warn_then_fail():
    warnings.warn("first", RemovedInDjango2028Warning, stacklevel=1)
    raise LookupError("then fails")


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
