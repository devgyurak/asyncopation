"""Prepare the dedicated benchmark database (`bench_asyncopation`) with the seed dataset.

Oracle has none: the tables of the tests, in the schema of the one user, are reset and used."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCH_DB = "bench_asyncopation"
# The default account (harness/settings.py): every bench process logs in with it, so an
# `ASYNCOPATION_DB_USER` left in the shell (the e2e per-server user) never reaches the bench.
BENCH_DB_USER = "asyncopation"


def refuse_proxy() -> None:
    """Benchmarks measure the database directly; the connection counters read its port, so a
    run through a proxy (`ASYNCOPATION_DB_PROXY`, issue #89) would report wrong numbers."""
    if os.environ.get("ASYNCOPATION_DB_PROXY"):
        raise SystemExit("unset ASYNCOPATION_DB_PROXY: benchmarks connect to the database directly")


def bench_env(*, conn_max_age: int = 0, pool_size: int | None = None) -> dict[str, str]:
    """`conn_max_age` is for WSGI only: under ASGI every request has a thread of its own, so a kept
    connection is never used again and they pile up; Django's documentation says to disable them
    there. `pool_size`: the largest size of the pool (Django's on PostgreSQL and Oracle, and Asyncopation's)."""
    base = {
        "ASYNCOPATION_DB_NAME": BENCH_DB,
        "ASYNCOPATION_DB_USER": BENCH_DB_USER,
        "PYTHONPATH": str(ROOT),
        "DJANGO_SETTINGS_MODULE": "harness.settings",
        "ASYNCOPATION_CONN_MAX_AGE": str(conn_max_age),
        "ASYNCOPATION_DB_POOL": "" if pool_size is None else str(pool_size),
    }
    return os.environ | base


def ensure_bench_db() -> None:
    """Create database + tables if needed and reset the seed dataset. Idempotent."""
    subprocess.run(
        [sys.executable, "-m", "harness.seed", "--create-database", "--create"],
        cwd=ROOT,
        env=bench_env(),
        check=True,
    )
