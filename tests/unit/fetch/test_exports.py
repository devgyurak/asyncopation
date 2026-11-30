"""The fetch API is exported lazily from the package root (ADR-0010 Decision 2)."""

import pytest

import asyncopation
from asyncopation.fetch import api


@pytest.mark.parametrize("name", ["afetch", "AsyncFetch", "AFETCH_ONE", "AFETCH_PEERS"])
def test_the_root_exports_the_fetch_api(name):
    # when
    exported = getattr(asyncopation, name)
    # then
    assert exported is getattr(api, name)
    assert name in asyncopation.__all__


def test_the_afetch_modes_are_not_django_fetch_modes():
    # when
    names = (repr(asyncopation.AFETCH_ONE), repr(asyncopation.AFETCH_PEERS))
    # then
    assert names == ("AFETCH_ONE", "AFETCH_PEERS")
    assert not hasattr(asyncopation.AFETCH_PEERS, "track_peers")
