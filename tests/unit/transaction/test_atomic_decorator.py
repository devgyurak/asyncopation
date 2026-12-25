"""`@async_atomic` on coroutine functions (ADR-0011 Decision 1, D4): the bare and called forms,
`functools.wraps`, `TypeError` at decoration for anything else, a fresh block per call."""

import inspect
from typing import Any

import pytest

from asyncopation.connection.executor import current_executor
from asyncopation.transaction import async_atomic
from tests.support.transaction.unit_atomic import gathered_decorated_calls, kinds
from tests.support.transaction.unit_decorate import (
    NOT_A_COROUTINE_FUNCTION,
    decorate,
    recursive_decorated,
)


async def test_the_bare_decorator_runs_the_function_inside_a_block(execenv):
    # given
    async def work():
        return current_executor("default").pinned

    decorated = async_atomic(work)
    # when
    pinned = await decorated()
    # then
    assert pinned is True
    assert kinds(execenv) == ["begin", "commit"]


async def test_the_called_decorator_uses_its_alias(execenv):
    # given
    async def work():
        return current_executor("other").pinned

    decorated = async_atomic(using="other")(work)
    # when
    pinned = await decorated()
    # then
    assert pinned is True
    assert (kinds(execenv, "default"), kinds(execenv, "other")) == ([], ["begin", "commit"])


async def test_the_decorated_function_gets_its_arguments_and_returns_its_value(execenv):
    # given
    async def add(a, b=0):
        return a + b

    decorated = async_atomic(add)
    # when
    result = await decorated(1, b=2)
    # then
    assert result == 3


async def test_the_decorated_function_rolls_back_and_propagates_its_exception(execenv):
    # given
    async def work():
        raise ValueError("work failed")

    decorated = async_atomic(work)
    # when / then
    with pytest.raises(ValueError, match="work failed"):
        await decorated()
    assert kinds(execenv) == ["begin", "rollback"]


def test_the_wrapper_is_a_coroutine_function():
    # given
    async def work():
        return None

    # when
    wrapper = async_atomic(work)
    # then
    assert inspect.iscoroutinefunction(wrapper)


def test_the_wrapper_keeps_the_name_and_wraps_the_function():
    # given
    async def work():
        return None

    # when
    wrapper: Any = async_atomic(using="default")(work)
    # then
    assert (wrapper.__name__, wrapper.__wrapped__) == ("work", work)


@pytest.mark.parametrize("name", ["sync-function", "async-generator-function"])
@pytest.mark.parametrize("form", ["bare", "called"])
def test_decorating_anything_but_a_coroutine_function_raises_type_error(form, name):
    # when / then
    with pytest.raises(TypeError, match=NOT_A_COROUTINE_FUNCTION):
        decorate(form, name)


@pytest.mark.parametrize("wrapper", [classmethod, staticmethod])
def test_the_bare_decorator_over_a_method_descriptor_raises_type_error_at_decoration(wrapper):
    # given: `@async_atomic` written above `@classmethod` / `@staticmethod`
    async def work():
        return None

    descriptor = wrapper(work)
    # when / then
    with pytest.raises(TypeError, match=NOT_A_COROUTINE_FUNCTION):
        async_atomic(descriptor)


async def test_each_call_of_a_decorated_function_is_a_fresh_block(execenv):
    # given
    async def work():
        return None

    decorated = async_atomic(work)
    # when
    await decorated()
    await decorated()
    # then
    assert kinds(execenv) == ["begin", "commit", "begin", "commit"]


async def test_a_decorated_function_that_calls_itself_nests_a_savepoint(execenv):
    # given
    work = recursive_decorated()
    # when
    await work(1)
    # then
    assert kinds(execenv) == ["begin", "savepoint", "release_savepoint", "commit"]


async def test_concurrent_calls_of_one_decorated_function_use_one_connection_each(execenv):
    # when
    concurrent = await gathered_decorated_calls(execenv, 3)
    # then
    assert concurrent.errors == []
    assert concurrent.borrows == 3
    assert concurrent.kinds == {"begin": 3, "fetch_all": 3, "commit": 3}
