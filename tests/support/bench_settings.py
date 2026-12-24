"""`harness.settings` as the server of a benchmark config sees it (bench/run.py)."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

from bench.db import ROOT
from bench.run import server_env
from tests.support.mysql_env import my_settings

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


def load_run(**changes: Any) -> dict[str, Any]:
    """A result of ``bench.run`` with one row; ``changes`` go to its set-up or to the row."""
    row = {
        "config": "wsgi",
        "scenario": "single",
        "status": "ok",
        "load_before": 1.0,
        "rps": 1.0,
        "p50_ms": 1.0,
        "p95_ms": 1.0,
        "p99_ms": 1.0,
        "error_rate": 0.0,
        "db_conn_peak": 1,
        "db_conn_avg": 1.0,
        "rss_peak_mb": 1.0,
    }
    meta = {
        "timestamp": "2026-12-24T00:00:00+00:00",
        "backend": "postgresql",
        "machine": "test",
        "duration": "1s",
        "vus": 1,
        "workers": 1,
        "connections_per_worker": 1,
    }
    in_meta = {key: value for key, value in changes.items() if key in meta}
    in_row = {key: value for key, value in changes.items() if key not in meta}
    return {"kind": "load", "meta": meta | in_meta, "results": [row | in_row]}


async def noio_rows(impl: str) -> Any:
    """What one operation of the ``mysqldriver.noio`` benchmark reads from its fake pool."""
    from asyncopation.drivers.mysql.settings import build_config
    from bench.driver_micro_mysql import make_noio_ops

    config = build_config("default", my_settings(), use_tz=True, time_zone="UTC")
    return await make_noio_ops(config)[impl]()
