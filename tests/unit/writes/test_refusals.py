"""What ``asave()``, ``asave_base()``, ``acreate()`` and ``abulk_create()`` refuse (ADR-0014 Decision 2): code
of the application they would skip. Refused when called, before a coroutine exists."""

import inspect
import re

import pytest

from asyncopation import aq, asave, asave_base, asave_override
from harness.catalog.models import Article, Book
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


@pytest.mark.parametrize(("model", "problem"), SKIPPED_SAVES)
def test_asave_refuses_a_model_whose_own_save_would_be_skipped(model, problem):
    # when / then
    with pytest.raises(
        NotImplementedError, match=rf"^asave\(\) of a .*{re.escape(problem)}.*asave_override"
    ):
        asave(model(name="n"))


@pytest.mark.parametrize(("model", "problem"), SKIPPED_SAVES)
def test_acreate_refuses_a_model_whose_own_save_would_be_skipped(model, problem):
    # given
    objects = aq(model._base_manager.all())
    # when / then
    with pytest.raises(NotImplementedError, match=re.escape(problem)):
        objects.acreate(name="n")


@pytest.mark.parametrize(("model", "problem"), SKIPPED_SAVES)
def test_asave_base_refuses_a_model_whose_own_save_would_be_skipped(model, problem):
    # when / then
    with pytest.raises(NotImplementedError, match=re.escape(problem)):
        asave_base(model(name="n"))


@pytest.mark.parametrize("step", STEPS)
def test_asave_refuses_a_model_that_overrides_a_step_of_save(step):
    # given
    obj = STEP_MODELS[step](name="n")
    # when / then
    with pytest.raises(NotImplementedError, match=rf"overrides {step}\(\)"):
        asave(obj)


@pytest.mark.parametrize("step", STEPS)
def test_asave_base_refuses_a_model_that_overrides_a_step_of_save(step):
    # given
    obj = STEP_MODELS[step](name="n")
    # when / then
    with pytest.raises(NotImplementedError, match=rf"^asave_base\(\) .*overrides {step}\(\)"):
        asave_base(obj)


@pytest.mark.parametrize("step", list(BASE_MANAGER_MODELS))
def test_asave_refuses_a_base_manager_whose_queryset_overrides_the_statement(step):
    # given
    obj = BASE_MANAGER_MODELS[step](name="n")
    # when / then
    with pytest.raises(NotImplementedError, match=rf"base manager, overrides {step}\(\)"):
        asave(obj)


def test_asave_refuses_a_base_manager_that_overrides_insert_itself():
    # when / then
    with pytest.raises(NotImplementedError, match=r"InsertingManager, .*overrides _insert\(\)"):
        asave(InsertedByItsManager(name="n"))


@pytest.mark.parametrize("model", [SelectingProxy, SelectingChild])
def test_asave_reads_select_on_save_from_the_saved_model(model):
    # when / then
    with pytest.raises(NotImplementedError, match=r"overrides exists\(\)"):
        asave(model(name="n"))


@pytest.mark.parametrize("obj", [OnlyKeyAsked(pk=1), OnlyLinkAsked(name="n")], ids=["key", "link"])
def test_asave_refuses_an_exists_override_for_a_table_without_other_columns(obj):
    # when / then
    with pytest.raises(NotImplementedError, match=r"overrides exists\(\)"):
        asave(obj)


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
        asave(ChildOfBaseManager(name="n"))


def test_acreate_refuses_a_model_that_overrides_a_step_of_save():
    # given
    objects = aq(STEP_MODELS["save_base"]._base_manager.all())
    # when / then
    with pytest.raises(NotImplementedError, match=r"overrides save_base\(\)"):
        objects.acreate(name="n")


@pytest.mark.parametrize("name", ["create", "acreate"])
def test_acreate_refuses_a_queryset_class_that_overrides_it(name):
    # given
    objects = aq(custom_queryset(name))
    # when / then
    with pytest.raises(NotImplementedError, match=rf"overrides {name}\(\)"):
        objects.acreate(name="n")


@pytest.mark.parametrize("name", ["bulk_create", "abulk_create", "_insert", "_batched_insert"])
def test_abulk_create_refuses_a_queryset_class_that_overrides_a_step_of_it(name):
    # given
    objects = aq(custom_queryset(name))
    # when / then
    with pytest.raises(NotImplementedError, match=rf"overrides {name}\(\)"):
        objects.abulk_create([Plain(name="n")])


@pytest.mark.parametrize("name", ["create", "acreate"])
def test_acreate_refuses_a_manager_that_overrides_it(name):
    # given
    objects = aq(custom_manager(name))
    # when / then
    with pytest.raises(NotImplementedError, match=rf"CustomManager.* overrides {name}\(\)"):
        objects.acreate(name="n")


@pytest.mark.parametrize("name", ["bulk_create", "abulk_create"])
def test_abulk_create_refuses_a_manager_that_overrides_it(name):
    # given
    objects = aq(custom_manager(name))
    # when / then
    with pytest.raises(NotImplementedError, match=rf"CustomManager.* overrides {name}\(\)"):
        objects.abulk_create([Plain(name="n")])


def test_acreate_refuses_a_related_manager_whose_manager_class_overrides_it(
    compile_env, related_managers
):
    # given: Django's related manager would call it through super()
    manager = named_owner("n").with_manager
    # when / then
    with pytest.raises(NotImplementedError, match=r"overrides create\(\)"):
        aq(manager).acreate(name="n")


def test_acreate_of_a_many_to_many_manager_is_not_supported():
    # given
    tags = Book(pk=1).tags
    # when / then
    with pytest.raises(NotImplementedError, match="many-to-many"):
        aq(tags).acreate(name="n")


@pytest.mark.parametrize("entry", [asave, asave_base])
def test_a_save_takes_one_model_instance(entry):
    # when / then
    with pytest.raises(TypeError, match="one model instance, not a list"):
        entry([Plain(name="n")])


def test_asave_override_decorates_a_coroutine_function():
    # when / then
    with pytest.raises(TypeError, match="async def"):
        asave_override(Article.save)  # ty: ignore[invalid-argument-type]
