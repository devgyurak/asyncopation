"""``asave()``, ``acreate()`` and ``abulk_create()`` on the recording driver (no database; ADR-0014): the
statements and their transaction, cancellation, where user code runs. The values are compared with
Django's in tests/integration/writes."""

import uuid
from datetime import UTC, datetime

import pytest

from asyncopation import aq, asave
from asyncopation.writes.deferred import load_core
from harness.catalog.models import Place
from tests.support.writes.fake import (
    A_QUERY_OF_A_RECEIVER,
    CREATORS,
    auto_created_row,
    bulk,
    bulk_proxies,
    cancelled,
    child_without_its_parents_key,
    count,
    create_related,
    create_through,
    holds_its_parent,
    last_sql,
    load_whose_pk_changes,
    loaded,
    loaded_plain,
    loaded_to_raise_without_name,
    loaded_without_name,
    marked_created,
    marked_saved,
    named_owner,
    new_noted,
    new_plain,
    new_proxy,
    new_restaurant,
    one_row_per_statement,
    order_attnames_and_what_django_reads,
    owner_without_a_code,
    parameters,
    passwords_changed,
    picture_without_its_image,
    plains,
    publisher_without_its_name,
    query_after_a_failed_save,
    remark_without_its_target_key,
    restaurant_copy_without_serves_pizza,
    restaurant_with_a_cached_parent,
    restaurant_with_a_pk,
    routed_saves,
    rows,
    rows_without_returning,
    run,
    save_with_receivers,
    saved_book,
    saved_in_a_block,
    saved_in_a_block_with_a_querying_receiver,
    saved_to,
    scope_calls,
    sends_without_receivers,
    stamped_copy_without_what_pre_save_sets,
    state,
    states,
    uses_connection,
)
from tests.support.writes.models import (
    CheckedFirst,
    DatabaseKeyed,
    Diamond,
    KeptElsewhere,
    Noted,
    OnlyKey,
    Plain,
    PlainProxy,
)

UUID = uuid.UUID(int=1)


# -- the statements of asave() ------------------------------------------------------------------------
async def test_a_new_object_is_one_insert_without_a_transaction(compile_env):
    # given
    obj = new_plain()
    # when
    saved = await run(compile_env, asave(obj), rows((7,)))
    # then
    assert (saved.error, saved.statements) == (None, ["INSERT"])
    assert state(obj) == (7, False, "default")


async def test_a_loaded_object_is_one_update(compile_env):
    # when
    saved = await run(compile_env, asave(loaded_plain()), count(1))
    # then
    assert (saved.error, saved.statements) == (None, ["UPDATE"])


async def test_an_update_that_matches_no_row_is_followed_by_an_insert(compile_env):
    # when
    saved = await run(compile_env, asave(loaded_plain()), count(0), rows((1,)))
    # then
    assert (saved.error, saved.statements) == (None, ["UPDATE", "INSERT"])


async def test_a_forced_update_that_matches_no_row_raises(compile_env):
    # when
    saved = await run(compile_env, asave(loaded_plain(), force_update=True), count(0))
    # then
    assert (saved.error, saved.statements) == ("NotUpdated", ["UPDATE"])


async def test_a_multi_table_save_runs_in_one_transaction(compile_env):
    # when
    saved = await run(compile_env, asave(new_restaurant()), rows((7,)), count(1))
    # then
    assert saved.error is None
    assert saved.statements == ["begin", "INSERT", "INSERT", "commit"]


async def test_a_multi_table_save_that_fails_is_rolled_back(compile_env):
    # given
    obj = new_restaurant()
    # when
    saved = await run(compile_env, asave(obj), rows((7,)), RuntimeError("no"))
    # then
    assert saved.error == "RuntimeError"
    assert saved.statements == ["begin", "INSERT", "INSERT", "rollback"]
    assert obj._state.adding is True


async def test_a_cancelled_multi_table_save_never_commits(compile_env):
    # given
    obj = new_restaurant()
    # when
    was_cancelled, statements = await cancelled(compile_env, asave(obj), rows((7,)))
    # then
    assert was_cancelled is True
    assert "commit" not in statements
    assert obj._state.adding is True


async def test_a_deferred_field_is_loaded_before_the_update(compile_env):
    # given
    obj = loaded_without_name()
    # when
    saved = await run(compile_env, asave(obj, update_fields=["name"]), [(1, "db")], count(1))
    # then
    assert (saved.error, saved.statements, obj.name) == (None, ["SELECT", "UPDATE"], "db")


async def test_a_deferred_field_that_pre_save_sets_is_not_missed_in_a_copy(compile_env):
    # given: no pk, so a read of a deferred field would raise
    obj = stamped_copy_without_what_pre_save_sets()
    # when
    saved = await run(compile_env, asave(obj), rows((2,)))
    # then
    assert (saved.error, saved.statements) == (None, ["INSERT"])
    assert parameters(compile_env) == ("n", "me", "me")


async def test_a_value_kept_outside_the_instance_s_dict_is_not_a_deferred_one(compile_env):
    # given: a stored object, whose value nothing has to load
    obj = loaded(KeptElsewhere(pk=1, name="n", secret="s"))
    # when
    saved = await run(compile_env, asave(obj, update_fields=["secret"]), count(1))
    # then
    assert (saved.error, saved.statements) == (None, ["UPDATE"])
    assert parameters(compile_env)[0] == "s"


async def test_a_deferred_field_is_loaded_whatever_the_fetch_mode_of_the_object(compile_env):
    # given: Django's save raises FieldFetchBlocked
    obj = loaded_to_raise_without_name()
    # when
    saved = await run(compile_env, asave(obj, update_fields=["name"]), [(1, "db")], count(1))
    # then
    assert (saved.error, saved.statements, obj.name) == (None, ["SELECT", "UPDATE"], "db")


async def test_a_deferred_field_is_loaded_inside_the_transaction_of_the_save(compile_env):
    # given: a copy, which has the key of its row again once its parent is saved
    obj = restaurant_copy_without_serves_pizza()
    # when
    saved = await run(compile_env, asave(obj), count(1), [(1, True)], count(1))
    # then
    assert (saved.error, obj.pk, obj.serves_pizza) == (None, 1, True)
    assert saved.statements == ["begin", "UPDATE", "SELECT", "UPDATE", "commit"]


async def test_a_deferred_image_with_dimension_fields_is_loaded_alone(compile_env):
    # given: building a new instance with it would read its deferred dimensions
    obj = picture_without_its_image()
    # when
    saved = await run(compile_env, asave(obj, update_fields=["image"]), [(1, "a.png")], count(1))
    # then
    assert (saved.error, saved.statements) == (None, ["SELECT", "UPDATE"])
    assert parameters(compile_env)[0] == "a.png"


def test_an_order_by_a_generic_foreign_key_reads_both_of_its_fields():
    # when
    ours, django = order_attnames_and_what_django_reads()
    # then
    assert ours == django


async def test_what_the_order_reads_is_loaded_before_the_order_query(compile_env):
    # given
    obj = remark_without_its_target_key()
    # when
    saved = await run(compile_env, asave(obj, force_insert=True), [(1, 7)], [(3,)], rows((1,)))
    # then
    assert (saved.error, obj.object_id, obj._order) == (None, 7, 3)
    assert saved.statements == ["SELECT", "SELECT", "INSERT"]


def test_a_parent_link_that_is_no_deferred_attribute_cannot_be_loaded():
    # given
    core = load_core(child_without_its_parents_key(), ["id"])
    # when / then
    with pytest.raises(NotImplementedError, match=r"'plain_ptr_id'.*no DeferredAttribute"):
        next(core)


def test_a_load_starts_again_when_the_pk_changed_meanwhile():
    # when
    asked, name = load_whose_pk_changes()
    # then
    assert (asked, name) == ([["1"], ["2"]], "new")


async def test_no_update_fields_is_no_statement(compile_env):
    # when
    saved = await run(compile_env, asave(loaded_plain(), update_fields=[]))
    # then
    assert (saved.error, saved.statements) == (None, [])


async def test_a_pk_the_database_makes_is_left_to_it(compile_env):
    # given
    obj = DatabaseKeyed(name="n")
    # when
    saved = await run(compile_env, asave(obj), rows((UUID,)))
    # then
    assert (saved.error, saved.statements, obj.pk) == (None, ["INSERT"], UUID)
    assert parameters(compile_env) == ("n",)  # no NULL for the pk


async def test_a_new_object_with_a_pk_the_database_could_make_is_inserted_at_once(compile_env):
    # when
    saved = await run(compile_env, asave(DatabaseKeyed(pk=UUID, name="n")), rows((UUID,)))
    # then: no UPDATE is tried
    assert (saved.error, saved.statements) == (None, ["INSERT"])


async def test_a_multi_table_save_drops_the_parent_object_it_was_given(compile_env):
    # given
    obj = restaurant_with_a_cached_parent()
    held = holds_its_parent(obj)
    # when
    saved = await run(compile_env, asave(obj), count(1), count(1))
    # then: the next access reads the parent again
    assert saved.error is None
    assert (held, holds_its_parent(obj)) == (True, False)


async def test_a_deferred_object_saved_to_another_database_is_loaded_and_written_whole(
    compile_env,
):
    # given
    obj = publisher_without_its_name()
    compile_env.default.queue([(1, "db")])
    # when
    on_default, on_other = await saved_to(compile_env, obj, count(1), using="other")
    # then
    assert (on_default, on_other, obj.name) == (["fetch_all"], ["execute"], "db")


async def test_the_write_router_is_given_the_instance(compile_env):
    # when
    on_default, on_other = await saved_to(compile_env, new_plain("other"), rows((1,)))
    # then
    assert (on_default, on_other) == ([], ["execute"])


async def test_a_common_ancestor_is_saved_once(compile_env):
    # when
    saved = await run(compile_env, asave(Diamond(name="n")), rows((7,)), rows(), rows(), rows())
    # then: a table below an inserted one is inserted without an UPDATE first
    assert saved.error is None
    assert saved.statements == ["begin", *["INSERT"] * 4, "commit"]


@pytest.mark.parametrize(
    ("found", "statements"), [([(1,)], ["SELECT"]), ([], ["SELECT", "INSERT"])]
)
async def test_a_table_with_only_a_key_is_asked_for_the_row(compile_env, found, statements):
    # when
    saved = await run(compile_env, asave(loaded(OnlyKey(id=1))), found, rows((1,)))
    # then
    assert (saved.error, saved.statements) == (None, statements)


@pytest.mark.parametrize(
    ("still_there", "statements"),
    [
        ([(1,)], ["SELECT", "UPDATE", "SELECT"]),
        ([], ["SELECT", "UPDATE", "SELECT", "INSERT"]),
    ],
)
async def test_select_on_save_asks_again_after_an_update_that_matched_nothing(
    compile_env, still_there, statements
):
    # given
    obj = loaded(CheckedFirst(pk=1, name="n"))
    # when
    saved = await run(compile_env, asave(obj), [(1,)], count(0), still_there, rows((1,)))
    # then
    assert (saved.error, saved.statements) == (None, statements)


async def test_a_failed_save_breaks_the_block_it_ran_in(compile_env):
    # when
    first, second = await query_after_a_failed_save(compile_env)
    # then
    assert (first, second) == ("IntegrityError", "TransactionManagementError")


# -- user code -----------------------------------------------------------------------------------------
async def test_async_receivers_are_awaited_around_the_statement(compile_env):
    # when
    events = await save_with_receivers(compile_env, new_plain(), rows((7,)))
    # then
    assert events == [("pre_save", 0), ("post_save", 1)]


@pytest.mark.parametrize(
    ("sender", "events"),
    [(PlainProxy, [("pre_save", 0), ("post_save", 1)]), (Plain, [])],
    ids=["the-proxy", "its-concrete-model"],
)
async def test_the_sender_of_a_proxy_s_save_is_the_proxy(compile_env, sender, events):
    # when
    received = await save_with_receivers(compile_env, new_proxy(), rows((7,)), sender=sender)
    # then
    assert received == events


async def test_a_receiver_queries_the_alias_of_its_block_only_from_the_task_of_the_save(
    compile_env,
):
    # when
    saved = await run(
        compile_env, saved_in_a_block_with_a_querying_receiver(), rows((7,)), rows((1,))
    )
    # then: refused on 6.1, where Django runs an async receiver in a task of its own (ADR-0014 Decision 4)
    assert (saved.error, saved.statements) == A_QUERY_OF_A_RECEIVER


async def test_an_auto_created_row_sends_no_signal(compile_env):
    # when
    events = await save_with_receivers(compile_env, auto_created_row(), rows((7,)))
    # then: as Django
    assert events == []


async def test_a_signal_nobody_listens_to_is_not_sent(compile_env, monkeypatch):
    # when
    sent = await sends_without_receivers(compile_env, monkeypatch)
    # then
    assert sent == []


async def test_a_parent_named_in_force_insert_is_inserted_without_an_update(compile_env):
    # when
    saved = await run(
        compile_env,
        asave(restaurant_with_a_pk(), force_insert=(Place,)),
        rows((5,)),
        count(1),
    )
    # then
    assert saved.error is None
    assert saved.statements == ["begin", "INSERT", "INSERT", "commit"]


async def test_the_receivers_of_a_multi_table_save_run_outside_its_transaction(compile_env):
    # when
    events = await save_with_receivers(compile_env, new_restaurant(), rows((7,)), count(1))
    # then: BEGIN, two INSERTs and COMMIT are between them
    assert events == [("pre_save", 0), ("post_save", 4)]


async def test_pre_save_runs_inside_the_compile_scope_and_the_converters_outside(compile_env):
    # given
    scope_calls().clear()
    # when
    await run(compile_env, asave(new_noted()), rows((7, 3)))
    # then
    assert set(scope_calls()) == {("pre_save", True), ("from_db_value", False)}


@pytest.mark.parametrize("how", ["atomic", "on_commit"])
async def test_a_pre_save_that_uses_django_s_connection_fails_before_any_statement(
    compile_env, how
):
    # when
    saved = await run(compile_env, asave(uses_connection(how)))
    # then
    assert (saved.error, saved.statements) == ("CompileOnlyConnectionError", [])


@pytest.mark.parametrize("how", ["atomic", "on_commit"])
async def test_a_pre_save_that_uses_django_s_connection_fails_in_a_block_too(compile_env, how):
    # when
    saved = await run(compile_env, saved_in_a_block(uses_connection(how)))
    # then
    assert (saved.error, saved.statements) == (
        "CompileOnlyConnectionError",
        ["begin", "rollback"],
    )


async def test_a_given_value_of_a_column_with_a_default_is_read_back(compile_env):
    # when: as Django does on a backend with INSERT ... RETURNING
    await run(compile_env, asave(new_noted(count=5)), rows((7, 5)))
    # then
    assert last_sql(compile_env).endswith(
        'RETURNING "write_refusals_noted"."id", "write_refusals_noted"."count"'
    )


def test_only_the_key_is_read_back_from_a_backend_without_returning():
    # when: `count` has a database default too
    returned, converted = rows_without_returning(Noted, lastrowid=7)
    # then
    assert (returned, converted) == ([(7,)], ["id"])


async def test_the_password_validators_hear_of_a_changed_password_once(compile_env):
    # when
    changed, left = await passwords_changed(compile_env)
    # then
    assert (changed, left) == ([("secret", "m@example.com")], None)


async def test_acreate_calls_the_asave_of_a_marked_model(compile_env):
    # when
    name, given = await marked_created(compile_env)
    # then
    assert (name, given) == ("N", {"force_insert": True, "using": "default"})


async def test_asave_passes_a_marked_asave_only_what_it_was_given(compile_env):
    # when
    given = await marked_saved(compile_env, update_fields=["name"])
    # then
    assert given == {"update_fields": ["name"]}


# -- acreate() and abulk_create() ---------------------------------------------------------------------
@pytest.mark.parametrize("entry", CREATORS)
async def test_acreate_returns_a_saved_object_that_raises_on_access(compile_env, entry):
    # when
    pk, raises_on_access, statements = await create_through(compile_env, entry)
    # then
    assert (pk, raises_on_access, statements) == (7, True, ["INSERT"])


@pytest.mark.parametrize(
    ("owner", "relation", "values", "calls"),
    [
        (named_owner("n"), "by_code", {"name": "n"}, [["execute"], []]),
        (named_owner("other"), "by_code", {"name": "n"}, [[], ["execute"]]),
        (
            saved_book(),
            "comments",
            {"body": "n", "created_at": datetime(2026, 1, 1, tzinfo=UTC)},
            [["execute"], []],
        ),
    ],
    ids=["foreign-key", "foreign-key-to-other", "generic"],
)
async def test_acreate_of_a_related_manager_routes_by_its_instance(
    compile_env, related_managers, owner, relation, values, calls
):
    # when
    made, still_prefetched = await create_related(compile_env, owner, relation, **values)
    # then: what the owner had prefetched is stale
    assert (made, still_prefetched) == (calls, False)


@pytest.mark.parametrize(
    ("method", "statements"),
    [
        ("aget_or_create", ["fetch_all", "begin", "execute", "commit"]),
        (
            "aupdate_or_create",
            ["begin", "fetch_all", "savepoint", "execute", "release_savepoint", "commit"],
        ),
    ],
)
async def test_the_other_creators_of_a_related_manager_route_by_its_instance(
    compile_env, related_managers, method, statements
):
    # when
    made, still_prefetched = await create_related(
        compile_env, named_owner("other"), "by_code", [], method=method, name="n"
    )
    # then: the read too; as in Django, they keep what the owner had prefetched
    assert (made, still_prefetched) == ([[], statements], True)


async def test_acreate_of_a_related_manager_needs_the_key_it_points_to(
    compile_env, related_managers
):
    # given
    objects = aq(owner_without_a_code().by_code)
    # when
    created = await run(compile_env, objects.acreate(name="n"), rows((7,)))
    # then
    assert (created.error, created.statements) == ("ValueError", [])


async def test_abulk_create_of_one_batch_is_one_insert(compile_env):
    # given
    objs = plains("a", "b")
    # when
    created = await run(compile_env, bulk(objs), rows((1,), (2,)))
    # then
    assert (created.error, created.statements) == (None, ["INSERT"])
    assert created.result == objs
    assert states(objs) == [(1, False, "default"), (2, False, "default")]


async def test_abulk_create_of_two_batches_runs_in_one_transaction(compile_env):
    # when
    created = await run(
        compile_env, bulk(plains("a", "b", "c"), batch_size=2), rows((1,), (2,)), rows((3,))
    )
    # then
    assert created.error is None
    assert created.statements == ["begin", "INSERT", "INSERT", "commit"]


async def test_abulk_create_with_and_without_a_pk_runs_in_one_transaction(compile_env):
    # when
    created = await run(
        compile_env, bulk([new_plain("a", pk=5), new_plain("b")]), rows((5,)), rows((6,))
    )
    # then
    assert created.error is None
    assert created.statements == ["begin", "INSERT", "INSERT", "commit"]


async def test_a_batch_is_never_larger_than_the_backend_takes(compile_env, monkeypatch):
    # given
    one_row_per_statement(monkeypatch)
    # when
    created = await run(compile_env, bulk(plains("a", "b"), batch_size=2), rows((1,)), rows((2,)))
    # then
    assert (created.error, created.statements) == (None, ["begin", "INSERT", "INSERT", "commit"])


async def test_an_upsert_by_pk_sets_what_it_returned(compile_env):
    # given
    objs = [new_plain("a", pk=5)]
    options = {"update_conflicts": True, "unique_fields": ["pk"], "update_fields": ["name"]}
    # when
    created = await run(compile_env, bulk(objs, **options), rows((6,)))
    # then
    assert (created.error, states(objs)) == (None, [(6, False, "default")])
    assert 'ON CONFLICT("id") DO UPDATE' in last_sql(compile_env)


async def test_abulk_create_of_a_proxy_writes_its_table(compile_env):
    # when
    created = await run(compile_env, bulk_proxies("a"), rows((1,)))
    # then
    assert (created.error, created.statements) == (None, ["INSERT"])


async def test_abulk_create_returns_a_list_of_what_an_iterator_gave(compile_env):
    # given
    objs = plains("a", "b")
    # when
    created = await run(compile_env, bulk(iter(objs)), rows((1,), (2,)))
    # then
    assert created.result == objs


async def test_a_cancelled_abulk_create_never_commits(compile_env):
    # given
    call = bulk(plains("a", "b"), batch_size=1)
    # when
    was_cancelled, statements = await cancelled(compile_env, call, rows((1,)))
    # then
    assert was_cancelled is True
    assert "commit" not in statements


@pytest.mark.parametrize("empty", [[], ()])
async def test_abulk_create_of_nothing_returns_it_and_sends_nothing(compile_env, empty):
    # when
    created = await run(compile_env, bulk(empty))
    # then
    assert created.result is empty
    assert created.statements == []


async def test_writes_go_to_the_alias_the_router_writes_to(compile_env):
    # when
    on_default, on_other, alias = await routed_saves(compile_env)
    # then
    assert (on_default, alias) == ([], "other")
    assert on_other.count("execute") == 6
    assert on_other.count("fetch_all") == 2
