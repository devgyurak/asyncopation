"""Import `harness.settings` in a subprocess under a given environment (issue #89 proxy selection)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = """
import json
from harness import settings
db = settings.DATABASES["default"]
print(json.dumps({
    "port": db["PORT"],
    "disable_server_side_cursors": db.get("DISABLE_SERVER_SIDE_CURSORS"),
    "proxy": settings.PROXY,
    "direct_port": settings.DIRECT_PORT,
}))
"""


@dataclass(frozen=True)
class HarnessDatabase:
    """What `harness.settings` resolved, or the error it raised (`error` is then set)."""

    port: int | None = None
    disable_server_side_cursors: bool | None = None
    proxy: str | None = None
    direct_port: int | None = None
    error: str | None = None


def harness_database(**env: str) -> HarnessDatabase:
    """`harness.settings` imported with `env` on top of the current environment, where
    `ASYNCOPATION_DB_PROXY` / `ASYNCOPATION_DB` are reset unless `env` sets them."""
    base = {
        k: v for k, v in os.environ.items() if k not in {"ASYNCOPATION_DB_PROXY", "ASYNCOPATION_DB"}
    }
    done = subprocess.run(
        [sys.executable, "-c", _SCRIPT],
        cwd=_ROOT,
        env={**base, "PYTHONPATH": str(_ROOT), **env},
        capture_output=True,
        text=True,
        timeout=60,
    )
    if done.returncode != 0:
        return HarnessDatabase(error=done.stderr.strip().splitlines()[-1])
    return HarnessDatabase(**json.loads(done.stdout))
