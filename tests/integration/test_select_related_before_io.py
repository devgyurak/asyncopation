"""select_related errors Django raises while the QuerySet is built (issue #12).

No module-wide `XFAIL_UNTIL_ASYNCMY` here: the error happens in `build()`, before `aq()` or any
driver, so these pass on every backend (including MySQL and MariaDB before #7); a strict xfail
would turn them red there. Invalid names are not here: Django only checks them while compiling,
after the driver opened (`test_select_related_differential.py`).
"""

from harness.catalog.models import Book
from tests.support.deprecations import DEPRECATION
from tests.support.select_related_cases import union_then_select_related


async def test_select_related_without_arguments_fails_on_its_deprecation_on_both_sides(
    differential,
):
    # given: pins Django's own behaviour (warnings are errors in this suite); it changes when
    # Django 2028 turns the deprecation into a TypeError
    build = Book.objects.select_related
    # when
    result = await differential(build)
    # then
    assert result.sync_outcome.error == DEPRECATION
    assert result.async_outcome == result.sync_outcome


async def test_select_related_after_a_union_raises_the_sync_not_supported_error(differential):
    # when
    result = await differential(union_then_select_related)
    # then
    assert result.sync_outcome.error == "django.db.utils.NotSupportedError"
    assert result.async_outcome == result.sync_outcome


async def test_select_related_after_values_raises_the_sync_type_error(differential):
    # when
    result = await differential(lambda: Book.objects.values("pk").select_related("author"))
    # then
    assert result.sync_outcome.error == "builtins.TypeError"
    assert result.async_outcome == result.sync_outcome
