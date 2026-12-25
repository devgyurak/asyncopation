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
        "commit": "abc",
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


def _baseline(backend: str) -> list[dict[str, Any]]:
    data = json.loads((ROOT / f"bench/baseline/{backend}.json").read_text())
    return [row for row in data["results"] if row["status"] == "ok"]


def report_rows(backend: str) -> list[str]:
    """The table rows of ``docs/benchmarks.md`` that the baseline of ``backend`` gives."""
    lines = []
    for r in _baseline(backend):
        (low, high), (fast, slow) = r["rps_range"], r["p95_ms_range"]
        lines.append(
            f"| `{r['scenario']}` | `{r['config']}` | {r['rps']:.0f} | {low:.0f}-{high:.0f} "
            f"| {r['p50_ms']:.0f} | {r['p95_ms']:.0f} | {fast:.0f}-{slow:.0f} | {r['p99_ms']:.0f} "
            f"| {r['db_conn_peak']:.0f} | {r['rss_peak_mb']:.0f} |"
        )
    return lines


def readme_cells(backend: str) -> list[str]:
    """The number columns of the README table of ``backend``, one string per scenario."""
    rows = _baseline(backend)
    scenarios = dict.fromkeys(r["scenario"] for r in rows)
    return [
        " | ".join(
            f"{r['rps']:,.0f} / {r['p95_ms']:.0f} ms" for r in rows if r["scenario"] == scenario
        )
        for scenario in scenarios
    ]


def _times(rows: list[dict[str, Any]], other: str) -> str:
    """The lowest and highest ratio of the throughput of ``asyncopation`` to that of ``other``."""
    rps = {(r["config"], r["scenario"]): r["rps"] for r in rows}
    ratios = [
        rps["asyncopation", scenario] / value
        for (config, scenario), value in rps.items()
        if config == other
    ]
    return f"{min(ratios):.1f}-{max(ratios):.1f}" if ratios else "Django has none"


def summary_row(backend: str) -> str:
    """The row of ``backend`` in the table of the report's summary."""
    rows = _baseline(backend)
    name = {"postgresql": "PostgreSQL", "mysql": "MySQL", "mariadb": "MariaDB"}[backend]
    columns = " | ".join(_times(rows, other) for other in ("asgi-core-pool", "asgi-core", "wsgi"))
    return f"| {name} | {columns} |"


def load_averages() -> str:
    """How the report quotes the load of the machine before a row, over all baselines."""
    ranges = [
        row["load_before_range"]
        for backend in ("postgresql", "mysql", "mariadb")
        for row in _baseline(backend)
    ]
    return f"between {min(low for low, _ in ranges):.0f} and {max(high for _, high in ranges):.0f}"


def missing_lines(expected: list[str], document: str) -> list[str]:
    text = (ROOT / document).read_text()
    return [line for line in expected if line not in text]


async def noio_rows(impl: str) -> Any:
    """What one operation of the ``mysqldriver.noio`` benchmark reads from its fake pool."""
    from asyncopation.drivers.mysql.settings import build_config
    from bench.driver_micro_mysql import make_noio_ops

    config = build_config("default", my_settings(), use_tz=True, time_zone="UTC")
    return await make_noio_ops(config)[impl]()
