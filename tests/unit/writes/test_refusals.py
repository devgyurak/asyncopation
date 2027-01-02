"""What ``asave()``, ``asave_base()`` and the write methods of ``aq(qs)`` refuse (ADR-0014 Decision 2): code of
the application they would skip. Refused when called, before a coroutine exists."""

import inspect
import re

import pytest

from asyncopation import aq, asave, asave_base, async_override
from harness.catalog.models import Article
from tests.support.writes.fake import named_owner
from tests.support.writes.models import (
    BASE_MANAGER_MODELS,
    STEP_MODELS,
    STEPS,
    UNUSED_STEPS,
    ChildOfBaseManager,
    ChildOfSelecting,
    InheritsOwnSave,
    InsertedByItsManager,
    NewerSave,
    OnlyKeyAsked,
    OnlyLinkAsked,
    OwnSave,
    Plain,
    SelectingChild,
    SelectingProxy,
    UnmarkedAsave,
    custom_manager,
    custom_queryset,
)

SKIPPED_SAVES = [
    pytest.param(OwnSave, "overrides save()", id="save-override"),
    pytest.param(InheritsOwnSave, "overrides save()", id="inherited-save-override"),
    pytest.param(UnmarkedAsave, "not marked", id="unmarked-asave"),
    pytest.param(NewerSave, "below the class whose asave()", id="save-below-the-asave"),
]


CREATING = ["acreate", "aget_or_create", "aupdate_or_create"]
ARGUMENTS = {"abulk_update": ([], ["name"])}
OVERRIDDEN_IN_A_MANAGER = [
    ("aupdate", "update"),
    ("aupdate", "aupdate"),
    ("abulk_update", "bulk_update"),
    ("abulk_update", "abulk_update"),
    ("aget_or_create", "get_or_create"),
    ("aget_or_create", "aget_or_create"),
    ("aupdate_or_create", "update_or_create"),
    ("aupdate_or_create", "aupdate_or_create"),
]
OVERRIDDEN_IN_A_QUERYSET = [
    *OVERRIDDEN_IN_A_MANAGER,
    ("abulk_update", "update"),
    ("aget_or_create", "get"),
    ("aget_or_create", "create"),
    ("aupdate_or_create", "get_or_create"),
    ("aupdate_or_create", "get"),
    ("aupdate_or_create", "create"),
]


@pytest.mark.parametrize(("model", "problem"), SKIPPED_SAVES)
def test_asave_refuses_a_model_whose_own_save_would_be_skipped(model, problem):
    # when / then
    with pytest.raises(
        NotImplementedError, match=rf"^asave\(\) of a .*{re.escape(problem)}.*async_override"
    ):
        asave(model(name="n"))  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize(("model", "problem"), SKIPPED_SAVES)
def test_acreate_refuses_a_model_whose_own_save_would_be_skipped(model, problem):
    # given
    objects = aq(model._base_manager.all())
    # when / then
    with pytest.raises(NotImplementedError, match=re.escape(problem)):
        objects.acreate(name="n")  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize("model", [OwnSave, InheritsOwnSave, UnmarkedAsave, NewerSave])
def test_asave_base_refuses_a_model_whose_own_save_would_be_skipped(model):
    # when / then
    with pytest.raises(NotImplementedError, match=r"overrides save\(\)|has an asave\(\)"):
        asave_base(model(name="n"))  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize("step", STEPS)
def test_asave_refuses_a_model_that_overrides_a_step_of_save(step):
    # given
    obj = STEP_MODELS[step](name="n")
    # when / then
    with pytest.raises(NotImplementedError, match=rf"overrides {step}\(\)"):
        asave(obj)  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize("step", STEPS)
def test_asave_base_refuses_a_model_that_overrides_a_step_of_save(step):
    # given
    obj = STEP_MODELS[step](name="n")
    # when / then
    with pytest.raises(NotImplementedError, match=rf"^asave_base\(\) .*overrides {step}\(\)"):
        asave_base(obj)  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize("step", list(BASE_MANAGER_MODELS))
def test_asave_refuses_a_base_manager_whose_queryset_overrides_the_statement(step):
    # given
    obj = BASE_MANAGER_MODELS[step](name="n")
    # when / then
    with pytest.raises(NotImplementedError, match=rf"base manager, overrides {step}\(\)"):
        asave(obj)  # ty: ignore[unused-coroutine]


def test_asave_refuses_a_base_manager_that_overrides_insert_itself():
    # when / then
    with pytest.raises(NotImplementedError, match=r"InsertingManager, .*overrides _insert\(\)"):
        asave(InsertedByItsManager(name="n"))  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize("model", [SelectingProxy, SelectingChild])
def test_asave_reads_select_on_save_from_the_saved_model(model):
    # when / then
    with pytest.raises(NotImplementedError, match=r"overrides exists\(\)"):
        asave(model(name="n"))  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize("obj", [OnlyKeyAsked(pk=1), OnlyLinkAsked(name="n")], ids=["key", "link"])
def test_asave_refuses_an_exists_override_for_a_table_without_other_columns(obj):
    # when / then
    with pytest.raises(NotImplementedError, match=r"overrides exists\(\)"):
        asave(obj)  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize("model", [*UNUSED_STEPS.values(), ChildOfSelecting])
def test_asave_accepts_a_base_manager_that_overrides_what_the_save_does_not_call(model):
    # when
    call = asave(model(name="n"))
    # then
    assert inspect.iscoroutine(call)
    call.close()


def test_asave_refuses_the_base_manager_of_a_parent():
    # when / then
    with pytest.raises(NotImplementedError, match=r"BaseManagerUpdate's base manager"):
        asave(ChildOfBaseManager(name="n"))  # ty: ignore[unused-coroutine]


def test_acreate_refuses_a_model_that_overrides_a_step_of_save():
    # given
    objects = aq(STEP_MODELS["save_base"]._base_manager.all())
    # when / then
    with pytest.raises(NotImplementedError, match=r"overrides save_base\(\)"):
        objects.acreate(name="n")  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize("name", ["create", "acreate"])
def test_acreate_refuses_a_queryset_class_that_overrides_it(name):
    # given
    objects = aq(custom_queryset(name))
    # when / then
    with pytest.raises(NotImplementedError, match=rf"(overrides|defines an) {name}\(\)"):
        objects.acreate(name="n")  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize("name", ["bulk_create", "abulk_create", "_insert", "_batched_insert"])
def test_abulk_create_refuses_a_queryset_class_that_overrides_a_step_of_it(name):
    # given
    objects = aq(custom_queryset(name))
    # when / then
    with pytest.raises(NotImplementedError, match=rf"(overrides|defines an) {name}\(\)"):
        objects.abulk_create([Plain(name="n")])  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize("name", ["create", "acreate"])
def test_acreate_refuses_a_manager_that_overrides_it(name):
    # given
    objects = aq(custom_manager(name))
    # when / then
    with pytest.raises(
        NotImplementedError, match=rf"CustomManager (overrides|defines an) {name}\(\)"
    ):
        objects.acreate(name="n")  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize("name", ["bulk_create", "abulk_create"])
def test_abulk_create_refuses_a_manager_that_overrides_it(name):
    # given
    objects = aq(custom_manager(name))
    # when / then
    with pytest.raises(
        NotImplementedError, match=rf"CustomManager (overrides|defines an) {name}\(\)"
    ):
        objects.abulk_create([Plain(name="n")])  # ty: ignore[unused-coroutine]


def test_acreate_refuses_a_related_manager_whose_manager_class_overrides_it(
    compile_env, related_managers
):
    # given: Django's related manager would call it through super()
    manager = named_owner("n").with_manager
    # when / then
    with pytest.raises(NotImplementedError, match=r"overrides create\(\)"):
        aq(manager).acreate(name="n")  # ty: ignore[unused-coroutine]


# -- aupdate(), abulk_update(), aget_or_create() and aupdate_or_create() --------------------------------
@pytest.mark.parametrize("method", CREATING)
@pytest.mark.parametrize(("model", "problem"), SKIPPED_SAVES)
def test_a_method_that_creates_refuses_a_model_whose_own_save_would_be_skipped(
    method, model, problem
):
    # given
    objects = aq(model._base_manager.all())
    # when / then
    with pytest.raises(NotImplementedError, match=rf"^{method}\(\) of a .*{re.escape(problem)}"):
        getattr(objects, method)(name="n")


@pytest.mark.parametrize("method", CREATING)
def test_a_method_that_creates_refuses_a_model_that_overrides_a_step_of_save(method):
    # given
    objects = aq(STEP_MODELS["_do_insert"]._base_manager.all())
    # when / then
    with pytest.raises(NotImplementedError, match=rf"^{method}\(\).*overrides _do_insert\(\)"):
        getattr(objects, method)(name="n")


@pytest.mark.parametrize(("method", "overridden"), OVERRIDDEN_IN_A_QUERYSET)
def test_a_write_refuses_a_queryset_class_that_overrides_what_django_runs(method, overridden):
    # given
    objects = aq(custom_queryset(overridden))
    # when / then
    with pytest.raises(
        NotImplementedError, match=rf"^{method}\(\).*(overrides|defines an) {overridden}\(\)"
    ):
        getattr(objects, method)(*ARGUMENTS.get(method, ()))


@pytest.mark.parametrize(("method", "overridden"), OVERRIDDEN_IN_A_MANAGER)
def test_a_write_refuses_a_manager_that_overrides_it(method, overridden):
    # given
    objects = aq(custom_manager(overridden))
    # when / then
    with pytest.raises(
        NotImplementedError, match=rf"CustomManager (overrides|defines an) {overridden}\(\)"
    ):
        getattr(objects, method)(*ARGUMENTS.get(method, ()))


@pytest.mark.parametrize("entry", [asave, asave_base])
def test_a_save_takes_one_model_instance(entry):
    # when / then
    with pytest.raises(TypeError, match="one model instance, not a list"):
        entry([Plain(name="n")])


def test_async_override_decorates_a_coroutine_function():
    # when / then
    with pytest.raises(TypeError, match="async def"):
        async_override(Article.save)  # ty: ignore[invalid-argument-type]
