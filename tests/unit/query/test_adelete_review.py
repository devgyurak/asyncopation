"""`aq(qs).adelete()` and `Model.aobjects` after the #94 review (ADR-0013 Decisions 1 and 10, ADR-0006):
a QuerySet whose class overrides `delete()` (a soft delete) is refused with `NotImplementedError`
before any query, however it was reached; the manager-wrapper refusal is raised by the call itself,
not by awaiting it; a manager that defines `delete` keeps the blocking table on `Model.aobjects`;
and the queryset-only hint names `.all().<name>()` only for `delete` / `adelete`. No SQL, no thread
hop."""

import copy
import inspect

import pytest

from asyncopation import SyncEvaluationError, aq
from harness.catalog.models import Hub
from tests.support.aq_wrapper import related_books_manager
from tests.support.deletion.models import (
    AliasedDeleteQuerySet,
    AsyncSoftDeleteQuerySet,
    ManagerDeletable,
    Purgeable,
    SoftDeletable,
    SuperDeleteQuerySet,
    soft_delete_queryset,
)
from tests.support.deletion.scripted import missing_words
from tests.support.object_models import Plain


# --------------------------------------------------------------------------- a delete() override
@pytest.mark.parametrize(
    ("wrap", "class_name", "method"),
    [
        pytest.param(
            lambda: aq(soft_delete_queryset()),
            "SoftDeleteQuerySet",
            "overrides delete()",
            id="queryset",
        ),
        pytest.param(
            lambda: aq(soft_delete_queryset().filter(name="x")),
            "SoftDeleteQuerySet",
            "overrides delete()",
            id="filtered-queryset",
        ),
        pytest.param(
            lambda: aq(SoftDeletable.objects.filter(name="x")),
            "SoftDeleteQuerySet",
            "overrides delete()",
            id="manager-filter",
        ),
        pytest.param(
            lambda: aq(SoftDeletable.objects).all(),
            "SoftDeleteQuerySet",
            "overrides delete()",
            id="aq-all",
        ),
        pytest.param(
            lambda: SoftDeletable.aobjects.all(),
            "SoftDeleteQuerySet",
            "overrides delete()",
            id="aobjects-all",
        ),
        pytest.param(
            lambda: SoftDeletable.aobjects.filter(name="x"),
            "SoftDeleteQuerySet",
            "overrides delete()",
            id="aobjects-filter",
        ),
        pytest.param(
            lambda: aq(soft_delete_queryset(SuperDeleteQuerySet)),
            "SuperDeleteQuerySet",
            "overrides delete()",
            id="override-calling-django-s",
        ),
        pytest.param(
            lambda: aq(soft_delete_queryset(AsyncSoftDeleteQuerySet)),
            "AsyncSoftDeleteQuerySet",
            "overrides adelete()",
            id="adelete-override",
        ),
        pytest.param(
            lambda: aq(soft_delete_queryset(AliasedDeleteQuerySet)),
            "AliasedDeleteQuerySet",
            "overrides delete()",
            id="delete-aliased-to-another-django-function",
        ),
    ],
)
async def test_adelete_refuses_a_queryset_class_that_overrides_delete(
    no_sql, no_thread_hop, wrap, class_name, method
):
    # given
    wrapper = wrap()
    # when / then: never Django's cascade in place of the user's delete()
    with pytest.raises(NotImplementedError) as raised:
        await wrapper.adelete()
    assert missing_words(raised.value, (class_name, method, "#22")) == []


@pytest.mark.parametrize(
    "wrap",
    [
        pytest.param(lambda: aq(Purgeable.objects.filter(pk=1)), id="custom-queryset"),
        pytest.param(lambda: Purgeable.aobjects.filter(pk=1), id="aobjects-custom-queryset"),
        pytest.param(lambda: aq(Hub.objects.filter(name="x")), id="django-s-queryset"),
    ],
)
def test_adelete_accepts_a_queryset_class_that_keeps_django_s_deletes(no_sql, no_thread_hop, wrap):
    # given: a QuerySet subclass with its own methods but Django's delete() and adelete()
    wrapper = wrap()
    # when: called without awaiting (the refusal would raise here)
    coroutine = wrapper.adelete()
    # then: not refused; the delete is a coroutine still to be awaited
    assert inspect.iscoroutine(coroutine)
    coroutine.close()


# --------------------------------------------------------------------------- refused at call time
@pytest.mark.parametrize(
    "wrap",
    [
        pytest.param(lambda: aq(Hub.objects), id="manager"),
        pytest.param(lambda: aq(related_books_manager()), id="related-manager"),
        pytest.param(lambda: copy.copy(aq(Hub.objects)), id="copy-of-a-manager-wrapper"),
    ],
)
def test_adelete_of_a_manager_wrapper_raises_when_called_without_awaiting(
    no_sql, no_thread_hop, wrap
):
    # given
    wrapper = wrap()
    # when / then: the call itself raises (no coroutine is created)
    with pytest.raises(AttributeError, match="queryset-only"):
        wrapper.adelete()


def test_a_manager_wrapper_still_has_the_adelete_attribute(no_sql):
    # when: documented: the attribute exists on every wrapper, calling it raises
    found = hasattr(aq(Hub.objects), "adelete")
    # then
    assert found is True


# --------------------------------------------------------------------------- Model.aobjects
@pytest.mark.parametrize(
    "model",
    [
        pytest.param(ManagerDeletable, id="manager-defines-delete"),
        pytest.param(SoftDeletable, id="queryset-overrides-delete"),
    ],
)
def test_aobjects_delete_of_a_manager_that_has_delete_raises_sync_evaluation_error(
    no_sql, no_thread_hop, model
):
    # given: the manager has its own delete(), so the queryset-only check does not apply
    bound = model.aobjects
    # when / then: the blocking table refuses it
    with pytest.raises(SyncEvaluationError):
        bound.delete  # noqa: B018


@pytest.mark.parametrize("name", ["delete", "adelete"])
def test_aobjects_queryset_only_hint_suggests_all_for_delete(no_sql, name):
    # given
    bound = Plain.aobjects
    # when / then
    with pytest.raises(AttributeError) as raised:
        getattr(bound, name)
    assert missing_words(raised.value, ("queryset-only", f".all().{name}()")) == []


@pytest.mark.parametrize(
    ("model", "name"),
    [
        pytest.param(Plain, "resolve_expression", id="django-s-own"),
        # PurgeQuerySet.purge is marked queryset_only (Django's as_manager is not: a classmethod)
        pytest.param(Purgeable, "purge", id="custom-queryset-method"),
    ],
)
def test_aobjects_queryset_only_error_gives_no_all_hint_for_other_names(no_sql, model, name):
    # given
    bound = model.aobjects
    # when / then: the queryset-only refusal, without `aobjects.all().<name>()` advice
    with pytest.raises(AttributeError) as raised:
        getattr(bound, name)
    assert missing_words(raised.value, (name, "queryset-only", "keeps it off managers")) == []
    assert f"all().{name}" not in str(raised.value)
