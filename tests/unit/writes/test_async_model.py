"""``AsyncModel`` without a database (ADR-0019): what its methods run, refuse and report."""

import inspect

import pytest
from django.core import checks
from django.db.models import Model

from asyncopation import AsyncModel, aq
from asyncopation.apps import check_async_models
from harness.catalog.models import Book
from tests.support.async_model import (
    CALLS,
    FUNCTIONS,
    AuditBesideSyncOnly,
    BehindMarked,
    BehindUnmarked,
    BothBelowSyncOnly,
    BothInFrontOfPlain,
    BothInOneClass,
    BothOfBoth,
    DjangoSAgain,
    InFrontOfPlain,
    InFrontOfUnmarked,
    MarkedBelowSyncOnly,
    NewerSync,
    OnlyAsync,
    OwnSync,
    Plain,
    PlainChild,
    PlainSwitchedOff,
    SwitchedOff,
    Twins,
    TwinsOfTheSameOne,
    TwinsWithAudit,
    TwoPairs,
    User,
    UserWithBoth,
    WithoutTheMixin,
    call,
    define_with_the_mixin_last,
    error_of,
    migration_text,
    reported,
    rows_of,
    saved,
    signature_of,
)
from tests.support.refresh import alias_of_the_query
from tests.support.writes.fake import count, rows, run

METHODS = ["asave", "adelete", "arefresh_from_db"]
ANSWERS = {"asave": count(1), "adelete": count(1), "arefresh_from_db": rows((1, "new"))}
STATEMENT = {"asave": "UPDATE", "adelete": "DELETE", "arefresh_from_db": "SELECT"}


@pytest.mark.parametrize("name", METHODS)
def test_a_method_has_django_s_signature(name):
    # when
    ours, django_s = getattr(AsyncModel, name), getattr(Model, name)
    # then
    assert signature_of(AsyncModel, name) == signature_of(Model, name)
    assert inspect.iscoroutinefunction(ours)
    assert getattr(ours, "alters_data", False) == getattr(django_s, "alters_data", False)


@pytest.mark.parametrize("name", METHODS)
@pytest.mark.parametrize(
    "model", [Plain, PlainChild, DjangoSAgain], ids=["model", "inherited", "django-s-again"]
)
async def test_a_method_runs_on_our_driver(compile_env, model, name):
    # given
    obj = saved(model)
    # when
    ran = await run(compile_env, call(obj, name), ANSWERS[name])
    # then
    assert ran.error is None
    assert STATEMENT[name] in " ".join(ran.statements)


@pytest.mark.parametrize("name", METHODS)
@pytest.mark.parametrize("model", [Twins, BothInOneClass, OnlyAsync, BothOfBoth])
async def test_the_model_s_own_method_runs_and_ends_in_the_mixin_s(compile_env, model, name):
    # given
    obj = saved(model)
    # when
    ran = await run(compile_env, call(obj, name), ANSWERS[name])
    # then
    assert ran.error is None
    assert [f"own {name}"] == CALLS
    assert STATEMENT[name] in " ".join(ran.statements)


@pytest.mark.parametrize("name", METHODS)
async def test_a_method_of_the_mixin_takes_a_model_that_does_not_derive_from_it(compile_env, name):
    # given
    obj = saved(WithoutTheMixin)
    # when
    ran = await run(compile_env, vars(AsyncModel)[name](obj), ANSWERS[name])
    # then
    assert ran.error is None
    assert STATEMENT[name] in " ".join(ran.statements)


@pytest.mark.parametrize("name", METHODS)
@pytest.mark.parametrize("model", [BothBelowSyncOnly, AuditBesideSyncOnly])
async def test_a_twin_does_not_pass_a_synchronous_override_behind_it(compile_env, model, name):
    # given
    obj = saved(model)
    # when
    ran = await run(compile_env, call(obj, name), ANSWERS[name])
    message = await error_of(getattr(obj, name))
    # then
    assert (ran.error, ran.statements) == ("NotImplementedError", [])
    assert f"WithOwnSync overrides {name[1:]}()" in message


@pytest.mark.parametrize("name", METHODS)
async def test_a_twin_stands_for_an_override_behind_another_mixin(compile_env, name):
    # given
    obj = saved(TwinsWithAudit)
    # when
    ran = await run(compile_env, call(obj, name), ANSWERS[name])
    # then
    assert ran.error is None
    assert [f"audit {name}"] == CALLS


@pytest.mark.parametrize("name", METHODS)
async def test_the_twins_of_two_base_classes_stand_for_their_own_overrides(compile_env, name):
    # given
    obj = saved(TwoPairs)
    # when
    ran = await run(compile_env, call(obj, name), ANSWERS[name])
    # then
    assert ran.error is None
    assert [f"second {name}", f"first {name}"] == CALLS


@pytest.mark.parametrize("name", METHODS)
async def test_two_twins_of_one_override_do_not_stand_for_another(name):
    # given
    obj = saved(TwinsOfTheSameOne)
    # when
    message = await error_of(getattr(obj, name))
    # then
    assert f"WithOwnSync overrides {name[1:]}()" in message


@pytest.mark.parametrize("name", METHODS)
async def test_a_method_that_is_switched_off_is_not_run(name):
    # given: `delete = None`
    obj = saved(SwitchedOff)
    # when
    message = await error_of(getattr(obj, name))
    # then
    assert message.startswith(f"{name}() of a SwitchedOff: ")
    assert f"overrides {name[1:]}()" in message


@pytest.mark.parametrize("name", METHODS)
@pytest.mark.parametrize("model", [SwitchedOff, PlainSwitchedOff])
async def test_a_function_refuses_a_model_whose_method_is_switched_off(model, name):
    # given
    obj = saved(model)
    # when
    message = await error_of(lambda: FUNCTIONS[name](obj))
    # then
    assert f"overrides {name[1:]}()" in message


async def test_a_marked_asave_stands_for_every_save(compile_env):
    # given
    obj = saved(MarkedBelowSyncOnly)
    # when
    ran = await run(compile_env, call(obj, "asave"), count(1))
    # then
    assert ran.error is None
    assert CALLS == ["marked"]


async def test_a_marked_asave_behind_the_mixin_runs_with_the_arguments_given(compile_env):
    # given: it accepts `using` only
    obj = saved(BehindMarked)
    # when
    ran = await run(compile_env, call(obj, "asave"), count(1))
    # then
    assert ran.error is None
    assert CALLS == ["marked"]


@pytest.mark.parametrize("model", [Twins, OnlyAsync, BehindMarked])
async def test_the_functions_run_the_model_s_own_asave(compile_env, model):
    # given
    CALLS.clear()
    # when
    ran = await run(compile_env, FUNCTIONS["asave"](saved(model)), count(1))
    # then
    assert ran.error is None
    assert len(CALLS) == 1


@pytest.mark.parametrize("model", [User, UserWithBoth])
async def test_a_user_model_saves_with_the_ported_save_of_django_s_base_class(compile_env, model):
    # given
    user = saved(model)
    user.set_password("secret")
    # when
    ran = await run(compile_env, user.asave(), count(1))
    # then: as `AbstractBaseUser.save()`
    assert (ran.error, user._password) == (None, None)


@pytest.mark.parametrize("name", METHODS)
@pytest.mark.parametrize("model", [OwnSync, NewerSync], ids=["no-twin", "below-the-twin"])
async def test_a_method_refuses_to_skip_the_model_s_synchronous_one(model, name):
    # given
    obj = saved(model)
    # when
    message = await error_of(getattr(obj, name))
    # then
    assert message.startswith(f"{name}() of a {model.__name__}: ")
    assert f"overrides {name[1:]}()" in message
    assert f"await super().{name}(" in message


@pytest.mark.parametrize("name", METHODS)
@pytest.mark.parametrize("model", [BehindUnmarked, InFrontOfUnmarked])
async def test_a_method_refuses_a_twin_behind_the_mixin_that_ends_in_django_s(model, name):
    # given
    obj = saved(model)
    # when
    message = await error_of(getattr(obj, name))
    # then
    assert message.startswith(f"{name}() of a {model.__name__}: ")
    assert "Unmarked" in message
    assert "does not derive from AsyncModel" in message


async def test_a_twin_stands_for_the_override_of_a_class_that_does_not_derive_from_the_mixin(
    compile_env,
):
    # given
    obj = saved(BothInFrontOfPlain)
    # when
    ran = await run(compile_env, call(obj, "adelete"), count(1))
    # then
    assert ran.error is None
    assert CALLS == ["own adelete"]


async def test_a_twin_in_front_that_does_not_derive_from_the_mixin_does_not_count():
    # given: its `delete()` has a twin beside it, which may not end in the mixin's
    obj = saved(InFrontOfPlain)
    # when
    message = await error_of(obj.adelete)
    # then
    assert "derive Library from AsyncModel" in message


async def test_acreate_refuses_what_asave_refuses():
    # when / then
    with pytest.raises(NotImplementedError, match=r"await super\(\).asave"):
        aq(rows_of(OwnSync)).acreate(name="n")  # ty: ignore[unused-coroutine]


@pytest.mark.parametrize("name", ["adelete", "arefresh_from_db"])
def test_a_function_takes_a_model_with_django_s_methods_again(name):
    # when
    coroutine = FUNCTIONS[name](saved(DjangoSAgain))
    coroutine.close()
    # then
    assert coroutine is not None


@pytest.mark.parametrize(
    ("model", "name"),
    [
        (OwnSync, "adelete"),
        (BehindUnmarked, "adelete"),
        (OwnSync, "arefresh_from_db"),
        (Twins, "arefresh_from_db"),
        (OnlyAsync, "arefresh_from_db"),
        (BehindUnmarked, "arefresh_from_db"),
    ],
)
def test_a_function_refuses_a_model_with_a_method_of_its_own(model, name):
    # when / then: called, not awaited
    with pytest.raises(NotImplementedError, match=rf"^{name}\(\) of a {model.__name__}"):
        FUNCTIONS[name](saved(model))


@pytest.mark.parametrize("model", [Twins, OnlyAsync])
async def test_adelete_calls_the_adelete_of_a_model_with_the_mixin(compile_env, model):
    # given
    CALLS.clear()
    # when
    ran = await run(compile_env, FUNCTIONS["adelete"](saved(model)), count(1))
    # then
    assert ran.error is None
    assert CALLS == ["own adelete"]


@pytest.mark.parametrize("name", ["adelete", "arefresh_from_db"])
async def test_a_function_does_not_take_the_mixin_for_an_override(compile_env, name):
    # when
    ran = await run(compile_env, FUNCTIONS[name](saved(Plain)), ANSWERS[name])
    # then
    assert ran.error is None


async def test_adelete_of_an_unsaved_instance_raises_as_django_s():
    # when / then
    with pytest.raises(ValueError, match="can't be deleted because its id attribute"):
        await Plain(name="n").adelete()


def test_the_mixin_after_the_model_is_refused():
    # when / then
    with pytest.raises(TypeError, match=r"Wrong: .*class Wrong\(AsyncModel, models.Model\)"):
        define_with_the_mixin_last()


def test_the_checks_name_the_models_that_are_refused():
    # when
    messages = reported()
    # then
    assert messages == [
        ("asyncopation.W001", "OwnSync"),
        ("asyncopation.W001", "BehindUnmarked"),
        ("asyncopation.W001", "NewerSync"),
        ("asyncopation.W001", "BothBelowSyncOnly"),
        ("asyncopation.W001", "AuditBesideSyncOnly"),
        ("asyncopation.W001", "InFrontOfUnmarked"),
        ("asyncopation.W001", "DjangoSTwin"),
        ("asyncopation.W002", "OwnSync"),
        ("asyncopation.W002", "OwnSync"),
        ("asyncopation.W002", "BehindUnmarked"),
        ("asyncopation.W002", "BehindUnmarked"),
        ("asyncopation.W002", "NewerSync"),
        ("asyncopation.W002", "NewerSync"),
        ("asyncopation.W002", "BothBelowSyncOnly"),
        ("asyncopation.W002", "BothBelowSyncOnly"),
        ("asyncopation.W002", "AuditBesideSyncOnly"),
        ("asyncopation.W002", "AuditBesideSyncOnly"),
        ("asyncopation.W002", "MarkedBelowSyncOnly"),
        ("asyncopation.W002", "MarkedBelowSyncOnly"),
        ("asyncopation.W002", "InFrontOfUnmarked"),
        ("asyncopation.W002", "InFrontOfUnmarked"),
        ("asyncopation.W002", "DjangoSTwin"),
        ("asyncopation.W002", "DjangoSTwin"),
    ]


def test_the_checks_are_registered():
    # when
    registered = checks.registry.registry.get_checks()
    # then
    assert check_async_models in registered


@pytest.mark.parametrize(
    ("using", "from_queryset", "alias"),
    [
        pytest.param(None, None, "default", id="the-model-s-own"),
        pytest.param("other", None, "other", id="an-alias"),
        pytest.param("other", Book.objects.all(), "other", id="an-alias-and-a-queryset"),
        pytest.param(None, Book.objects.using("other"), "other", id="the-queryset-s-alias"),
    ],
)
def test_a_refresh_reads_from_the_alias_asked_for(using, from_queryset, alias):
    # when
    read_from = alias_of_the_query(using, from_queryset)
    # then
    assert read_from == alias


def test_a_migration_names_the_public_class():
    # when
    written = migration_text()
    # then
    assert written == ("asyncopation.AsyncModel", {"import asyncopation"})


def test_the_functions_refuse_what_is_not_a_model_instance():
    # when / then
    with pytest.raises(
        TypeError, match=r"^arefresh_from_db\(\) takes one model instance, not a QuerySet"
    ):
        FUNCTIONS["arefresh_from_db"](rows_of(Plain))
