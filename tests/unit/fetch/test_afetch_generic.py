"""`afetch()` of a generic foreign key without a database (ADR-0010 Decisions 2, 7 and 8): the
ContentType loads of a cold cache, what other tasks change during the awaits, cancellation, targets
on another alias and what is refused. The results against Django: test_afetch_differential.py."""

import pytest
from django.db.models import FETCH_ONE  # ty: ignore[missing-module-member] - missing from django-types

from tests.support.afetch_unit import AUTHOR_ROWS, cached, cached_pks, live_peer_count, run
from tests.support.generic_unit import (
    AUTHOR_TYPE,
    MODES,
    NOTE_TYPE,
    OVERRIDES,
    LockedNote,
    author,
    cache_target,
    cache_type,
    cached_type,
    cached_types,
    cancelled_in_statement,
    comments,
    isolated_types,
    patch_type_model,
    remarks,
    run_routed_targets,
    run_while,
    tables,
    target_pks,
)

types = pytest.fixture(isolated_types, name="types", autouse=True)
both_modes = pytest.mark.parametrize("mode", MODES.values(), ids=MODES)


@both_modes
async def test_a_cold_cache_loads_the_content_type_before_the_target(compile_env, mode):
    # given
    peers = comments(10, 10)
    # when
    outcome = await run(
        compile_env, peers[0], "target", [AUTHOR_TYPE], [AUTHOR_ROWS[10]], mode=mode
    )
    # then
    assert tables(outcome) == ["django_content_type", "catalog_author"]
    assert outcome.value_pk == 10


async def test_the_cached_content_type_row_is_fetch_one_without_peers(compile_env):
    # given: a process-global cache that sync code reads
    peers = comments(10)
    # when
    await run(compile_env, peers[0], "target", [AUTHOR_TYPE], [AUTHOR_ROWS[10]])
    # then
    assert cached_types() == ["('catalog', 'author')", "7"]
    assert cached_type()._state.fetch_mode is FETCH_ONE


async def test_a_plain_read_after_the_load_runs_no_query(compile_env):
    # given: the unit suite refuses every synchronous query
    peers = comments(10, 11)
    await run(compile_env, peers[0], "target", [AUTHOR_TYPE], [AUTHOR_ROWS[10], AUTHOR_ROWS[11]])
    # when
    read = target_pks(peers)
    # then
    assert read == [10, 11]


async def test_a_content_type_another_task_cached_during_its_query_is_not_replaced(compile_env):
    # given
    (comment,) = comments(10)
    # when
    await run_while(
        compile_env, [cache_type], comment, [AUTHOR_TYPE], [AUTHOR_ROWS[10]], mode=MODES["one"]
    )
    # then: the cached object is the one another task stored (never loaded, so still `adding`)
    assert cached_type()._state.adding is True


@both_modes
async def test_a_target_another_task_assigns_during_the_await_is_kept_and_returned(
    compile_env, mode
):
    # given
    cache_type()
    peers = comments(10, 11)
    assigned = author(10)
    # when
    outcome = await run_while(
        compile_env,
        [lambda: cache_target(peers[0], assigned)],
        peers[0],
        [AUTHOR_ROWS[10]],
        mode=mode,
    )
    # then
    assert outcome.value is assigned
    assert cached(peers[0], "target") is assigned
    assert len(outcome.statements) == 1


@both_modes
async def test_a_comment_re_keyed_during_the_await_is_loaded_again(compile_env, mode):
    # given
    cache_type()
    peers = comments(10, 10)
    # when
    outcome = await run_while(
        compile_env,
        [lambda: setattr(peers[0], "object_id", 12)],
        peers[0],
        [AUTHOR_ROWS[10]],
        [AUTHOR_ROWS[12]],
        mode=mode,
    )
    # then
    assert outcome.value_pk == 12
    assert len(outcome.statements) == 2


async def test_a_stale_target_is_replaced_on_the_one_path_only_when_nobody_changed_it(compile_env):
    # given: the cached author is not the one `object_id` names
    cache_type()
    (comment,) = comments(10)
    cache_target(comment, author(99))
    # when: another task replaces the stale entry during the target's query
    replacement = author(10)
    outcome = await run_while(
        compile_env,
        [lambda: cache_target(comment, replacement)],
        comment,
        [AUTHOR_ROWS[10]],
        mode=MODES["one"],
    )
    # then
    assert outcome.value is replacement


@pytest.mark.parametrize(
    ("at", "expected_types"),
    [
        pytest.param(1, [], id="content-type"),
        pytest.param(2, ["('catalog', 'author')", "7"], id="target"),
    ],
)
async def test_a_cancelled_afetch_assigns_no_target(compile_env, at, expected_types):
    # given
    peers = comments(10, 11)
    # when
    cancelled = await cancelled_in_statement(compile_env, peers[0], [AUTHOR_TYPE], at=at)
    # then: the content type a finished statement loaded stays cached
    assert cancelled is True
    assert cached_pks(peers, "target") == ("<missing>", "<missing>")
    assert cached_types() == expected_types


async def test_a_target_on_another_alias_gets_its_content_type_cached_there(compile_env):
    # given: the router reads the authors from `other`
    peers = comments(10, 11)
    # when
    outcome = await run_routed_targets(compile_env, peers, AUTHOR_TYPE)
    # then: the next plain read looks the target's type up on `other` and finds it
    assert outcome.value_pk == 10
    assert len(outcome.statements) == 1
    assert len(compile_env.other.statements) == 2
    assert cached_types("other") == ["('catalog', 'author')", "7"]


async def test_a_target_alias_without_the_content_type_row_does_not_fail_the_load(compile_env):
    # given
    peers = comments(10, 11)
    # when: the ContentType query on `other` finds no row
    outcome = await run_routed_targets(compile_env, peers)
    # then
    assert outcome.value_pk == 10
    assert cached_types("other") == []


async def test_a_cached_target_whose_content_type_row_is_missing_raises_instead_of_creating_it(
    compile_env,
):
    # given: Django's match check would run `get_or_create`
    (comment,) = comments(10)
    cache_target(comment, author(10))
    # when
    outcome = await run(compile_env, comment, "target", [])
    # then
    assert outcome.error_type == "DoesNotExist"
    assert "catalog.author; afetch() never creates one" in outcome.message
    assert len(outcome.statements) == 1


async def test_a_content_type_without_a_model_fails_as_in_django(compile_env):
    # given: a stale row of a removed model
    cache_type((7, "catalog", "removed"))
    (comment,) = comments(10)
    # when
    outcome = await run(compile_env, comment, "target")
    # then
    assert outcome.error_type == "AttributeError"
    assert outcome.message == "'NoneType' object has no attribute '_base_manager'"
    assert outcome.statements == []


@both_modes
async def test_a_target_whose_base_manager_selects_for_update_is_refused(
    compile_env, monkeypatch, mode
):
    # given
    cache_type(NOTE_TYPE)
    patch_type_model(monkeypatch, LockedNote)
    peers = remarks(2)
    assert live_peer_count(peers[0]) == 2
    # when
    outcome = await run(compile_env, peers[0], "target", mode=mode)
    # then
    assert outcome.error_type == "NotImplementedError"
    assert "select_for_update" in outcome.message
    assert outcome.statements == []


@pytest.mark.parametrize(("name", "method"), OVERRIDES.items(), ids=OVERRIDES)
async def test_a_subclass_overriding_a_ported_method_is_refused(compile_env, name, method):
    # given
    peers = remarks(2)
    # when
    outcome = await run(compile_env, peers[0], name)
    # then
    assert outcome.error_type == "NotImplementedError"
    assert f"overrides {method} of" in outcome.message
    assert outcome.statements == []
