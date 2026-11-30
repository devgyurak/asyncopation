"""Drift: the behaviour `FETCH_RAISE_PEERS` relies on (ADR-0010 Decisions 1 and 9).

Django's source is parsed, never executed, so these pins also run in the `django-main` canary.
"""

import ast

import pytest
from django.db.models import FETCH_RAISE  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from tests.support.fetch_mode_drift import (
    TRACK_PEERS_READERS,
    comparison_lines,
    mode_comparisons,
    track_peers_readers,
    track_peers_reads,
)
from tests.support.fetch_modes import pickle_globals


def test_fetch_raise_peers_pickles_as_a_reference_to_asyncopation_django_fetch_modes():
    # when
    references = pickle_globals(FETCH_RAISE_PEERS)
    # then: the module path and the name are part of the pickle format of every loaded instance
    assert references == ["asyncopation._django.fetch_modes FETCH_RAISE_PEERS"]


def test_django_fetch_raise_still_pickles_by_its_global_name():
    # when
    references = pickle_globals(FETCH_RAISE)
    # then: the mechanism our subclass reuses (`__reduce__` returning a name)
    assert references == ["django.db.models.fetch_modes FETCH_RAISE"]


def test_django_never_compares_a_fetch_mode_with_one_of_its_modes():
    # when
    comparisons = mode_comparisons()
    # then: a check like `mode is FETCH_RAISE` would treat FETCH_RAISE_PEERS differently
    assert comparisons == []


def test_django_reads_track_peers_only_in_the_two_iterables_and_the_populator():
    # when
    readers = track_peers_readers()
    # then
    assert readers == TRACK_PEERS_READERS


# -- the detectors themselves ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        "x = mode is FETCH_RAISE",
        "x = qs._fetch_mode == models.FETCH_PEERS",
        "x = mode in (FETCH_ONE, FETCH_PEERS)",
        "x = DEFAULT_FETCH_MODE is not mode",
        "x = isinstance(mode, FetchRaise)",
        "x = isinstance(mode, (fetch_modes.FetchPeers, int))",
        "x = type(mode) is FetchOne",
    ],
)
def test_comparison_lines_finds_a_comparison_that_singles_out_a_mode(source):
    # when
    lines = comparison_lines(ast.parse(source))
    # then
    assert lines == [1]


@pytest.mark.parametrize(
    "source", ["mode.fetch(self, instance)", "qs.fetch_mode(FETCH_RAISE)", "x = mode is other"]
)
def test_comparison_lines_ignores_calls_and_other_comparisons(source):
    # when
    lines = comparison_lines(ast.parse(source))
    # then
    assert lines == []


def test_track_peers_reads_names_the_innermost_function_or_the_module():
    # given
    source = """
x = mode.track_peers
class A:
    def f(self):
        def g():
            return getattr(mode, "track_peers")
        return self.fetch_mode.track_peers
def h(mode):
    mode.track_peers = True
"""
    # when
    readers = track_peers_reads(ast.parse(source))
    # then
    assert readers == {"<module>", "A.f", "A.f.<locals>.g"}
