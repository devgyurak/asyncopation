"""`aadd()`, `aremove()`, `aclear()`, `aset()` and the many-to-many `acreate()` family on a recording driver
(ADR-0021): what they refuse when called, and what the comparison with Django's sync managers does not see."""

import pytest

from asyncopation import SyncEvaluationError
from tests.support.relations.fake import (
    ACCEPTED,
    DROPS,
    MISSING,
    OWN_METHOD,
    REFUSED,
    SYNCHRONOUS,
    add_clubs_without_a_code,
    add_objects_routed_by_themselves,
    add_routed_by_the_instance,
    add_through_the_twin,
    add_with_a_failing_receiver,
    cancelled_in_a_set,
    cancelled_while_adding_what_was_created,
    clear_the_relation_of_a_class_with_its_own_aclear,
    error_of_a_write_whose_owner_lost_its_key,
    prefetched_after,
    read_after_a_failed_write,
    read_around_a_creation,
    read_around_a_write,
    remove_comments_one_by_one,
    said,
    set_from_a_wrapper,
    set_with_a_proxy,
    unstarted,
)

pytestmark = pytest.mark.usefixtures("related_managers")


@pytest.mark.parametrize("name", list(REFUSED))
def test_a_class_whose_own_code_would_be_skipped_is_refused_when_called(compile_env, name):
    # given
    call, message = REFUSED[name]
    # when / then: no coroutine exists yet
    with pytest.raises(NotImplementedError, match=message):
        call()
    assert said(compile_env) == []


@pytest.mark.parametrize("name", list(ACCEPTED))
def test_the_class_that_django_would_run_decides_and_not_the_prefetched_one(compile_env, name):
    # when
    call = ACCEPTED[name]()
    call.close()
    # then
    assert said(compile_env) == []


@pytest.mark.parametrize("name", list(MISSING))
def test_what_has_no_such_method_in_django_has_none_here(compile_env, name):
    # when / then
    with pytest.raises(AttributeError):
        MISSING[name]()


@pytest.mark.parametrize("name", list(OWN_METHOD))
async def test_a_method_of_the_application_s_queryset_keeps_its_name(compile_env, name):
    # when
    result = await OWN_METHOD[name]()
    # then
    assert result == (1, 2)


async def test_a_relation_write_of_django_s_manager_comes_before_a_method_of_the_class(compile_env):
    # when
    statements = await clear_the_relation_of_a_class_with_its_own_aclear(compile_env)
    # then
    assert statements == ["UPDATE relation_refusals_loose"]


async def test_the_error_of_the_write_is_raised_and_not_that_of_the_next_read(compile_env):
    # when
    error = await error_of_a_write_whose_owner_lost_its_key(compile_env)
    # then: Django's `_check_fk_val`
    assert "needs to have a value for field" in str(error)


async def test_a_call_sends_nothing_before_it_is_awaited(compile_env):
    # when
    statements = await unstarted(compile_env)
    # then
    assert statements == []


async def test_the_wrapper_reads_the_relation_again_after_its_write(compile_env):
    # when
    reads = await read_around_a_write(compile_env)
    # then
    assert (reads.before, reads.after, reads.cache_kept) == ([], [5], False)


@pytest.mark.parametrize(
    ("action", "statements"),
    [
        ("pre_add", ["begin", "SELECT admiration", "rollback"]),
        ("post_add", ["begin", "SELECT admiration", "INSERT admiration", "rollback"]),
    ],
)
async def test_an_exception_of_a_receiver_rolls_the_write_back(compile_env, action, statements):
    # when
    error, sent = await add_with_a_failing_receiver(compile_env, action)
    # then
    assert error == action
    assert sent == statements


async def test_the_keys_that_were_not_loaded_are_read_in_one_query(compile_env):
    # when
    statements = await add_clubs_without_a_code(compile_env)
    # then
    assert statements.count("SELECT club") == 1
    assert statements[-2:] == ["INSERT membership", "commit"]


async def test_aset_reads_the_queryset_it_is_given_without_filling_it(compile_env):
    # when
    statements, untouched = await set_from_a_wrapper(compile_env)
    # then: read before the transaction
    assert statements[:2] == ["SELECT person", "begin"]
    assert untouched


@pytest.mark.parametrize("name", ["default", "other"])
async def test_the_instance_routes_the_write(compile_env, name):
    # given
    written = ["begin", "SELECT admiration", "INSERT admiration", "commit"]
    # when
    on_default, on_other = await add_routed_by_the_instance(compile_env, name)
    # then
    assert {"default": on_default, "other": on_other} == {"default": [], "other": [], name: written}


async def test_an_empty_generic_relation_is_cleared_with_its_read_alone(compile_env):
    # when
    statements = await remove_comments_one_by_one(compile_env)
    # then
    assert statements == ["begin", "SELECT comment", "commit"]


@pytest.mark.parametrize("name", list(SYNCHRONOUS))
def test_the_synchronous_name_says_which_one_to_await(compile_env, name):
    # when / then
    with pytest.raises(SyncEvaluationError, match=rf"await a{name.partition('-')[0]}\(\) instead"):
        SYNCHRONOUS[name]()


@pytest.mark.parametrize("name", list(DROPS))
async def test_a_write_drops_the_prefetched_objects(compile_env, name):
    # when
    kept, statements = await prefetched_after(compile_env, name)
    # then: the next read is a query
    assert (kept, statements) == (False, 1)


async def test_the_wrapper_reads_the_relation_again_after_a_write_that_failed(compile_env):
    # when / then
    assert await read_after_a_failed_write(compile_env) == [7]


@pytest.mark.parametrize("relation", ["books", "comments"])
async def test_the_wrapper_reads_the_relation_again_after_a_creation(compile_env, relation):
    # when
    reads = await read_around_a_creation(compile_env, relation)
    # then: a query, not the prefetched list
    assert compile_env.default.statement_calls == 2
    assert not reads.cache_kept


async def test_aset_refuses_an_object_of_a_proxy_before_its_transaction(compile_env):
    # when
    error, statements = await set_with_a_proxy(compile_env)
    # then
    assert error is not None
    assert "ProxyWithOwnSave" in error
    assert statements == []


async def test_saving_one_by_one_calls_the_async_twin_of_the_model(compile_env):
    # when
    name, statements = await add_through_the_twin(compile_env)
    # then
    assert name == "TWIN"
    assert statements == ["begin", "execute", "commit"]


async def test_objects_saved_one_by_one_are_routed_by_themselves_as_in_django(compile_env):
    # when
    on_default, on_other = await add_objects_routed_by_themselves(compile_env)
    # then: the transaction is on the alias of the relation
    assert (on_default, on_other) == (["execute"], ["begin", "commit"])


async def test_a_cancelled_creation_can_leave_an_object_without_its_relation(compile_env):
    # when
    was_cancelled, statements = await cancelled_while_adding_what_was_created(compile_env)
    # then: two transactions, as in Django (the statement in flight is not in the log)
    assert was_cancelled
    assert statements == ["INSERT", "begin", "rollback"]


async def test_a_cancelled_set_is_rolled_back(compile_env):
    # when
    was_cancelled, statements = await cancelled_in_a_set(compile_env)
    # then
    assert was_cancelled
    assert statements == ["begin", "SELECT", "rollback"]
