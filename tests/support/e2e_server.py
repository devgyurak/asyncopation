"""A uvicorn process serving `harness.site.asgi:application`, with the ASGI lifespan switched on.

The ASGI app wraps Django in `LifespanApp`, so startup opens the pools and shutdown closes them.
Registry state lives in the server process; tests read it through two harness hooks:
  * `GET /diag/pool` -> `{"entries": ["default"], "server_info": true, "pool": {alias: {...}}}`
  * the process tags its database sessions with `ASYNCOPATION_APP_NAME` and, around the lifespan
    shutdown, prints one line
    `ASYNCOPATION_DIAG sessions before-close=<n> after-shutdown=<n>`
    counting its server sessions before `close()` and after `shutdown.complete`

The tag (`server_identity`): on PostgreSQL an `application_name`; on Oracle the name of the program
(`v$session.program`), which only the administrator may read; on MySQL/MariaDB, which have
none, a database user created for the one server (`e2e_<epoch>_<hex>`, granted the test database
only, dropped afterwards). The test account cannot grant privileges (no GRANT OPTION), so that user
is created through the container's root account (`ASYNCOPATION_DB_ROOT_PASSWORD`, default the
docker-compose password).
"""

from __future__ import annotations

import contextlib
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Generator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from harness.settings import VENDOR
from tests.support.mysql_env import direct_port
from tests.support.run_users import run_user_name, stale_run_users

ROOT = Path(__file__).resolve().parents[2]
DIAG_LINE = re.compile(r"ASYNCOPATION_DIAG sessions before-close=(-?\d+) after-shutdown=(-?\d+)")


@dataclass
class ServerProcess:
    url: str
    proc: subprocess.Popen[bytes]
    log_path: Path

    def stop(self, timeout: float = 15.0) -> int:
        """SIGTERM (graceful: runs the lifespan shutdown) and wait; kills the process when it does
        not exit in time. Returns the exit code."""
        if self.proc.poll() is None:
            self.proc.terminate()
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return self.proc.wait(timeout=5)

    def log(self) -> str:
        return self.log_path.read_text()

    def logged(self, *markers: str) -> bool:
        """Whether every marker appears in the server log."""
        text = self.log()
        return all(marker in text for marker in markers)

    def lacks(self, marker: str) -> bool:
        """Whether `marker` does not appear in the server log."""
        return marker not in self.log()

    def sessions_around_shutdown(self) -> tuple[int, ...]:
        """(sessions before close, sessions after shutdown) the server printed, or ()."""
        found = DIAG_LINE.search(self.log())
        assert found is not None, (
            f"no ASYNCOPATION_DIAG line in the server log:\n{self.log()[-2000:]}"
        )
        return tuple(int(g) for g in found.groups())


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def server_pythonpath() -> str:
    """The repository root first, then the caller's ``PYTHONPATH``: a ``--ds`` settings module
    that lives outside the repository (a test database of its own, for parallel sessions) is
    imported by the server too (pytest-django exports it as ``DJANGO_SETTINGS_MODULE``)."""
    return os.pathsep.join(part for part in (str(ROOT), os.environ.get("PYTHONPATH")) if part)


# --------------------------------------------------------------------------- server identity
@dataclass(frozen=True)
class ServerIdentity:
    """How a server process tags its sessions: `tag` goes to `ASYNCOPATION_APP_NAME`, `env` holds
    whatever else the process needs to log in as that tag."""

    tag: str
    env: dict[str, str] = field(default_factory=dict)


E2E_USER_PREFIX = "e2e_"
_PASSWORD = "asyncopation"


def _root_connection() -> Any:
    import MySQLdb
    from django.db import connections

    cfg = connections["default"].settings_dict
    return MySQLdb.connect(
        host=cfg["HOST"],
        port=direct_port(),
        user="root",
        password=os.environ.get("ASYNCOPATION_DB_ROOT_PASSWORD", "asyncopation"),
        autocommit=True,
    )


def new_e2e_user(now: float | None = None) -> str:
    """`e2e_<epoch seconds>_<hex>` (see `tests.support.run_users`)."""
    return run_user_name(E2E_USER_PREFIX, time.time() if now is None else now, suffix_length=10)


def stale_e2e_users(users: list[str], now: float) -> list[str]:
    """The `e2e_<epoch>_<hex>` users a killed run left behind (see `tests.support.run_users`)."""
    return stale_run_users(users, E2E_USER_PREFIX, now)


def grant_on_database_sql(db_name: str) -> str:
    """`GRANT ALL PRIVILEGES` on the database `db_name` only, to the user given as the one
    MySQLdb parameter. In a GRANT's database name `_` and `%` are wildcards and `\\` escapes them,
    so all three are escaped; a backtick is doubled inside the quoted name; and `%` is doubled
    once more because MySQLdb formats the statement with `%` when it has parameters."""
    pattern = db_name.replace("\\", "\\\\").replace("_", "\\_").replace("%", "\\%")
    quoted = "`" + pattern.replace("`", "``") + "`"
    return f"GRANT ALL PRIVILEGES ON {quoted.replace('%', '%%')}.* TO %s@'%%'"


def _drop_users(cursor: Any, users: list[str]) -> None:
    for user in users:
        cursor.execute("DROP USER IF EXISTS %s@'%%'", [user])


@contextlib.contextmanager
def server_identity(db_name: str) -> Generator[ServerIdentity]:
    """The tag of one e2e server's sessions (see the module docstring); a MySQL/MariaDB user is
    dropped on exit, whatever happened, and users that earlier runs left behind are swept first."""
    from tests.support.lifecycle.postgres import new_application_name

    if VENDOR == "postgresql":
        yield ServerIdentity(new_application_name())
        return
    if VENDOR == "oracle":
        yield ServerIdentity(new_e2e_user())  # the name only: nothing is created
        return
    user = new_e2e_user()
    try:  # from before CREATE USER: a failed GRANT must not leave the user behind for an hour
        with contextlib.closing(_root_connection()) as root:
            cursor = root.cursor()
            cursor.execute("SELECT user FROM mysql.user WHERE user LIKE %s", ["e2e\\_%"])
            _drop_users(cursor, stale_e2e_users([row[0] for row in cursor.fetchall()], time.time()))
            cursor.execute("CREATE USER %s@'%%' IDENTIFIED BY %s", [user, _PASSWORD])
            cursor.execute(grant_on_database_sql(db_name), [user])
        yield ServerIdentity(user, {"ASYNCOPATION_DB_USER": user})
    finally:
        # A fresh root connection: the one above may be gone by now (a long debugging session
        # outlives `wait_timeout`).
        with contextlib.closing(_root_connection()) as root:
            _drop_users(root.cursor(), [user])


def start_server(
    db_name: str,
    log_dir: Path,
    identity: ServerIdentity,
    *,
    lifespan: str = "on",
    timeout: float = 30.0,
    app: str = "harness.site.asgi:application",
    command: Sequence[str] = (),
    health: str = "/health/",
    env: Mapping[str, str] | None = None,
) -> ServerProcess:
    """`env` comes last: another `app` brings its own settings module and import path. `command`: the
    arguments of Python for a server other than uvicorn, which gets `--host` and `--port`."""
    port = _free_port()
    uvicorn = ("-m", "uvicorn", app, "--no-access-log", "--lifespan", lifespan)
    log_path = log_dir / f"server-{port}.log"
    server_env = (
        os.environ
        | identity.env
        | {
            "ASYNCOPATION_DB_NAME": db_name,
            "ASYNCOPATION_APP_NAME": identity.tag,
            "PYTHONPATH": server_pythonpath(),
        }
        | dict(env or {})
    )
    with log_path.open("w") as log:
        proc = subprocess.Popen(
            [sys.executable, *(command or uvicorn), "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=server_env, stdout=log, stderr=subprocess.STDOUT,
        )  # fmt: skip
    server = ServerProcess(f"http://127.0.0.1:{port}", proc, log_path)
    _wait_healthy(server, timeout, health)
    return server


def _wait_healthy(server: ServerProcess, timeout: float, health: str = "/health/") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server.proc.poll() is not None:
            raise RuntimeError(f"the server exited early:\n{server.log()}")
        try:
            if httpx.get(f"{server.url}{health}", timeout=1).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    server.proc.kill()
    server.proc.wait(timeout=5)  # reap it: no zombie, and the log is complete
    raise RuntimeError(f"the server is not healthy after {timeout}s:\n{server.log()}")


class RecordingProc:
    """A stand-in process that never exits by itself and records `kill()` and `wait()`."""

    def __init__(self) -> None:
        self.killed = False
        self.waited = False

    def poll(self) -> None:
        return None

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        self.waited = self.killed
        return -9


def unhealthy_server_outcome(log_dir: Path) -> RecordingProc:
    """`_wait_healthy` on a server that is never healthy (zero timeout): the process is killed
    and waited for before the error is raised."""
    proc = RecordingProc()
    log_path = log_dir / "unhealthy.log"
    log_path.write_text("")
    server = ServerProcess("http://127.0.0.1:1", proc, log_path)  # ty: ignore[invalid-argument-type]
    with contextlib.suppress(RuntimeError):
        _wait_healthy(server, 0.0)
    return proc


def server_with_log(log_dir: Path, text: str) -> ServerProcess:
    """A `ServerProcess` whose log holds `text` (to test the log parsing)."""
    log_path = log_dir / "server.log"
    log_path.write_text(text)
    return ServerProcess("http://127.0.0.1:1", RecordingProc(), log_path)  # ty: ignore[invalid-argument-type]
