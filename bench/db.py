"""Prepare the dedicated benchmark database (`bench_asyncopation`) with the seed dataset."""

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


def bench_env(**extra: str) -> dict[str, str]:
    base = {
        "ASYNCOPATION_DB_NAME": BENCH_DB,
        "ASYNCOPATION_DB_USER": BENCH_DB_USER,
        "PYTHONPATH": str(ROOT),
        "DJANGO_SETTINGS_MODULE": "harness.settings",
        # Persistent connections, as in production; avoids ephemeral-port exhaustion under load.
        "ASYNCOPATION_CONN_MAX_AGE": "600",
    }
    return os.environ | base | extra


def ensure_bench_db() -> None:
    """Create database + tables if needed and reset the seed dataset. Idempotent."""
    subprocess.run(
        [sys.executable, "-m", "harness.seed", "--create-database", "--create"],
        cwd=ROOT,
        env=bench_env(),
        check=True,
    )
