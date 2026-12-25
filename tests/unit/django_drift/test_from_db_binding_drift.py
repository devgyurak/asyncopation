"""`_get_from_db` still returns a `functools.partial` for a `from_db()` that accepts the fetch mode
and the bare method for a deprecated override without it: `asyncopation._django.query` gives the
second kind's instances the QuerySet's mode by telling the two apart by that shape (#81)."""

import pytest
from django.db.models.query_utils import DeferredAttribute

from harness.catalog.models import Book
from tests.support.django_drift import from_db_binding_is_partial
from tests.support.legacy_models import FetchModeFromDbBook, KwargsFromDbBook, LegacyFromDbBook


@pytest.mark.parametrize(
    "model",
    [
        pytest.param(Book, id="django-from-db"),
        pytest.param(FetchModeFromDbBook, id="override-with-fetch-mode"),
        pytest.param(KwargsFromDbBook, id="override-with-kwargs"),
    ],
)
def test_django_binds_a_from_db_that_accepts_the_fetch_mode_as_a_partial(model):
    # when
    is_partial = from_db_binding_is_partial(model)
    # then
    assert is_partial is True


def test_django_binds_a_from_db_override_without_fetch_mode_unwrapped():
    # when
    is_partial = from_db_binding_is_partial(LegacyFromDbBook)
    # then
    assert is_partial is False


def test_a_deferred_attribute_still_has_no_set():
    # when: a plain model's values are written to `__dict__` (ADR-0017), past any `__set__`
    names = vars(DeferredAttribute)
    # then
    assert "__set__" not in names
