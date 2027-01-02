"""The async versions a project declares of its QuerySet and manager methods (ADR-0023 Decisions 1 to 4): which
one runs, in which order, with which arguments, and what is refused because it would be skipped."""

import pytest

from asyncopation import aq_base, async_override
from tests.support.version_chains import (
    CHAINS,
    REFUSED,
    HardChild,
    Managed,
    SoftQuerySet,
    run_chain,
)
from tests.support.versions import (
    ENTRIES,
    WRITES,
    BelowTheVersion,
    BesideAnother,
    InFrontOfAnother,
    NoVersion,
    OnQuerySet,
    Unmarked,
    VersionOfItsOwn,
    aliases_of,
    query,
    ran,
    read_after_a_version,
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
    ("entry", "aliases"),
    [
        ("reverse-of-a-queryset-class", ["default"]),
        ("reverse-of-both", ["default", "default"]),
        ("manager-class", [None]),
    ],
)
async def test_a_related_manager_binds_the_version_to_the_alias_of_the_write(
    compile_env, entry, aliases
):
    # when / then
    assert await aliases_of(compile_env, entry) == aliases


@pytest.mark.parametrize("write", list(WRITES))
async def test_the_rows_of_an_evaluated_queryset_are_read_again_after_a_version(compile_env, write):
    # when / then
    assert await read_after_a_version(compile_env, write) == (True, [7], True)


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
    with pytest.raises(NotImplementedError, match=r"_AnotherOverride overrides create\(\)"):
        await query(InFrontOfAnother).acreate(name="n")


@pytest.mark.parametrize("name", list(CHAINS))
async def test_a_base_function_goes_on_with_the_version_of_the_next_class(compile_env, name):
    # given
    call, expected = CHAINS[name]
    # when
    seen = await run_chain(compile_env, call)
    # then
    assert seen == expected


@pytest.mark.parametrize("name", list(REFUSED))
async def test_a_base_function_that_would_leave_a_version_out_is_refused(compile_env, name):
    # given
    call, message = REFUSED[name]
    # when / then
    with pytest.raises(NotImplementedError, match=message):
        await call()
    assert compile_env.default.statements == []


def test_the_class_a_call_names_is_one_of_the_object_s():
    # when / then
    with pytest.raises(TypeError, match="behind=NoVersion is no class of a SoftQuerySet"):
        aq_base(SoftQuerySet(HardChild), behind=NoVersion)


def test_the_class_a_call_names_is_one_of_the_manager_s():
    # when / then
    with pytest.raises(TypeError, match="behind=NoVersion is no class of a "):
        aq_base(Managed.objects, behind=NoVersion)


def test_the_base_of_a_manager_has_no_adelete(compile_env):
    # when / then
    with pytest.raises(AttributeError, match=r"has no adelete\(\)"):
        aq_base(Managed.objects).adelete()  # ty: ignore[unused-coroutine]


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
    async def alist(self): ...

    # when / then
    with pytest.raises(TypeError, match=r"does not know alist\(\)"):
        async_override(alist)
