"""The administrator of the Oracle container, and what it has to tell the listener (tests and benchmarks)."""

from __future__ import annotations

import threading
from collections.abc import Generator
from contextlib import contextmanager, suppress
from typing import Any

import oracledb
from django.db import connections


def admin_login() -> dict[str, str]:
    """The administrator of the container: it has the same password as the user of the tests."""
    return {"user": "system", "password": connections.settings["default"]["PASSWORD"]}


@contextmanager
def informed_listener(within: float = 30) -> Generator[None]:
    """Tell the listener the number of sessions five times a second, in a thread.

    The tests and the benchmark open many connections in a short time. The listener counts them, and hears only once a
    minute how many have ended: it then refuses new ones (ORA-12516) although the server has room. Only the root
    container can tell it. ``RuntimeError`` if it was not told ``within`` these seconds, or any more at the end."""
    address, service = connections.settings["default"]["NAME"].rsplit("/", 1)
    root: Any = None
    told, done = threading.Event(), threading.Event()
    failed: list[Exception] = []  # what the attempts since the last one that worked raised

    def tell() -> None:
        nonlocal root
        while not done.wait(0.2):
            try:
                root = root or oracledb.connect(
                    **admin_login(), dsn=f"{address}/{service.removesuffix('PDB1')}"
                )
                with root.cursor() as cursor:
                    cursor.execute("ALTER SYSTEM REGISTER")
            except Exception as exc:
                failed.append(exc)
                root = None  # the next attempt has a new connection
            else:
                failed.clear()
                told.set()

    def check(works: bool) -> None:
        if not works:
            raise RuntimeError("the listener is not told the number of sessions") from next(
                iter(failed), None
            )

    thread = threading.Thread(target=tell, name="informed-listener", daemon=True)
    thread.start()
    try:
        check(told.wait(timeout=within))
        yield
    finally:
        done.set()
        thread.join(timeout=10)
        if root is not None and not thread.is_alive():
            with suppress(Exception):  # it must not hide an error of the block
                root.close()
    check(len(failed) < 5 and not thread.is_alive())  # one second without an answer
