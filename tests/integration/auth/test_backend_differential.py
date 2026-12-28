"""Our authentication backend beside Django's (ADR-0026 Decisions 3 and 5): the same results, errors, statements, rows
and number of hashes."""

import pytest

from tests.support.auth.live import (
    AUTHENTICATE,
    CALLS,
    compare,
    refused_by_a_backend,
    with_a_natural_key_of_the_project,
    with_hooks,
)


@pytest.mark.parametrize("name", sorted(CALLS))
async def test_a_call_does_what_django_s_backend_does(users, name):
    # when
    ours, django_s = await compare(name)
    # then
    assert ours.results == django_s.results
    assert ours.shapes == django_s.shapes
    assert ours.rows == django_s.rows
    assert (ours.hashes, ours.on_the_loop) == (django_s.hashes, 0)


@pytest.mark.parametrize("name", sorted(AUTHENTICATE))
async def test_a_call_inside_a_block_does_what_django_s_backend_does(users, name):
    # when
    ours, django_s = await compare(name, in_block=True)
    # then
    assert ours.results == django_s.results
    assert ours.shapes == django_s.shapes
    assert ours.rows == django_s.rows
    assert (ours.hashes, ours.on_the_loop) == (django_s.hashes, 0)


async def test_the_hooks_of_a_subclass_are_asked(users):
    # when
    inactive, permissions = await with_hooks()
    # then
    assert inactive == ("user", "off")
    assert permissions == {"catalog.add_book"}


async def test_a_natural_key_of_the_project_is_used(users):
    # when
    found, asked = await with_a_natural_key_of_the_project()
    # then
    assert found == ("user", "ann")
    assert asked == ["ANN"]


async def test_a_user_model_that_cannot_be_saved_is_refused_before_the_hash(users):
    # when
    error, hashes = await refused_by_a_backend()
    # then
    assert "aauthenticate() of a SavesInSync: the model overrides save()" in error
    assert hashes == 0
