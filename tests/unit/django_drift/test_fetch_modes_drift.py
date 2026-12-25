"""Drift: the behaviour `FETCH_RAISE_PEERS` relies on (ADR-0010 Decisions 1 and 9).

Django's source is parsed, never executed, so these pins also run in the `django-main` canary.
"""

import ast

import pytest
from django.db.models import FETCH_RAISE  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from tests.support.fetch_mode_drift import (
    FETCH_MODE_CLASSES,
    TRACK_PEERS_READERS,
    class_surface,
    comparison_lines,
    fetch_mode_classes,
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


def test_django_reads_track_peers_once_in_each_iterable_and_in_the_populator():
    # when
    readers = track_peers_readers()
    # then
    assert readers == TRACK_PEERS_READERS


def test_django_fetch_mode_classes_keep_their_bases_and_members():
    # when
    classes = fetch_mode_classes()
    # then: a new hook on FetchMode (next to `track_peers`) would bypass FetchRaisePeers
    assert classes == FETCH_MODE_CLASSES


# -- the detectors themselves ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("x = mode is FETCH_RAISE", [1]),
        ("x = qs._fetch_mode == models.FETCH_PEERS", [1]),
        ("x = mode in (FETCH_ONE, FETCH_PEERS)", [1]),
        ("x = DEFAULT_FETCH_MODE is not mode", [1]),
        ("x = isinstance(mode, FetchRaise)", [1]),
        ("x = isinstance(mode, (fetch_modes.FetchPeers, int))", [1]),
        ("x = type(mode) is FetchOne", [1]),
        ("x = type(mode).__name__ == 'FetchRaise'", [1]),
        ("x = mode.__reduce__() == 'FETCH_RAISE'", [1]),
        ("x = {FETCH_ONE: 1}[mode]", [1]),
        ("from django.db.models import FETCH_RAISE as R\nx = mode is R", [2]),
        ("import django.db.models.fetch_modes.FetchPeers as P\nx = isinstance(mode, P)", [2]),
        ("match mode:\n    case FetchRaise():\n        pass", [2]),
        ("match mode:\n    case fetch_modes.FETCH_RAISE:\n        pass", [2]),
    ],
)
def test_comparison_lines_finds_a_comparison_that_singles_out_a_mode(source, expected):
    # when
    lines = comparison_lines(ast.parse(source))
    # then
    assert lines == expected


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
        return self.fetch_mode.track_peers or other.track_peers
def h(mode):
    mode.track_peers = True
"""
    # when
    readers = track_peers_reads(ast.parse(source))
    # then
    assert readers == {"<module>": 1, "A.f": 2, "A.f.<locals>.g": 1}


def test_class_surface_lists_bases_and_class_body_names():
    # given
    source = """
class A(B, mod.C):
    x = 1
    y: int = 2
    def f(self): pass
    class D: pass
"""
    # when
    surface = class_surface(ast.parse(source))
    # then
    assert surface == {"A": (("B", "C"), ("D", "f", "x", "y"))}
