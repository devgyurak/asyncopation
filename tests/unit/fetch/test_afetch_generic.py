"""`afetch()` of a generic foreign key without a database (ADR-0010 Decisions 2, 7 and 8): the
ContentType loads of a cold cache, what other tasks change during the awaits, cancellation, targets
on another alias and what is refused. The results against Django: test_afetch_differential.py."""

import pytest
from django.db.models import FETCH_ONE  # ty: ignore[missing-module-member] - missing from django-types

from harness.catalog.models import Comment
from tests.support.afetch_unit import (
    AUTHOR_ROWS,
    cached,
    cached_pks,
    live_peer_count,
    run,
    run_on,
)
from tests.support.generic_unit import (
    AUTHOR_TYPE,
    BOOK_ROW,
    BOOK_TYPE,
    MODES,
    NOTE_TYPE,
    OVERRIDES,
    PROXY_TYPE,
    AuthorProxy,
    LockedNote,
    author,
    cache_target,
    cache_type,
    cached_type,
    cached_types,
    cached_types_of,
    cancelled_in_statement,
    cancelled_in_the_target_type_statement,
    comments,
    isolated_types,
    patch_type_model,
    proxy_remark,
    read_error,
    remarks,
    run_routed_targets,
    run_while,
    tables,
    target_pks,
    two_aliases,
    without,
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
    assert "catalog.author; asyncopation never creates one" in outcome.message
    assert len(outcome.statements) == 1


async def test_a_key_that_names_a_proxy_caches_the_concrete_type_and_never_matches(
    compile_env, monkeypatch
):
    # given: Django itself would have stored the concrete model's type
    cache_type(PROXY_TYPE)
    patch_type_model(monkeypatch, AuthorProxy)
    (comment,) = comments(10, type_id=31)
    # when
    outcome = await run(compile_env, comment, "target", [AUTHOR_ROWS[10]], [AUTHOR_TYPE])
    # then: Django loads such a target again on every read; the raising mode refuses to
    assert tables(outcome) == ["catalog_author", "django_content_type"]
    assert outcome.value_pk == 10
    assert read_error(comment) == "FieldFetchBlocked"


async def test_a_proxy_target_matches_when_the_field_wants_the_exact_model(
    compile_env, monkeypatch
):
    # given: `for_concrete_model=False`
    cache_type(PROXY_TYPE)
    patch_type_model(monkeypatch, AuthorProxy)
    remark = proxy_remark(10)
    # when
    outcome = await run(compile_env, remark, "exact", [AUTHOR_ROWS[10]])
    # then: no lookup of the concrete model's type, and the plain read finds the target
    assert tables(outcome) == ["catalog_author"]
    assert remark.exact is outcome.value


async def test_a_type_row_spelled_in_another_case_is_looked_up_once(compile_env):
    # given: what a case-insensitive collation answers the match check of a cached target with
    (comment,) = comments(10)
    target = author(10)
    cache_target(comment, target)
    # when
    outcome = await run(compile_env, comment, "target", [(7, "Catalog", "author")])
    # then: the next pass finds the type under the key it looks up
    assert outcome.value is target
    assert len(outcome.statements) == 1


async def test_the_match_check_looks_the_type_up_on_the_target_s_alias(compile_env):
    # given: the type is cached for the cached target's alias only
    cache_type(alias="other")
    (comment,) = comments(10)
    target = author(10, alias="other")
    cache_target(comment, target)
    # when
    outcome = await run(compile_env, comment, "target")
    # then
    assert outcome.value is target
    assert outcome.statements == []


async def test_a_cached_target_of_another_type_is_stale_whatever_its_pk(compile_env):
    # given: author 10 is cached, the key names book 10
    cache_type()
    cache_type(BOOK_TYPE)
    (comment,) = comments(10, type_id=BOOK_TYPE[0])
    cache_target(comment, author(10))
    # when
    outcome = await run(compile_env, comment, "target", [])
    # then
    assert tables(outcome) == ["catalog_book"]


async def test_a_missing_target_re_keyed_during_the_await_is_loaded_for_the_new_key(compile_env):
    # given
    cache_type()
    (comment,) = comments(99)
    # when: no author 99; another task sets author 12 meanwhile
    outcome = await run_while(
        compile_env,
        [lambda: setattr(comment, "object_id", 12)],
        comment,
        [],
        [AUTHOR_ROWS[12]],
        mode=MODES["one"],
    )
    # then: None is not cached for the new key
    assert outcome.value_pk == 12


async def test_the_type_of_a_target_on_the_instance_s_alias_is_looked_up_once(compile_env):
    # given: a comment of `other`, no router
    (comment,) = comments(10, alias="other")
    # when
    outcome = await run_on(
        compile_env.other, compile_env, comment, "target", [AUTHOR_TYPE], [AUTHOR_ROWS[10]]
    )
    # then: nothing asks `default`
    assert outcome.value_pk == 10
    assert outcome.statements == []
    assert len(compile_env.other.statements) == 2


async def test_a_group_s_type_is_looked_up_on_its_last_instance_s_alias(compile_env):
    # given: id 7 is the author type on `default` and the book type on `other`
    cache_type()
    cache_type(BOOK_TYPE)  # the loaded book's own type
    cache_type((7, "catalog", "book"), alias="other")
    peers = two_aliases()
    # when
    outcome = await run(compile_env, peers[0], "target", [BOOK_ROW])
    # then: Django takes the last instance of the group for the alias, and matches each instance
    # with the type its own alias gives the id
    assert tables(outcome) == ["catalog_book"]
    assert cached_types_of(peers, "target") == ["NoneType", "Book"]


async def test_comments_without_an_object_id_ask_for_no_target(compile_env):
    # given
    peers = comments(None, None)
    # when: a cold cache
    outcome = await run(compile_env, peers[0], "target", [AUTHOR_TYPE])
    # then: only the match key's lookup, as Django's `gfk_key` runs it
    assert outcome.value is None
    assert tables(outcome) == ["django_content_type"]


async def test_a_peer_without_a_content_type_keeps_its_object_id_deferred(compile_env):
    # given
    cache_type()
    peers = comments(10, 11)
    vars(peers[1])["content_type_id"] = None
    without(peers[1], "object_id")
    # when
    outcome = await run(compile_env, peers[0], "target", [AUTHOR_ROWS[10]])
    # then: Django never reads it
    assert tables(outcome) == ["catalog_author"]
    assert "object_id" not in peers[1].__dict__


async def test_an_unsaved_comment_without_a_content_type_attname_has_no_target(compile_env):
    # given: Django reads the attname with a default, which swallows the AttributeError
    comment = without(Comment(object_id=10), "content_type_id")
    # when
    outcome = await run(compile_env, comment, "target")
    # then
    assert (outcome.error, outcome.value, outcome.statements) == (None, None, [])


async def test_a_cancelled_target_type_query_assigns_no_target(compile_env):
    # given: the targets are loaded, their own type is being looked up on `other`
    cache_type()
    peers = comments(10, 11)
    # when
    cancelled = await cancelled_in_the_target_type_statement(compile_env, peers)
    # then
    assert cancelled is True
    assert cached_pks(peers, "target") == ("<missing>", "<missing>")


async def test_a_cancelled_target_type_query_assigns_no_target_on_the_one_path(
    compile_env, monkeypatch
):
    # given: a key that names a proxy, so the loaded target's concrete type is looked up
    cache_type(PROXY_TYPE)
    patch_type_model(monkeypatch, AuthorProxy)
    remark = proxy_remark(10)
    # when
    cancelled = await cancelled_in_statement(compile_env, remark, [AUTHOR_ROWS[10]], at=2)
    # then
    assert cancelled is True
    assert cached(remark, "target") == "<missing>"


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
