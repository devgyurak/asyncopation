"""The example behind a real uvicorn, and what the tests ask it."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from tests.support.api_frameworks.database import API_KEY
from tests.support.e2e_server import ROOT, ServerIdentity, ServerProcess, start_server

DATABASE = "test_asyncopation_examples"
KEY = {"Authorization": f"Bearer {API_KEY}"}
_ENV = {
    "DJANGO_SETTINGS_MODULE": "tests.support.api_frameworks.settings",
    "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "examples" / "api_frameworks")]),
}


@contextmanager
def example_server(log_dir: Path) -> Generator[ServerProcess]:
    prepare = [sys.executable, "-m", "tests.support.api_frameworks.database"]
    subprocess.run(prepare, cwd=ROOT, env=os.environ | _ENV, check=True, timeout=60)
    server = start_server(
        DATABASE,
        log_dir,
        ServerIdentity("asyncopation-examples"),
        app="tests.support.api_frameworks.asgi:application",
        health="/diag/",
        env=_ENV,
    )
    try:
        yield server
    finally:
        server.stop()


async def what_left_the_loop(http: httpx.AsyncClient, *requests: dict[str, Any]) -> dict[str, int]:
    """The thread hops and connections of Django that the requests, all successful, added."""
    before = (await http.get("/diag/")).json()
    for request in requests:
        (await http.request(**request)).raise_for_status()
    after = (await http.get("/diag/")).json()
    return {name: after[name] - before[name] for name in after}
