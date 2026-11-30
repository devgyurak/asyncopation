"""ADR-0005 observers see the SQL Django compiles for a live `alist()`, on every backend."""

from functools import partial

import pytest

from harness.catalog.models import Book
from tests.support.hooks.alist import observed_live_alist


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(Book.objects.all, id="all"),
        pytest.param(partial(Book.objects.filter, published=True), id="filter"),
        pytest.param(lambda: Book.objects.select_related("author"), id="select-related"),
        pytest.param(lambda: Book.objects.order_by("pk")[2:5], id="slice"),
    ],
)
async def test_a_live_alist_is_observed_with_the_sql_django_compiles(async_env, build):
    # when
    live = await observed_live_alist(build)
    # then
    assert live.rows > 0
    assert live.observed == live.compiled
