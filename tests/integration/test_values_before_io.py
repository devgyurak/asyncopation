"""values() / values_list() errors Django raises while the QuerySet is built (issue #13).

No module-wide `XFAIL_UNTIL_ASYNCMY` here: the error happens in `build()`, before `aq()` or any
driver, so these pass on every backend (including MySQL and MariaDB before #7); a strict xfail
would turn them red there.
"""

from functools import partial

import pytest

from harness.catalog.models import Book

DEPRECATION = "django.utils.deprecation.RemovedInDjango2028Warning"


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(
            lambda: Book.objects.values_list("title", "pages", flat=True), id="flat-two-fields"
        ),
        pytest.param(
            lambda: Book.objects.values_list("title", flat=True, named=True), id="flat-and-named"
        ),
    ],
)
async def test_alist_of_an_invalid_values_list_raises_the_sync_type_error(differential, build):
    # when
    result = await differential(build)
    # then
    assert result.sync_outcome.error == "builtins.TypeError"
    assert result.async_outcome == result.sync_outcome


async def test_values_list_flat_without_a_field_fails_on_its_deprecation_on_both_sides(
    differential,
):
    # given: pins Django's own behaviour (warnings are errors in this suite); it changes when
    # Django 2028 turns the deprecation into a TypeError
    build = partial(Book.objects.values_list, flat=True)
    # when
    result = await differential(build)
    # then
    assert result.sync_outcome.error == DEPRECATION
    assert result.async_outcome == result.sync_outcome
