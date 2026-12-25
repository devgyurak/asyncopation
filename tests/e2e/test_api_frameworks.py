"""The example project of docs/guide/api-frameworks.md: the same API with three frameworks."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from tests.support.api_frameworks.server import (
    KEY,
    add_books,
    example_server,
    ids_of,
    pages_until,
    titles_of,
    unique,
    what_left_the_loop,
)
from tests.support.e2e_server import ServerProcess

FRAMEWORKS = ["modern", "ninja", "adrf"]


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
    new = {"title": unique("Notes"), "author": unique("Ada")}
    # when
    added = await http.post(f"/{framework}/books", json=new, headers=KEY)
    one = await http.get(f"/{framework}/books/{added.json()['id']}")
    newest = await http.get(f"/{framework}/books")
    # then
    assert (added.status_code, one.status_code, newest.status_code) == (201, 200, 200)
    assert added.json() == one.json() == {"id": added.json()["id"], **new}
    assert added.json() in newest.json()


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
    new = {"title": unique("Refused"), "author": "A"}
    # when
    refused = await http.post(f"/{framework}/books", json=new, headers=headers)
    # then
    assert refused.status_code == 401
    assert new["title"] not in titles_of((await http.get(f"/{framework}/books")).json())


@pytest.mark.parametrize("framework", FRAMEWORKS)
async def test_a_book_that_is_not_there_is_a_404(http, framework):
    # when
    missing = await http.get(f"/{framework}/books/999999999")
    # then
    assert missing.status_code == 404


@pytest.mark.parametrize(
    ("framework", "status"), [("modern", 400), ("ninja", 422), ("adrf", 400)], ids=FRAMEWORKS
)
async def test_an_incomplete_book_is_refused(http, framework, status):
    # when
    refused = await http.post(f"/{framework}/books", json={"title": "T"}, headers=KEY)
    # then
    assert refused.status_code == status


async def test_the_cursor_pages_of_django_modern_rest_hold_every_book_once(http):
    # given
    titles = await add_books(http, 41)
    # when
    books = await pages_until(http, "/modern/books/page", titles)
    # then
    assert set(titles) <= set(titles_of(books))
    assert ids_of(books) == sorted(set(ids_of(books)), reverse=True)


@pytest.mark.parametrize("cursor", ["zzz", "YWJj"], ids=["not-base64", "not-a-number"])
async def test_a_wrong_cursor_is_refused(http, cursor):
    # when
    refused = await http.get("/modern/books/page", params={"cursor": cursor})
    # then
    assert refused.status_code == 400


async def test_the_pagination_of_django_ninja_slices_and_counts(http):
    # given
    await add_books(http, 3)
    # when
    whole = (await http.get("/ninja/books/page", params={"limit": 3})).json()
    part = (await http.get("/ninja/books/page", params={"limit": 1, "offset": 1})).json()
    after = await http.get("/ninja/books/page", params={"offset": whole["count"] + 1000})
    # then
    assert (len(whole["items"]), len(part["items"])) == (3, 1)
    assert whole["count"] >= 3
    assert after.json()["items"] == []


async def test_the_viewset_of_adrf_creates_renames_and_deletes(http):
    # given
    name, other = unique("Grace"), unique("Hopper")
    # when
    added = await http.post("/adrf/authors", json={"name": name}, headers=KEY)
    url = f"/adrf/authors/{added.json()['id']}"
    renamed = await http.patch(url, json={"name": other}, headers=KEY)
    one = await http.get(url)
    deleted = await http.delete(url, headers=KEY)
    gone = await http.get(url)
    # then
    assert added.json()["name"] == name
    assert renamed.json() == one.json() == {"id": added.json()["id"], "name": other}
    assert [added.status_code, renamed.status_code, one.status_code] == [201, 200, 200]
    assert [deleted.status_code, gone.status_code] == [204, 404]


async def test_the_viewset_of_adrf_refuses_a_name_that_is_taken(http):
    # given
    author = {"name": unique("Taken")}
    await http.post("/adrf/authors", json=author, headers=KEY)
    # when
    second = await http.post("/adrf/authors", json=author, headers=KEY)
    # then
    assert (second.status_code, second.json()) == (400, {"name": ["This name is taken."]})


async def test_the_viewset_of_adrf_lists_in_pages(http):
    # given
    await http.post("/adrf/authors", json={"name": unique("Listed")}, headers=KEY)
    # when
    page = (await http.get("/adrf/authors", params={"limit": 1})).json()
    # then
    assert len(page["results"]) == 1
    assert page["count"] >= 1


@pytest.mark.parametrize("source", ["django", "aq", "aobjects"])
async def test_the_pagination_of_django_ninja_takes_every_queryset_in_a_transaction(http, source):
    # given
    await add_books(http, 2)
    # when
    page = await http.get(f"/more/ninja/{source}", params={"limit": 2})
    # then
    assert (page.status_code, len(page.json()["items"])) == (200, 2)


@pytest.mark.parametrize("url", ["/ninja/books/page", "/adrf/authors"], ids=["ninja", "adrf"])
async def test_an_offset_too_large_for_the_database_is_an_empty_page(http, url):
    # when
    page = await http.get(url, params={"offset": 10**30})
    # then
    assert page.status_code == 200


async def test_the_pagination_of_django_ninja_has_a_limit(http):
    # given
    await add_books(http, 101)
    # when
    page = await http.get("/ninja/books/page", params={"limit": 1000})
    # then
    assert len(page.json()["items"]) == 100


async def test_an_unpaginated_viewset_of_adrf_does_not_keep_its_first_rows(http):
    # given
    await http.get("/more/adrf/whole")
    name = unique("Later")
    # when
    added = await http.post("/more/adrf/whole", json={"name": name})
    # then
    assert added.json() in (await http.get("/more/adrf/whole")).json()


async def test_a_filter_backend_works_with_the_adapter_of_adrf(http):
    # given
    first = (await http.post("/more/adrf/whole", json={"name": unique("!")})).json()
    # when
    page = await http.get("/more/adrf/ordered", params={"ordering": "-id", "limit": 100})
    # then
    assert first in page.json()["results"]
    assert ids_of(page.json()["results"]) == sorted(ids_of(page.json()["results"]), reverse=True)


async def test_a_serializer_with_many_related_objects_is_refused_before_the_write(http):
    # given
    email = f"{unique('m2m').replace(' ', '')}@example.com"
    user = "/more/adrf/users/ada"
    # when
    changed = await http.patch(user, json={"email": email})
    # then
    assert changed.status_code == 500
    assert (await http.get("/more/ninja/emails/ada")).json() != email


@pytest.mark.parametrize("url", ["/modern/books", "/ninja/docs", "/adrf/books"], ids=FRAMEWORKS)
async def test_the_documentation_or_the_api_answers_a_browser(http, url):
    # when
    answer = await http.get(url, headers={"Accept": "text/html,*/*;q=0.8"})
    # then
    assert answer.status_code == 200


@pytest.mark.parametrize(
    ("framework", "hops"), [("modern", 0), ("ninja", 0), ("adrf", 3)], ids=FRAMEWORKS
)
async def test_what_leaves_the_event_loop(http, framework, hops):
    # given
    books = f"/{framework}/books"
    new = {"title": unique("T"), "author": "A"}
    known = (await http.post(books, json=new, headers=KEY)).json()["id"]
    # when
    left = await what_left_the_loop(
        http,
        {"method": "GET", "url": books},
        {"method": "GET", "url": f"{books}/{known}"},
        {"method": "POST", "url": books, "json": new, "headers": KEY},
    )
    # then: adrf runs the start of a view, the rendering and `close()` in a thread
    assert left == {"thread_hops": 3 * hops, "django_connections": 0}


@pytest.mark.parametrize(
    ("url", "hops"),
    [("/modern/books/page", 0), ("/ninja/books/page", 0), ("/adrf/authors", 3)],
    ids=FRAMEWORKS,
)
async def test_the_automatic_pages_run_on_the_event_loop(http, url, hops):
    # when
    left = await what_left_the_loop(http, {"method": "GET", "url": url})
    # then
    assert left == {"thread_hops": hops, "django_connections": 0}


async def test_the_writes_of_the_viewset_open_no_connection_of_django(http):
    # given
    name = unique("Edith")
    author = (await http.post("/adrf/authors", json={"name": name}, headers=KEY)).json()["id"]
    # when
    left = await what_left_the_loop(
        http,
        {"method": "PUT", "url": f"/adrf/authors/{author}", "json": {"name": name}, "headers": KEY},
        {"method": "DELETE", "url": f"/adrf/authors/{author}", "headers": KEY},
    )
    # then
    assert left["django_connections"] == 0
