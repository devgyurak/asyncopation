"""`adelete()` is queryset-only, as `QuerySet.delete()` (ADR-0013 Decision 1): the wrapper `aq()`
makes of a Manager itself (`aq(Model.objects)`, `aq(author.books)`, and its copies) raises
`AttributeError` with a "queryset-only" hint, as `Model.objects.delete` does not exist; a
QuerySet method a custom QuerySet class (or a base) marks `queryset_only` is missing from
`Model.aobjects` the same way. No SQL, no thread hop."""

import copy

import pytest

from asyncopation import aq
from asyncopation._django.managers import is_queryset_only
from harness.catalog.models import Hub
from tests.support.aq_wrapper import related_books_manager
from tests.support.deletion.models import Purgeable, StrictPurgeable, base_manager_of_hub


@pytest.mark.parametrize(
    "wrap",
    [
        pytest.param(lambda: aq(Hub.objects), id="manager"),
        pytest.param(lambda: aq(related_books_manager()), id="related-manager"),
        pytest.param(lambda: copy.copy(aq(Hub.objects)), id="copy-of-a-manager-wrapper"),
        pytest.param(lambda: copy.deepcopy(aq(Hub.objects)), id="deepcopy-of-a-manager-wrapper"),
        pytest.param(lambda: aq(base_manager_of_hub()), id="a-base-manager-that-is-no-manager"),
    ],
)
async def test_adelete_of_a_manager_wrapper_raises_attribute_error(no_sql, no_thread_hop, wrap):
    # given
    wrapper = wrap()
    # when / then
    with pytest.raises(AttributeError, match="queryset-only"):
        await wrapper.adelete()


@pytest.mark.parametrize("model", [Purgeable, StrictPurgeable], ids=["own", "inherited"])
def test_aobjects_has_no_queryset_only_method_of_a_custom_queryset(no_sql, model):
    # given
    bound = model.aobjects
    # when / then
    with pytest.raises(AttributeError, match="queryset-only"):
        bound.purge  # noqa: B018


def test_aobjects_keeps_a_custom_queryset_method_that_is_not_queryset_only(no_sql):
    # when
    method = Purgeable.aobjects.keep
    # then
    assert callable(method)


@pytest.mark.parametrize(
    ("manager", "name", "expected"),
    [
        pytest.param(Hub.objects, "delete", True, id="delete"),
        pytest.param(Hub.objects, "adelete", True, id="adelete"),
        pytest.param(Hub.objects, "filter", False, id="filter"),
        pytest.param(Purgeable.objects, "purge", True, id="custom"),
        pytest.param(StrictPurgeable.objects, "purge", True, id="custom-inherited"),
        pytest.param(Purgeable.objects, "keep", False, id="custom-not-queryset-only"),
        pytest.param(Purgeable.objects, "missing", False, id="unknown-name"),
    ],
)
def test_is_queryset_only_follows_the_manager_s_queryset_class(manager, name, expected):
    # when
    marked = is_queryset_only(manager, name)
    # then
    assert marked is expected
