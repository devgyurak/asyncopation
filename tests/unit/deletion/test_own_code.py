"""Code of the project that a deletion runs (ADR-0023 Decisions 5 to 7), on a recording driver: declared async
versions are awaited with Django's arguments, and what cannot run on the event loop says so. What the functions
and handlers collect is compared with Django's in ``test_collect_core.py``."""

import pytest
from django.core.exceptions import SynchronousOnlyOperation
from django.db.models import CASCADE, SET

from asyncopation import async_version_of
from asyncopation.drivers.base import ExecResult
from tests.support.deletion.own_code import (
    LOUD,
    REFUSED,
    VERSIONED,
    UpdatedTarget,
    ablocking,
    blocking,
    call_a_kept_collector,
    delete_first,
    row_of,
)


@pytest.mark.parametrize(
    ("name", "calls"),
    [
        ("set", ["ablocking"]),
        ("default", ["ablocking"]),
        ("default-object", ["ablocking_object"]),
        # the rows are loaded with every field
        ("handler", [("ablocking_handler", "target", [1], "default"), [[]]]),
    ],
)
async def test_the_async_version_is_awaited_in_place_of_the_function(compile_env, name, calls):
    # given
    target, _ = VERSIONED[name]
    # when
    deleted = await delete_first(compile_env, target, [row_of()], ExecResult(1), ExecResult(1))
    # then
    assert (deleted.error, deleted.calls) == (None, calls)
    assert deleted.parameters[-2][0] == 2
    assert deleted.statements[-4:-1] == ["begin", *deleted.statements[-3:-1]]


async def test_a_declared_update_of_a_related_queryset_class_runs_inside_the_delete(compile_env):
    # when
    deleted = await delete_first(compile_env, UpdatedTarget, ExecResult(1), ExecResult(1))
    # then
    assert (deleted.error, deleted.calls) == (None, [("aupdate", {"target": None})])
    assert deleted.parameters[0][:2] == (None, "set null")
    assert deleted.statements == [
        "begin",
        "UPDATE deletion_unit_updated",
        "DELETE deletion_unit_updatedtarget",
        "commit",
    ]


async def test_a_function_is_not_called_when_no_row_refers_to_the_object(compile_env):
    # given
    target, _ = VERSIONED["set"]
    # when
    deleted = await delete_first(compile_env, target, [], ExecResult(1))
    # then
    assert (deleted.error, deleted.calls) == (None, [])


@pytest.mark.parametrize("name", list(LOUD))
async def test_a_function_that_queries_raises_with_the_way_out(compile_env, name):
    # given
    target, reads, note = LOUD[name]
    # when
    deleted = await delete_first(compile_env, target, *reads)
    # then: nothing was written
    assert type(deleted.error) is SynchronousOnlyOperation
    assert note in deleted.notes
    assert "async_version_of" in deleted.notes
    assert "begin" not in deleted.statements


@pytest.mark.parametrize("name", list(REFUSED))
async def test_what_django_would_not_do_or_we_cannot_is_refused(compile_env, name):
    # given
    target, reads, message = REFUSED[name]
    # when
    deleted = await delete_first(compile_env, target, *reads, [])
    # then: nothing was written
    assert type(deleted.error) is NotImplementedError
    assert message in str(deleted.error)
    assert "begin" not in deleted.statements


async def test_a_collector_cannot_be_used_after_its_handler_returned(compile_env):
    # when / then
    with pytest.raises(RuntimeError, match="after the on_delete handler returned"):
        await call_a_kept_collector(compile_env)


@pytest.mark.parametrize(
    ("function", "message"),
    [
        (ablocking, "the synchronous function that Django calls"),
        (5, "the synchronous function that Django calls"),
        (CASCADE, "not Django's"),
        (SET(blocking), "not Django's"),
    ],
    ids=["coroutine", "no-function", "built-in-handler", "set-closure"],
)
def test_a_version_is_declared_for_a_function_of_the_project(function, message):
    # when / then
    with pytest.raises(TypeError, match=message):
        async_version_of(function)


def test_a_version_is_an_async_function():
    # when / then
    with pytest.raises(TypeError, match="`async def` function"):
        async_version_of(blocking)(lambda: 1)  # ty: ignore[invalid-argument-type]


def test_a_function_has_one_version():
    # given
    async def another() -> int:
        return 3

    # when / then
    with pytest.raises(TypeError, match="has an async version already"):
        async_version_of(blocking)(another)


def test_a_module_that_is_loaded_again_declares_its_version_again():
    # when / then
    assert async_version_of(blocking)(ablocking) is ablocking
