"""The example project of docs/guide/api-frameworks.md: the same API with three frameworks."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from tests.support.api_frameworks.server import KEY, example_server, what_left_the_loop
from tests.support.e2e_server import ServerProcess

FRAMEWORKS = ["ninja", "modern", "adrf"]


@pytest.fixture(scope="module")
def example(tmp_path_factory) -> Iterator[ServerProcess]:
    with example_server(tmp_path_factory.mktemp("examples")) as server:
        yield server


@pytest.fixture
async def http(example: ServerProcess) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=example.url, timeout=10) as client:
        yield client


@pytest.mark.parametrize("framework", FRAMEWORKS)
async def test_a_book_is_added_and_read_back(http, framework):
    # given
    new = {"title": f"Notes on {framework}", "author": "Ada Lovelace"}
    # when
    added = await http.post(f"/{framework}/books", json=new, headers=KEY)
    one = await http.get(f"/{framework}/books/{added.json()['id']}")
    newest = (await http.get(f"/{framework}/books")).json()[0]
    # then
    assert (added.status_code, one.status_code) == (201, 200)
    assert added.json() == one.json() == newest == {"id": added.json()["id"], **new}


@pytest.mark.parametrize("framework", FRAMEWORKS)
@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no-key"),
        pytest.param({"Authorization": "Bearer unknown"}, id="unknown-key"),
        pytest.param({"Authorization": "Basic unknown"}, id="other-scheme"),
    ],
)
async def test_without_a_known_key_nothing_is_added(http, framework, headers):
    # given
    new = {"title": "T", "author": "A"}
    before = (await http.get(f"/{framework}/books")).json()
    # when
    refused = await http.post(f"/{framework}/books", json=new, headers=headers)
    # then
    assert refused.status_code == 401
    assert (await http.get(f"/{framework}/books")).json() == before


@pytest.mark.parametrize("framework", FRAMEWORKS)
async def test_a_book_that_is_not_there_is_a_404(http, framework):
    # when
    missing = await http.get(f"/{framework}/books/999999999")
    # then
    assert missing.status_code == 404


@pytest.mark.parametrize(
    ("framework", "status"), [("ninja", 422), ("modern", 400), ("adrf", 400)], ids=FRAMEWORKS
)
async def test_an_incomplete_book_is_refused(http, framework, status):
    # when
    refused = await http.post(f"/{framework}/books", json={"title": "T"}, headers=KEY)
    # then
    assert refused.status_code == status


@pytest.mark.parametrize(
    ("framework", "hops"), [("ninja", 0), ("modern", 0), ("adrf", 3)], ids=FRAMEWORKS
)
async def test_what_leaves_the_event_loop(http, framework, hops):
    # given
    books = f"/{framework}/books"
    new = {"title": "T", "author": "A"}
    # when
    left = await what_left_the_loop(
        http,
        {"method": "GET", "url": books},
        {"method": "POST", "url": books, "json": new, "headers": KEY},
    )
    # then: adrf runs the start of a view, the rendering and `close()` in a thread
    assert left == {"thread_hops": 2 * hops, "django_connections": 0}
