"""The `write` scenario of the load benchmark does the same work in every execution model."""

from tests.support.site_queries import queries_per_variant


async def test_an_order_runs_the_same_number_of_queries_in_every_variant(write_env):
    # when
    counts = await queries_per_variant("/orders/", write=True)
    # then: BEGIN, SAVEPOINT, INSERT, RELEASE SAVEPOINT, COMMIT
    assert counts == {"sync": 5, "core": 5, "aopt": 5}
