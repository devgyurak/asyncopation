"""End-to-end scenarios over HTTP. `/aopt` cases that need writes are strict xfails."""

import pytest

from harness.seed import N_BOOKS
from tests.support.e2e_deletes import (
    account_to_delete,
    author_to_delete,
    authors_of_the_posts,
    rows_left,
)
from tests.support.transaction.live_orders import post_concurrent_orders, post_one_order

PREFIXES = [
    pytest.param("/sync", id="sync"),
    pytest.param("/core", id="core"),
    pytest.param("/aopt", id="asyncopation"),
]
CONCURRENT_ORDERS = 5


async def test_health_reports_seeded_books(http):
    # when
    response = await http.get("/health/")
    # then
    assert response.json() == {"db": "ok", "books": N_BOOKS}


@pytest.mark.parametrize("prefix", PREFIXES)
async def test_book_detail_returns_the_requested_book(http, book_pk, prefix):
    # when
    response = await http.get(f"{prefix}/book/{book_pk}/")
    # then
    assert response.status_code == 200
    assert response.json()["id"] == book_pk


async def test_ready_answers_for_the_benchmark_runner(http):
    # when
    response = await http.get("/ready/")
    # then
    assert (response.status_code, response.json()) == (200, {"ready": True})


@pytest.mark.parametrize("prefix", PREFIXES)
async def test_dashboard_aggregates_three_queries(http, readonly_db, prefix):
    # when
    response = await http.get(f"{prefix}/dashboard/")
    # then
    assert response.status_code == 200
    assert response.json() == {"author": "author-0", "books": N_BOOKS, "tag": "tag-0"}


@pytest.mark.parametrize("prefix", PREFIXES)
async def test_books_with_authors_returns_one_page(http, readonly_db, prefix):
    # given: the page as the sync ORM builds it
    expected = await http.get("/sync/books-with-authors/")
    # when
    response = await http.get(f"{prefix}/books-with-authors/")
    # then: every book with its own author
    assert response.status_code == 200
    assert len(response.json()["items"]) == 20
    assert response.json() == expected.json()


@pytest.mark.parametrize("prefix", PREFIXES)
async def test_create_order_commits_a_row(http, writable_db, book_pk, prefix):
    # given
    payload = {"book": book_pk, "quantity": 2}
    # when
    response = await http.post(f"{prefix}/orders/", json=payload)
    # then
    assert response.status_code == 201


@pytest.mark.parametrize("prefix", PREFIXES)
async def test_create_order_runs_its_commit_hook(http, writable_db, book_pk, prefix):
    # when
    status, hooked = await post_one_order(http, prefix, book_pk)
    # then
    assert status == 201
    assert hooked is True


@pytest.mark.parametrize("prefix", PREFIXES)
async def test_concurrent_orders_each_commit_and_run_their_hook(http, writable_db, book_pk, prefix):
    # when
    outcome = await post_concurrent_orders(http, prefix, book_pk, CONCURRENT_ORDERS)
    # then
    assert outcome.statuses == [201] * CONCURRENT_ORDERS
    assert outcome.hooked == [True] * CONCURRENT_ORDERS
    assert (outcome.distinct_ids, outcome.committed) == (CONCURRENT_ORDERS, CONCURRENT_ORDERS)


async def test_django_s_own_save_in_a_block_is_refused(http, writable_db, book_pk):
    # given: a quantity no other order has
    payload = {"book": book_pk, "quantity": 4711}
    # when
    response = await http.post("/aopt/orders/with-django/", json=payload)
    # then
    assert response.json() == {"error": "TransactionEscapeError", "saved": False}


# --------------------------------------------------------------------------- deletes (#22)
@pytest.mark.parametrize("block", [False, True], ids=["alone", "in-a-block"])
@pytest.mark.parametrize("prefix", PREFIXES)
async def test_deleting_an_author_deletes_its_cascade(http, writable_db, prefix, block):
    # given
    author = await author_to_delete()
    # when
    response = await http.post(f"{prefix}/authors/{author.pk}/delete/", json={"block": block})
    # then: `author.delete()`'s answer, committed
    assert response.status_code == 200
    assert (response.json()["total"], response.json()["per_model"]) == (
        author.total,
        author.per_model,
    )
    assert await rows_left(author.pk) == (False, False)


@pytest.mark.parametrize("block", [False, True], ids=["alone", "in-a-block"])
@pytest.mark.parametrize("prefix", PREFIXES)
async def test_deleting_an_account_gives_its_posts_to_the_sentinel(
    http, writable_db, prefix, block
):
    # given: `on_delete=SET(get_sentinel_account)`, which queries (ADR-0023)
    account = await account_to_delete()
    # when
    response = await http.post(f"{prefix}/accounts/{account}/delete/", json={"block": block})
    # then
    assert (response.status_code, response.json()["total"]) == (200, 1)
    assert await authors_of_the_posts() == ["deleted", "deleted"]


@pytest.mark.parametrize("prefix", PREFIXES)
async def test_a_delete_in_a_block_that_fails_is_rolled_back(http, writable_db, prefix):
    # given
    author = await author_to_delete()
    # when
    response = await http.post(
        f"{prefix}/authors/{author.pk}/delete/", json={"block": True, "fail": True}
    )
    # then
    assert response.status_code == 500
    assert await rows_left(author.pk) == (True, True)


@pytest.mark.parametrize("prefix", PREFIXES)
async def test_a_delete_calls_the_receivers(http, writable_db, prefix):
    # given
    author = await author_to_delete()
    # when
    response = await http.post(
        f"{prefix}/authors/{author.pk}/delete/", json={"receivers": True, "block": True}
    )
    # then
    assert response.json()["signals"] == ["pre_delete", "post_delete"]
    assert await rows_left(author.pk) == (False, False)
