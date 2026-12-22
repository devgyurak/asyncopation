"""The N+1 page of the harness site (issue #16): `afetch()` over the peers costs what
`prefetch_related` costs, one load per instance costs a query each."""

from harness.site.views import PAGE
from tests.support.nplus1 import aopt_page_queries, one_by_one_queries, sync_page_queries


async def test_the_afetch_page_runs_as_many_queries_as_prefetch_related(async_env):
    # when
    ours, django = await aopt_page_queries(), await sync_page_queries()
    # then: the books, then every author
    assert ours == django == (("default", 2),)


async def test_single_loads_run_one_query_per_book(async_env):
    # when
    queries = await one_by_one_queries()
    # then
    assert queries == (("default", 1 + PAGE),)
