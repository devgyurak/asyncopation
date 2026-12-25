"""`aadd()`, `aremove()`, `aclear()`, `aset()` and the many-to-many `acreate()` family on a recording driver
(ADR-0021): what they refuse when called, and what the comparison with Django's sync managers does not see."""

import pytest

from tests.support.relations.fake import (
    MISSING,
    OWN_METHOD,
    REFUSED,
    add_clubs_without_a_code,
    add_routed_by_the_instance,
    add_with_a_failing_receiver,
    read_around_a_write,
    remove_comments_one_by_one,
    said,
    set_from_a_wrapper,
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
