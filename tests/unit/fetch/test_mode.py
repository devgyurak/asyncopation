"""`FETCH_RAISE_PEERS` (ADR-0010 Decision 1): Django's `FETCH_RAISE` that tracks peers."""

import pytest
from django.core.exceptions import FieldFetchBlocked  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models import FETCH_ONE, FETCH_PEERS, FETCH_RAISE  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.fetch_modes import FetchRaise  # ty: ignore[import-not-found] - missing from django-types

from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS, FetchRaisePeers, is_raising
from tests.support.fetch_modes import (
    COPIES,
    FETCHERS,
    blocked_error,
    message_and_notes,
    unpickled_instance_mode,
    unpickled_queryset_mode,
)


def test_fetch_raise_peers_is_a_fetch_raise():
    # when
    raising = isinstance(FETCH_RAISE_PEERS, FetchRaise)
    # then
    assert raising is True


def test_fetch_raise_peers_tracks_peers():
    # when
    tracks = FETCH_RAISE_PEERS.track_peers
    # then
    assert tracks is True


def test_fetch_raise_peers_declares_its_own_empty_slots():
    # when
    slots = vars(FetchRaisePeers).get("__slots__")
    # then: without its own `__slots__` the subclass would give the singleton a `__dict__`
    assert slots == ()
    assert not hasattr(FETCH_RAISE_PEERS, "__dict__")


@pytest.mark.parametrize(("build", "name"), FETCHERS)
def test_access_under_fetch_raise_peers_raises_fetch_raise_s_message(build, name):
    # given
    django = blocked_error(build, name, FETCH_RAISE)
    # when
    ours = blocked_error(build, name, FETCH_RAISE_PEERS)
    # then
    assert str(ours) == str(django)


@pytest.mark.parametrize(("build", "name"), FETCHERS)
def test_access_under_fetch_raise_peers_adds_one_note_naming_afetch(build, name):
    # given
    django = blocked_error(build, name, FETCH_RAISE)
    # when
    ours = blocked_error(build, name, FETCH_RAISE_PEERS)
    # then
    assert message_and_notes(django)[1] == []
    assert message_and_notes(ours)[1] == [f'Load it first with: await afetch(instance, "{name}")']


@pytest.mark.parametrize(("build", "name"), FETCHERS)
def test_access_under_fetch_raise_peers_suppresses_the_context_as_fetch_raise_does(build, name):
    # when
    error = blocked_error(build, name, FETCH_RAISE_PEERS)
    # then
    assert isinstance(error, FieldFetchBlocked)
    assert (error.__cause__, error.__suppress_context__) == (None, True)


# The pickle reference of the singleton itself is pinned in
# tests/unit/django_drift/test_fetch_modes_drift.py, which the django-main canary runs too.


@pytest.mark.parametrize("duplicate", COPIES)
def test_a_copy_of_fetch_raise_peers_is_the_singleton(duplicate):
    # when
    copied = duplicate(FETCH_RAISE_PEERS)
    # then
    assert copied is FETCH_RAISE_PEERS


def test_an_unpickled_instance_keeps_fetch_raise_peers():
    # when
    mode = unpickled_instance_mode(FETCH_RAISE_PEERS)
    # then
    assert mode is FETCH_RAISE_PEERS


def test_an_unpickled_queryset_keeps_fetch_raise_peers():
    # when
    mode = unpickled_queryset_mode(FETCH_RAISE_PEERS)
    # then
    assert mode is FETCH_RAISE_PEERS


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        pytest.param(FETCH_RAISE, True, id="django-fetch-raise"),
        pytest.param(FETCH_RAISE_PEERS, True, id="fetch-raise-peers"),
        pytest.param(FETCH_ONE, False, id="fetch-one"),
        pytest.param(FETCH_PEERS, False, id="fetch-peers"),
    ],
)
def test_is_raising_tells_the_raising_modes_from_the_loading_ones(mode, expected):
    # when
    raising = is_raising(mode)
    # then
    assert raising is expected
