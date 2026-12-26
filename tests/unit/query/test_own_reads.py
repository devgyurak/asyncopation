"""A QuerySet class that overrides a read method (#147, ADR-0023 Decision 11): its declared async version runs,
and without one the read is refused before any statement."""

import re

import pytest

from asyncopation import aq
from tests.support.own_reads import (
    LOG,
    NAMES,
    OF_AN_INSTANCE,
    WITHOUT,
    BelowTheVersion,
    Couch,
    OwnStep,
    Room,
    Seat,
    Stool,
    SynchronousManager,
    Unmarked,
    UnmarkedManager,
    VersionManager,
    WithVersions,
    bench,
    created_or_found,
    deferred_names,
    expected_versions,
    fetched_name,
    fetched_without_a_row,
    managed,
    of_a_declared_query,
    patched_later,
    ran,
    read,
    refreshed_name,
)
from tests.support.writes.fake import rows

pytestmark = pytest.mark.usefixtures("related_managers")


@pytest.mark.parametrize("name", NAMES)
async def test_an_override_without_a_version_is_refused_before_any_statement(compile_env, name):
    # given
    problem = f"a{name}(): Own_{name} overrides {name}(), and asyncopation does not skip it"
    # when / then
    with pytest.raises(NotImplementedError, match=f"^{re.escape(problem)}.*async_override"):
        await read(compile_env, WITHOUT[name](Room), name)
    assert compile_env.default.statements == []


@pytest.mark.parametrize("name", NAMES)
async def test_the_declared_version_runs_and_goes_on_with_the_port(compile_env, name):
    # when
    answer = await read(compile_env, WithVersions(Room), name)
    # then: also where Django's method calls another one of the class
    assert answer[0] == "own"
    assert expected_versions(name) == LOG


@pytest.mark.parametrize(
    ("name", "overridden", "message"),
    [
        ("contains", "exists", r"^acontains\(\) runs aexists\(\): Own_exists overrides exists\(\)"),
        ("earliest", "get", r"^aearliest\(\) runs aget\(\): Own_get overrides get\(\)"),
        ("latest", "get", r"^alatest\(\) runs aget\(\): Own_get overrides get\(\)"),
    ],
)
async def test_an_override_that_django_s_method_calls_is_refused(
    compile_env, name, overridden, message
):
    # when / then
    with pytest.raises(NotImplementedError, match=message):
        await read(compile_env, WITHOUT[overridden](Room), name)
    assert compile_env.default.statements == []


@pytest.mark.parametrize("name", ["get", "exists", "aggregate"])
async def test_an_override_of_another_read_is_not_in_the_way(compile_env, name):
    # when
    answer = await read(compile_env, WITHOUT["count"](Room), name)
    # then
    assert answer


@pytest.mark.parametrize(
    ("queryset_class", "message"),
    [
        (Unmarked, r"Unmarked defines an acount\(\) that is not marked"),
        (BelowTheVersion, r"BelowTheVersion overrides count\(\) below the class whose acount\(\)"),
    ],
)
async def test_a_version_that_does_not_stand_for_the_override_is_refused(
    compile_env, queryset_class, message
):
    # when / then
    with pytest.raises(NotImplementedError, match=message):
        await read(compile_env, queryset_class(Room), "count")


async def test_an_override_of_the_step_that_sorts_is_refused(compile_env):
    # when / then
    with pytest.raises(NotImplementedError, match=r"OwnStep overrides _earliest\(\)"):
        await read(compile_env, OwnStep(Room), "latest")


async def test_a_class_that_is_patched_later_is_noticed(compile_env):
    # when / then
    assert await patched_later(compile_env) == (3, ("own", 3))


# -- managers -------------------------------------------------------------------------------------------------
async def test_a_synchronous_method_of_a_manager_class_is_left_out_as_django_s_acount_does(
    compile_env,
):
    # when / then
    assert await read(compile_env, managed(SynchronousManager), "count") == 3


async def test_the_version_of_a_manager_goes_on_with_the_one_of_its_queryset(compile_env):
    # when
    answer = await read(compile_env, managed(VersionManager, WithVersions), "count")
    # then
    assert (answer, LOG) == (("own", ("own", 3)), ["manager acount", "queryset acount"])


async def test_an_unmarked_acount_of_a_manager_is_refused(compile_env):
    # when / then: Django's `manager.acount()` would run it
    with pytest.raises(
        NotImplementedError, match=r"UnmarkedManager.*defines an acount\(\) that is not marked"
    ):
        await read(compile_env, managed(UnmarkedManager), "count")


async def test_an_override_of_the_queryset_class_is_refused_through_a_manager(compile_env):
    # when / then
    with pytest.raises(NotImplementedError, match=r"Own_count overrides count\(\)"):
        await read(compile_env, managed(SynchronousManager, WITHOUT["count"]), "count")


@pytest.mark.parametrize(
    "count",
    [lambda: Seat.aobjects.acount(), lambda: aq(Room(pk=1).seats).acount()],
    ids=["aobjects", "related-manager"],
)
async def test_aobjects_and_a_related_manager_run_the_same_versions(compile_env, count):
    # when
    answer = await ran(compile_env, count, rows((3,)))
    # then
    assert (answer, LOG) == (("own", ("own", 3)), ["manager acount", "queryset acount"])


# -- what reads through these methods ---------------------------------------------------------------------------
async def test_get_or_create_calls_the_version_of_get(compile_env):
    # when
    answer = await created_or_found(compile_env, [(1, "a")])
    # then
    assert (answer[0][0], answer[1], LOG) == ("own", False, ["queryset aget"])


async def test_get_or_create_creates_when_the_version_of_get_finds_nothing(compile_env):
    # when
    obj, created = await created_or_found(compile_env, [], rows((7,)))
    # then
    assert (obj.pk, created, LOG) == (7, True, ["queryset aget"])


@pytest.mark.parametrize("queryset_class", [WITHOUT["get"], WithVersions])
async def test_a_declared_query_cannot_run_an_aget_of_the_class(compile_env, queryset_class):
    # when / then
    with pytest.raises(
        NotImplementedError, match=r"^aget\(\) of a declared query: .*call aq\(queryset\)\.aget\(\)"
    ):
        await of_a_declared_query(queryset_class, "aget")


async def test_a_declared_query_cannot_run_an_afirst_of_the_class(compile_env):
    # when / then
    with pytest.raises(NotImplementedError, match=r"^afirst\(\) of a declared query"):
        await of_a_declared_query(WITHOUT["first"], "afirst")


@pytest.mark.parametrize("name", list(OF_AN_INSTANCE))
async def test_a_get_of_the_base_manager_without_a_version_is_refused(compile_env, name):
    # given
    call, problem = OF_AN_INSTANCE[name]
    # when / then
    with pytest.raises(NotImplementedError, match=f"^{re.escape(problem)}: Own_get"):
        await call(bench(next_id=2))
    assert compile_env.default.statements == []


async def test_a_refresh_calls_the_version_of_the_base_manager(compile_env):
    # when / then
    assert (await refreshed_name(compile_env), LOG) == ("loaded", ["queryset aget"])


async def test_afetch_calls_the_version_of_the_base_manager(compile_env):
    # when / then
    assert (await fetched_name(compile_env), LOG) == ("loaded", ["queryset aget"])


async def test_afetch_raises_what_it_raises_for_a_missing_row(compile_env):
    # when / then: with the message of the port, which looked again whether the row is still asked for
    assert await fetched_without_a_row(compile_env) == (
        "DoesNotExist",
        "Stool matching query does not exist.",
    )


async def test_afetch_of_a_deferred_field_calls_the_version_of_in_bulk_for_the_peers(compile_env):
    # when / then
    assert await deferred_names(compile_env, Stool) == ["loaded 1", "loaded 2"]
    assert LOG == ["queryset ain_bulk"]


async def test_afetch_of_a_deferred_field_refuses_an_in_bulk_without_a_version(compile_env):
    # when / then
    with pytest.raises(
        NotImplementedError,
        match=r"^loading the deferred field 'name' runs ain_bulk\(\): Own_in_bulk overrides in_bulk",
    ):
        await deferred_names(compile_env, Couch)
