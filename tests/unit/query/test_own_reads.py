"""A QuerySet class that overrides a read method (#147, ADR-0023 Decision 11): its declared async version runs,
and without one the read is refused before any statement."""

import re

import pytest
from django.db import models

from asyncopation import aq, declare
from tests.support.own_reads import (
    ANSWERS,
    DUPLICATE,
    FOUND,
    FROM,
    HIDDEN,
    LOG,
    NAMES,
    NATIVE,
    OF_AN_INSTANCE,
    WITHOUT,
    BelowTheVersion,
    Bench,
    Couch,
    Echo,
    ExistsInACount,
    Hammock,
    OwnStep,
    QuietAsync,
    Room,
    Seat,
    Stool,
    SynchronousManager,
    TwoManagers,
    Unmarked,
    UnmarkedManager,
    VersionManager,
    WithVersions,
    bench,
    created_or_found,
    declared_through_a_manager,
    deferred_names,
    described_answer,
    error_of_a_deferred_field,
    error_outlives_the_call,
    expected_versions,
    fetched_after_the_key_changed,
    fetched_name,
    fetched_without_a_row,
    filled,
    forward_through_a_version,
    managed,
    of_a_declared_query,
    past_an_unmarked_version,
    patched_later,
    prefetched_by_a_deferred_key,
    ran,
    read,
    recorded,
    refreshed_from,
    refreshed_name,
    reverse_through_a_version,
    row_missing,
    saved_cradle,
    seats_of_a_room,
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
    assert described_answer(answer) == ANSWERS[name]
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


@pytest.mark.parametrize(
    ("name", "expected"), [("get", 1), ("exists", True), ("aggregate", {"n": 3})]
)
async def test_an_override_of_another_read_is_not_in_the_way(compile_env, name, expected):
    # when
    answer = await read(compile_env, WITHOUT["count"](Room), name)
    # then
    assert described_answer(answer) == expected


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


@pytest.mark.parametrize("name", ["earliest", "latest"])
async def test_an_override_of_the_step_that_sorts_is_refused(compile_env, name):
    # when / then
    with pytest.raises(NotImplementedError, match=r"OwnStep overrides _earliest\(\)"):
        await read(compile_env, OwnStep(Room), name)
    assert compile_env.default.statements == []


async def test_a_class_that_is_patched_later_is_noticed(compile_env):
    # when
    answers = await patched_later(compile_env)
    # then
    assert answers == (3, ("own", 3))


@pytest.mark.parametrize(
    ("method", "args", "kwargs"),
    [
        ("aget", (1,), {"x": 2}),
        ("aaggregate", (1,), {"x": 2}),
        ("ain_bulk", ([1],), {"field_name": "name"}),
        ("aexplain", (), {"format": "json", "analyze": True}),
        ("aearliest", ("a", "b"), {}),
        ("alatest", ("a", "b"), {}),
    ],
)
async def test_a_version_gets_the_arguments_of_the_call(method, args, kwargs):
    # when
    given = await getattr(aq(Echo(Room)), method)(*args, **kwargs)
    # then
    assert given == (args, kwargs)


async def test_contains_answers_from_the_cache_before_an_exists_of_the_class_matters(compile_env):
    # when: Django's `contains()` does not call `exists()` then
    answer = await aq(filled(WITHOUT["exists"])).acontains(Room(pk=1))
    # then
    assert answer is True


# -- managers -------------------------------------------------------------------------------------------------
async def test_a_synchronous_method_of_a_manager_class_is_left_out_as_django_s_acount_does(
    compile_env,
):
    # when
    answer = await read(compile_env, managed(SynchronousManager), "count")
    # then
    assert answer == 3


async def test_the_version_of_a_manager_goes_on_with_the_one_of_its_queryset(compile_env):
    # when
    answer = await read(compile_env, managed(VersionManager, WithVersions), "count")
    # then
    assert (answer, LOG) == (("own", ("own", 3)), ["manager acount", "queryset acount"])


@pytest.mark.parametrize("queryset_class", [models.QuerySet, WithVersions])
async def test_the_version_of_a_manager_goes_on_with_the_one_of_its_parent_class(
    compile_env, queryset_class
):
    # when
    await read(compile_env, managed(TwoManagers, queryset_class), "count")
    # then
    assert LOG[:2] == ["second manager acount", "manager acount"]


async def test_the_version_of_a_manager_reads_past_what_django_s_manager_does_not_call(compile_env):
    # when: `aq_base(self).aexists()`, with a synchronous `exists()` in the parent class
    answer = await read(compile_env, managed(ExistsInACount), "count")
    # then
    assert answer is True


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
    [lambda: Seat.aobjects.acount(), seats_of_a_room],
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


@pytest.mark.parametrize(
    ("method", "statements"), [("aget_or_create", 1), ("aupdate_or_create", 4)]
)
async def test_the_version_of_get_finds_the_object(compile_env, method, statements):
    # when
    seen = await recorded(compile_env, FOUND[method], [(1, "a")], rows((1,)))
    # then
    assert (seen.result[0].pk, seen.result[1]) == (1, False)
    assert seen.arguments == [((), {"name": "a"})]
    assert len(seen.statements) == statements


async def test_update_or_create_locks_and_updates_what_the_version_of_get_found(compile_env):
    # when
    seen = await recorded(compile_env, FOUND["aupdate_or_create"], [(1, "a")], rows((1,)))
    # then
    assert seen.statements[1][0].endswith("FOR UPDATE")
    assert seen.statements[2][0].startswith("UPDATE")
    assert seen.result[0].name == "b"


@pytest.mark.parametrize("method", list(FOUND))
async def test_a_lost_race_calls_the_version_of_get_again(compile_env, method):
    # when: another transaction created the row in between
    seen = await recorded(compile_env, FOUND[method], [], DUPLICATE, [(1, "a")], rows((1,)))
    # then
    assert (seen.result[0].pk, seen.result[1]) == (1, False)
    assert seen.arguments == [((), {"name": "a"})] * 2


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
    # when
    name = await refreshed_name(compile_env)
    # then
    assert (name, LOG) == ("loaded", ["queryset aget"])


@pytest.mark.parametrize("source", list(FROM))
async def test_a_refresh_from_a_queryset_calls_its_version(compile_env, source):
    # when
    refreshed = await refreshed_from(compile_env, source)
    # then
    assert refreshed == ("new", 1)


async def test_afetch_calls_the_version_of_the_base_manager(compile_env):
    # when
    name = await fetched_name(compile_env)
    # then
    assert (name, LOG) == ("loaded", ["queryset aget"])


async def test_afetch_passes_its_filter_to_the_version_and_the_version_to_the_port(compile_env):
    # when
    seen = await forward_through_a_version(compile_env)
    # then
    assert (seen.result.pk, len(seen.arguments)) == (2, 1)
    assert seen.statements[0][1][0] == 2


async def test_afetch_of_a_reverse_one_to_one_passes_its_filter_to_the_version(compile_env):
    # when
    seen = await reverse_through_a_version(compile_env)
    # then
    assert (seen.result.pk, len(seen.arguments)) == (2, 1)
    assert seen.statements[0][1][0] == 5


async def test_afetch_raises_the_error_of_the_version_for_a_missing_row(compile_env):
    # when
    error = await fetched_without_a_row(compile_env)
    # then: the project's own, as in Django
    assert error == ("DoesNotExist", "said by the project")


async def test_a_missing_row_is_an_error_where_nobody_asked_to_be_told(compile_env):
    # given
    compile_env.default.queue([])
    # when / then
    with pytest.raises(Room.DoesNotExist, match="Room matching query does not exist"):
        await row_missing()


async def test_afetch_of_a_deferred_field_calls_the_version_of_in_bulk_for_the_peers(compile_env):
    # when
    names = await deferred_names(compile_env, Stool)
    # then
    assert (names, LOG) == (["loaded 1", "loaded 2"], ["queryset ain_bulk"])


async def test_afetch_of_a_deferred_field_refuses_an_in_bulk_without_a_version(compile_env):
    # when / then
    with pytest.raises(
        NotImplementedError,
        match=r"^loading the deferred field 'name' runs ain_bulk\(\): Own_in_bulk overrides in_bulk",
    ):
        await deferred_names(compile_env, Couch)


@pytest.mark.parametrize("model", [Bench, Stool, Hammock], ids=["get", "get-and-version", "hidden"])
async def test_a_deferred_key_is_not_loaded_past_a_get_of_the_class(compile_env, model):
    # when / then: Django would call `get()` for each object
    with pytest.raises(NotImplementedError, match=r"^the deferred field 'next_id' has to be"):
        await prefetched_by_a_deferred_key(compile_env, model)
    assert compile_env.default.statements == []


@pytest.mark.parametrize("name", list(NATIVE))
async def test_an_unmarked_async_method_is_not_in_the_way_where_django_calls_the_other(
    compile_env, name
):
    # when
    answer = await past_an_unmarked_version(compile_env, name)
    # then
    assert answer in (1, (1, False), True)


async def test_an_unmarked_async_method_is_refused_where_it_is_called(compile_env):
    # when / then: Django would call it
    with pytest.raises(NotImplementedError, match=r"QuietAsync defines an aget\(\) that is not"):
        await aq(QuietAsync(Room)).aget(pk=1)
    assert compile_env.default.statements == []


async def test_a_declared_query_refuses_the_version_of_a_manager():
    # when / then
    with pytest.raises(NotImplementedError, match=r"ManagerWithAGet.* has a get"):
        await declared_through_a_manager()


async def test_a_declared_query_goes_past_a_patch_of_django_s_class_as_aq_does(
    compile_env, monkeypatch
):
    # given: a library that replaced `QuerySet.get`
    monkeypatch.setattr(models.QuerySet, "get", lambda self, *args, **kwargs: None)
    compile_env.default.queue([(1, "a")])
    # when
    room = await declare(WITHOUT["count"](Room).filter(pk=1)).aget()
    # then
    assert room.pk == 1


@pytest.mark.parametrize("name", list(HIDDEN))
async def test_an_unmarked_async_method_does_not_hide_a_version_behind_it(compile_env, name):
    # when / then
    with pytest.raises(
        NotImplementedError, match=r"HidesAVersion.* defines an aget\(\) that is not"
    ):
        await HIDDEN[name]()
    assert compile_env.default.statements == []


async def test_afetch_loads_the_new_key_when_it_changed_while_the_version_found_nothing(
    compile_env,
):
    # when
    fetched = await fetched_after_the_key_changed(compile_env)
    # then
    assert fetched == ("of the new key", 2)


async def test_afetch_of_a_deferred_field_raises_the_error_of_the_version(compile_env):
    # when
    message = await error_of_a_deferred_field(compile_env)
    # then
    assert message == "said by the project"


@pytest.mark.parametrize("name", ["next", "name"], ids=["relation", "deferred-field"])
async def test_the_error_of_a_version_is_in_no_reference_cycle(compile_env, name):
    # when
    outlives = await error_outlives_the_call(compile_env, name)
    # then
    assert outlives is False


async def test_a_save_refuses_a_version_of_the_exists_that_it_does_not_call(compile_env):
    # when / then
    with pytest.raises(
        NotImplementedError, match=r"declares an aexists\(\), which a save does not"
    ):
        await saved_cradle()
    assert compile_env.default.statements == []
