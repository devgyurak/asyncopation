"""The async versions a project declares of its QuerySet and manager methods (ADR-0023 Decisions 1 to 4): which
one runs, in which order, with which arguments, and what is refused because it would be skipped."""

import pytest

from asyncopation import aq_base, async_override
from tests.support.versions import (
    ENTRIES,
    BelowTheVersion,
    BesideAnother,
    InFrontOfAnother,
    NoVersion,
    OnQuerySet,
    Unmarked,
    VersionOfItsOwn,
    query,
    ran,
)
from tests.support.writes.fake import rows

pytestmark = pytest.mark.usefixtures("related_managers")


@pytest.mark.parametrize("entry", list(ENTRIES))
async def test_the_versions_run_from_the_manager_to_the_queryset(compile_env, entry):
    # given
    call, answers, expected = ENTRIES[entry]
    # when
    seen = await ran(compile_env, call, *answers)
    # then
    assert seen.calls == expected


async def test_a_many_to_many_creation_adds_the_through_row_once(compile_env):
    # given
    call, answers, _ = ENTRIES["many-to-many"]
    # when
    seen = await ran(compile_env, call, *answers)
    # then
    assert seen.statements == [
        "INSERT relation_refusals_linked",
        "begin",
        "INSERT relation_refusals_shelf_linked",
        "commit",
    ]


@pytest.mark.parametrize(
    ("queryset_class", "message"),
    [
        (NoVersion, r"^acreate\(\): NoVersion overrides create\(\)"),
        (Unmarked, r"^acreate\(\): Unmarked defines an acreate\(\) that is not marked"),
        (
            BelowTheVersion,
            r"BelowTheVersion overrides create\(\) below the class whose acreate\(\)",
        ),
    ],
)
def test_an_override_without_a_version_is_refused_when_called(compile_env, queryset_class, message):
    # given
    wrapper = query(queryset_class)
    # when / then
    with pytest.raises(NotImplementedError, match=message):
        wrapper.acreate(name="n")


async def test_a_version_may_go_on_with_the_version_of_its_parent(compile_env):
    # when
    seen = await ran(compile_env, lambda: query(VersionOfItsOwn).acreate(name="n"), rows((1,)))
    # then
    assert seen.calls == [("own", "create", ["name"]), ("queryset", "create", ["name"])]


async def test_a_version_stands_for_the_override_it_derives_from(compile_env):
    # when
    seen = await ran(compile_env, lambda: query(BesideAnother).acreate(name="n"), rows((1,)))
    # then
    assert seen.calls == [("own", "create", ["name"])]


async def test_the_base_implementation_refuses_to_skip_a_class_that_has_no_version(compile_env):
    # when / then
    with pytest.raises(NotImplementedError, match=r"would skip the create\(\) of _AnotherOverride"):
        await query(InFrontOfAnother).acreate(name="n")


def test_aq_base_takes_a_queryset_or_a_manager():
    # when / then
    with pytest.raises(
        TypeError, match=r"aq_base\(\) takes a QuerySet or a manager, not OnQuerySet"
    ):
        aq_base(OnQuerySet())


def test_a_mark_needs_an_async_method():
    # when / then
    with pytest.raises(TypeError, match="`async def` method"):
        async_override(lambda self: None)  # ty: ignore[invalid-argument-type]


def test_a_mark_needs_a_method_asyncopation_calls():
    # given
    async def aexists(self): ...

    # when / then
    with pytest.raises(TypeError, match=r"does not know aexists\(\)"):
        async_override(aexists)
