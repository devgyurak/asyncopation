"""Oracle's administrator without a server (tests of `harness/oracle_listener.py`), and `bench.run.main()` without one."""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import time
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import bench.run
from harness import oracle_listener, seed

PASSWORD = "secret"


class Administrator:
    """Answers the attempts to connect: `refuse` of them are refused at first, the first `broken` statements fail, and
    after `end()` everything does. With `close_fails` the connection cannot be closed."""

    def __init__(self, refuse: int = 0, broken: int = 0, close_fails: bool = False) -> None:
        self.refuse = refuse
        self.broken = broken
        self.close_fails = close_fails
        self.ended = False
        self.logins: list[dict[str, Any]] = []
        self.statements: list[str] = []
        self.closed = 0
        self.failures = 0

    def _fail_if(self, condition: bool) -> None:
        if condition:
            self.failures += 1
            raise ConnectionError("no administrator")

    def connect(self, **login: Any) -> Any:
        self.logins.append(login)
        self._fail_if(self.ended or len(self.logins) <= self.refuse)
        return SimpleNamespace(cursor=self._cursor, close=self._close)

    @contextlib.contextmanager
    def _cursor(self) -> Generator[Any]:
        broken, self.broken = self.broken > 0, self.broken - 1
        self._fail_if(self.ended or broken)
        yield SimpleNamespace(execute=self.statements.append)

    def _close(self) -> None:
        self.closed += 1
        self._fail_if(self.close_fails)

    def end(self, failures: int = 5) -> None:
        """Every further attempt fails; returns after so many of them."""
        self.ended = True
        deadline = time.monotonic() + 10
        while self.failures < failures:
            assert time.monotonic() < deadline, "the listener thread does not try any more"
            time.sleep(0.05)


@contextlib.contextmanager
def administrator(service: str = "FREEPDB1", **behaviour: Any) -> Generator[Administrator]:
    server = Administrator(**behaviour)
    default = {"NAME": f"db:1521/{service}", "PASSWORD": PASSWORD}
    known = SimpleNamespace(settings={"default": default})
    with (
        mock.patch.object(oracle_listener, "connections", known),
        mock.patch.object(oracle_listener.oracledb, "connect", server.connect),
    ):
        yield server


def listener_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name == "informed-listener"]


# ------------------------------------------------------------------ bench.run.main()
@contextlib.contextmanager
def _fails_at_its_end() -> Generator[None]:
    yield
    raise RuntimeError("the listener is not told")


def results_when_the_listener_fails(folder: Path) -> tuple[BaseException | None, list[Any]]:
    """The error of a benchmark whose listener fails at the end, and the rows of the result files it wrote."""
    error: BaseException | None = None
    with (
        mock.patch.object(sys, "argv", ["bench.run", "--skip-seed"]),
        mock.patch.object(bench.run, "RESULTS", folder),
        mock.patch.object(bench.run, "refuse_proxy"),
        mock.patch.object(bench.run, "book_pk_range", return_value=(1, 2)),
        mock.patch.object(bench.run, "main_async", mock.AsyncMock(return_value=["a row"])),
        mock.patch.object(bench.run, "listener", return_value=_fails_at_its_end()),
    ):
        try:
            bench.run.main()
        except RuntimeError as exc:
            error = exc
    return error, [json.loads(path.read_text())["results"] for path in folder.glob("load-*.json")]


# ------------------------------------------------------------------ harness.seed.create_database()
def statements_that_create_the_database(vendor: str) -> list[str]:
    connection = mock.MagicMock(vendor=vendor, settings_dict={"NAME": "bench"})
    connection.ops.quote_name = lambda name: f"<{name}>"
    with mock.patch("django.db.connection", connection):
        seed.create_database()
    cursor = connection._nodb_cursor.return_value.__enter__.return_value
    return [call.args[0] for call in cursor.execute.call_args_list]
