"""The views the load benchmark compares do the same work in every execution model (bench/run.py)."""

import pytest

from tests.support.site_queries import queries_per_variant


@pytest.mark.parametrize(
    ("path", "queries"),
    [("/book/{pk}/", 1), ("/dashboard/", 3), ("/books-with-authors/", 2)],
    ids=["single", "gather", "nplus1"],
)
async def test_a_page_runs_the_same_number_of_queries_in_every_variant(async_env, path, queries):
    # when
    counts = await queries_per_variant(path)
    # then
    assert counts == {"sync": queries, "core": queries, "aopt": queries}
