"""`AsyncModel`'s methods beside Django's synchronous ones (ADR-0019), over the cases of `asave(obj)` and
`adelete(obj)`."""

import pytest

from tests.support.deletion.live import INSTANCE_CASE_NAMES
from tests.support.writes.live import SAVES
from tests.support.writes.spelled import (
    compare_delete,
    compare_save,
    error_of_an_unknown_alias,
    kiosk_s_life,
    rolled_back,
    undone,
)


@pytest.mark.parametrize("name", sorted(SAVES))
async def test_asave_of_the_model_matches_django(write_env, name):
    # when
    pair = await compare_save(name, receivers=True)
    # then
    assert (pair.ours.error, pair.ours.result) == (pair.django.error, pair.django.result)
    assert pair.ours.instances == pair.django.instances
    assert pair.ours.rows == pair.django.rows
    assert pair.ours.calls == pair.django.calls


@pytest.mark.parametrize("name", sorted(SAVES))
async def test_asave_of_the_model_runs_django_s_statements(write_env, name):
    # when
    pair = await compare_save(name, mode="in-block")
    # then
    assert pair.ours.shapes == pair.django.shapes


@pytest.mark.parametrize("name", INSTANCE_CASE_NAMES)
async def test_adelete_of_the_model_matches_django(write_env, monkeypatch, name):
    # when
    pair = await compare_delete(name, monkeypatch)
    # then
    assert (pair.ours.result, pair.ours.error) == (pair.django.result, pair.django.error)
    assert pair.ours.rows == pair.django.rows
    assert pair.ours.calls == pair.django.calls


async def test_a_child_of_an_async_model_has_the_methods(write_env):
    # when
    created, changed, deleted = await kiosk_s_life()
    # then
    assert created == [["life-1"], 1]
    assert changed == ("life-2", [["life-2"], 1])
    assert deleted == (None, [[], 0])


@pytest.mark.parametrize("name", ["asave", "adelete"])
async def test_a_method_writes_to_the_alias_asked_for(write_env, name):
    # when
    message = await error_of_an_unknown_alias(name)
    # then
    assert "nowhere" in message


async def test_the_methods_take_part_in_the_block(write_env):
    # when
    left = await rolled_back()
    # then
    assert left == []


async def test_a_reload_and_a_delete_take_part_in_the_block(write_env):
    # when
    seen, left = await undone()
    # then: the reload saw the uncommitted change, and the delete was rolled back
    assert seen == "changed"
    assert left == ["kept"]
