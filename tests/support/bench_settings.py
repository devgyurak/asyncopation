"""`harness.settings` as the server of a benchmark config sees it (bench/run.py)."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

from bench.db import ROOT
from bench.run import server_env

_SCRIPT = """
import json
from harness import settings
db = settings.DATABASES["default"]
print(json.dumps({
    "conn_max_age": db["CONN_MAX_AGE"],
    "django_pool": db.get("OPTIONS", {}).get("pool"),
    "own_pool": db.get("ASYNCOPATION", {}).get("pool"),
}))
"""


def server_database(config: str, vendor: str, *, connections: int) -> dict[str, Any]:
    done = subprocess.run(
        [sys.executable, "-c", _SCRIPT],
        cwd=ROOT,
        env={**server_env(config, connections), "ASYNCOPATION_DB": vendor},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return json.loads(done.stdout)
