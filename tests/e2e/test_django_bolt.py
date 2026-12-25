"""The django-bolt part of docs/guide/api-frameworks.md, on bolt's own server with two workers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from tests.support.api_frameworks.server import (
    KEY,
    add_books,
    bolt_server,
    pools_after,
    titles_of,
    unique,
)
from tests.support.e2e_server import ServerProcess


@pytest.fixture(scope="module")
def bolt(tmp_path_factory) -> Iterator[ServerProcess]:
    with bolt_server(tmp_path_factory.mktemp("bolt")) as server:
        yield server


@pytest.fixture
async def http(bolt: ServerProcess) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=bolt.url, timeout=10) as client:
        yield client
        # Whatever a test asked for: no connection of Django's.
        assert (await client.get("/diag")).json()["django_connections"] == 0


async def test_a_book_is_added_and_read_back(http):
    # given
    new = {"title": unique("Bolt"), "author": unique("Ada")}
    # when
    added = await http.post("/bolt/books", json=new, headers=KEY)
    one = await http.get(f"/bolt/books/{added.json()['id']}")
    newest = await http.get("/bolt/books")
    # then
    assert (added.status_code, one.status_code, newest.status_code) == (201, 200, 200)
    assert added.json() == one.json() == {"id": added.json()["id"], **new}
    assert added.json() in newest.json()


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no-key"),
        pytest.param({"Authorization": "Bearer unknown"}, id="unknown-key"),
        pytest.param({"Authorization": "Basic unknown"}, id="other-scheme"),
    ],
)
async def test_without_a_known_key_nothing_is_added(http, headers):
    # given
    new = {"title": unique("Refused"), "author": "A"}
    # when
    refused = await http.post("/bolt/books", json=new, headers=headers)
    # then
    assert refused.status_code == 401
    assert new["title"] not in titles_of((await http.get("/bolt/books")).json())


async def test_a_book_that_is_not_there_is_a_404(http):
    # when
    missing = await http.get("/bolt/books/999999999")
    # then
    assert missing.status_code == 404


async def test_the_key_is_checked_before_the_book(http):
    # when
    refused = await http.post("/bolt/books", json={"title": "T"})
    # then
    assert refused.status_code == 401


@pytest.mark.parametrize("source", ["django", "aq", "shared", "serializer"])
async def test_the_pagination_takes_every_queryset_and_loads_what_a_serializer_reads(http, source):
    # given
    titles = await add_books(http, 2, "/bolt")
    # when
    page = await http.get(f"/more/{source}", params={"limit": 100})
    # then: the fixture checks that Django opened no connection for the authors
    assert page.status_code == 200
    assert set(titles) <= set(titles_of(page.json()["items"]))
    assert set(page.json()["items"][0]["author"]) == {"name"}


async def test_an_incomplete_book_is_refused(http):
    # when
    refused = await http.post("/bolt/books", json={"title": "T"}, headers=KEY)
    # then
    assert refused.status_code == 422


async def test_the_pagination_slices_and_counts(http):
    # given
    titles = await add_books(http, 3, "/bolt")
    # when
    whole = (await http.get("/bolt/books/page", params={"limit": 100})).json()
    part = (await http.get("/bolt/books/page", params={"limit": 1, "offset": 1})).json()
    after = (await http.get("/bolt/books/page", params={"offset": whole["total"] + 1000})).json()
    # then
    assert set(titles) <= set(titles_of(whole["items"]))
    assert set(whole["items"][0]["author"]) == {"name"}
    assert (len(part["items"]), after["items"]) == (1, [])


async def test_every_worker_has_a_pool_of_its_own(http):
    # when
    pools = await pools_after(http, "/bolt/books")
    # then
    assert pools == 2
