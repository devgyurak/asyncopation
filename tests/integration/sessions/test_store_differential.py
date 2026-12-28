"""Our session store beside Django's database store (ADR-0026 Decisions 1 and 6): the same results, errors, rows,
statements and log messages."""

import pytest

from tests.support.sessions.live import SCRIPTS, compare


@pytest.mark.parametrize("name", sorted(SCRIPTS))
async def test_a_script_does_what_django_s_store_does(session_env, name):
    # when
    ours, django_s = await compare(name)
    # then
    assert ours.steps == django_s.steps
    assert ours.rows == django_s.rows
    assert ours.shapes == django_s.shapes
    assert ours.logged == django_s.logged


@pytest.mark.parametrize("name", sorted(SCRIPTS))
async def test_a_script_inside_a_block_does_what_django_s_store_does(session_env, name):
    # when
    ours, django_s = await compare(name, in_block=True)
    # then
    assert ours.steps == django_s.steps
    assert ours.rows == django_s.rows
    assert ours.shapes == django_s.shapes
    assert ours.logged == django_s.logged
