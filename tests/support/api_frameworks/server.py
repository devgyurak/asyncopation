"""The example behind a real uvicorn, and what the tests ask it."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Generator, Sequence
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

import httpx

from tests.support.api_frameworks import DATABASE
from tests.support.api_frameworks.database import API_KEY
from tests.support.e2e_server import ROOT, ServerIdentity, ServerProcess, start_server

# Two worker threads: each has an event loop of its own.
BOLT = ("-m", "django", "runbolt", "--no-admin", "--workers", "2")
KEY = {"Authorization": f"Bearer {API_KEY}"}
_ENV = {
    "DJANGO_SETTINGS_MODULE": "tests.support.api_frameworks.settings",
    "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "examples" / "api_frameworks")]),
}


@contextmanager
def example_server(
    log_dir: Path,
    command: Sequence[str] = (),
    health: str = "/diag/",
    settings: str = "tests.support.api_frameworks.settings",
) -> Generator[ServerProcess]:
    prepare = [sys.executable, "-m", "tests.support.api_frameworks.database"]
    subprocess.run(prepare, cwd=ROOT, env=os.environ | _ENV, check=True, timeout=60)
    server = start_server(
        DATABASE,
        log_dir,
        ServerIdentity("asyncopation-examples"),
        app="tests.support.api_frameworks.asgi:application",
        command=command,
        health=health,
        env={**_ENV, "DJANGO_SETTINGS_MODULE": settings},
    )
    try:
        yield server
    finally:
        server.stop()


def bolt_server(log_dir: Path) -> AbstractContextManager[ServerProcess]:
    settings = "tests.support.api_frameworks.bolt_settings"
    return example_server(log_dir, BOLT, "/diag", settings)


async def what_left_the_loop(http: httpx.AsyncClient, *requests: dict[str, Any]) -> dict[str, int]:
    """The thread hops the requests, all successful, added, and the connections of Django since the server
    started: a later query on an open one would not count again."""
    before = (await http.get("/diag/")).json()
    for request in requests:
        (await http.request(**request)).raise_for_status()
    after = (await http.get("/diag/")).json()
    return {
        "thread_hops": after["thread_hops"] - before["thread_hops"],
        "django_connections": after["django_connections"],
    }


def unique(name: str) -> str:
    """The database is kept and another run may use it at the same time."""
    return f"{name} {uuid.uuid4().hex}"


async def pages_until(http: httpx.AsyncClient, url: str, titles: list[str]) -> list[dict[str, Any]]:
    """The books of a cursor pagination up to the page with the last of `titles` (at most 100 pages: other
    runs add books too)."""
    books, params = [], {}
    for _ in range(100):
        page = (await http.get(url, params=params)).raise_for_status().json()
        books += page["items"]
        params = {"cursor": page["next_cursor"]}
        if set(titles) <= set(titles_of(books)) or page["next_cursor"] is None:
            break
    return books


async def add_books(http: httpx.AsyncClient, number: int, api: str = "/ninja") -> list[str]:
    """Adds books and returns their titles."""
    titles = [unique("Book") for _ in range(number)]
    for title in titles:
        book = {"title": title, "author": "Ada Lovelace"}
        (await http.post(f"{api}/books", json=book, headers=KEY)).raise_for_status()
    return titles


async def pools_after(http: httpx.AsyncClient, url: str) -> int:
    """The open pools once new connections have reached every worker, or after 200 of them."""
    pools = 0
    for _ in range(200):
        async with httpx.AsyncClient(base_url=http.base_url, timeout=10) as client:
            (await client.get(url)).raise_for_status()
            pools = (await client.get("/diag")).json()["pools"]
        if pools == 2:
            break
    return pools


def ids_of(books: list[dict[str, Any]]) -> list[int]:
    return [book["id"] for book in books]


def titles_of(books: list[dict[str, Any]]) -> list[str]:
    return [book["title"] for book in books]
