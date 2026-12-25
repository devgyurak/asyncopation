"""The fetch API is exported lazily from the package root (ADR-0010 Decision 2)."""

import pytest
from django.db.models.fetch_modes import FetchMode  # ty: ignore[import-not-found] - missing from django-types

import asyncopation
from asyncopation.fetch import api, related


@pytest.mark.parametrize("name", ["afetch", "AsyncFetch", "AFETCH_ONE", "AFETCH_PEERS"])
def test_the_root_exports_the_fetch_api(name):
    # when
    exported = getattr(asyncopation, name)
    # then
    assert exported is getattr(api, name)
    assert name in asyncopation.__all__


def test_the_root_exports_aprefetch_related_objects():
    # when
    exported = asyncopation.aprefetch_related_objects
    # then
    assert exported is related.aprefetch_related_objects
    assert "aprefetch_related_objects" in asyncopation.__all__


@pytest.mark.parametrize("name", ["AFETCH_ONE", "AFETCH_PEERS"])
def test_the_afetch_modes_are_not_django_fetch_modes(name):
    # when
    mode = getattr(asyncopation, name)
    # then
    assert repr(mode) == name
    assert not isinstance(mode, FetchMode)
