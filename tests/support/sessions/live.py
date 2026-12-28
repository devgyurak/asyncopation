"""One script of session calls through Django's database store and through ours (ADR-0026 Validation).

A script is a list of steps. A step names a method of the store with its arguments (``("set", "k", 1)``), which
Django's side calls as it is and ours as its ``a``-twin, or one of :data:`BESIDE`: what somebody else does to the
row meanwhile. Each side starts and ends with an empty table and records

- what each step returned or raised, and the state of the store after it;
- the rows, with their data decoded and the seconds until they expire;
- the statements by verb and table, and the messages of the ``django.security`` loggers.

Keys are random, so each is replaced by its rank: ``key-1`` is the first one the side saw.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import logging
from collections.abc import Awaitable, Callable, Generator, Iterator
from dataclasses import dataclass, field
from typing import Any
from unittest import mock

from django.contrib.sessions.backends import base
from django.contrib.sessions.backends.db import SessionStore as DjangoStore
from django.contrib.sessions.models import Session
from django.db import connections, transaction
from django.utils import timezone
from django.utils.crypto import get_random_string

from asyncopation import async_atomic
from asyncopation.testing import capture_queries
from tests.support.capture.counts import fresh_capture
from tests.support.deletion.live import statement_shape
from tests.support.seeded import in_sync

ALIAS = "default"
TAKEN = "t" * 32
FREE = "f" * 32
LATER = dt.datetime(2099, 1, 2, 3, 4, 5, tzinfo=dt.UTC)

type Step = tuple[Any, ...]


# -- what happens beside the store (Django's ORM, in a thread on our side) ------------------------------
def _rows(store: Any) -> Any:
    return Session.objects.filter(session_key=store.session_key)


def _taken() -> dict[str, Any]:
    data = DjangoStore().encode({"of": "another"})
    return {"session_key": TAKEN, "session_data": data, "expire_date": LATER}


def _take(store: Any) -> None:
    Session.objects.create(**_taken())


BESIDE: dict[str, Callable[[Any], Any]] = {
    "row expires": lambda store: _rows(store).update(
        expire_date=timezone.now() - dt.timedelta(seconds=1)
    ),
    "row is changed": lambda store: _rows(store).update(session_data="tampered:with:it"),
    "row is deleted": lambda store: _rows(store).delete() and None,
    "key is taken": _take,
}


# -- the scripts -----------------------------------------------------------------------------------
_SAVED: list[Step] = [("set", "k", "v"), ("save",)]
_REOPENED: list[Step] = [*_SAVED, ("open",)]

SCRIPTS: dict[str, list[Step]] = {
    "create": [("create",), ("get", "k")],
    "first save": _SAVED,
    "first save, forced": [("set", "k", "v"), ("save", True)],
    "second save": [*_SAVED, ("set", "k", "w"), ("save",)],
    "save of an unread session": [*_REOPENED, ("save",)],
    "read": [*_REOPENED, ("get", "k"), ("get", "missing", 7)],
    "read of an unknown key": [("open", FREE), ("get", "k"), ("set", "k", "v"), ("save",)],
    "read of a short key": [("open", "short"), ("get", "k")],
    "read of an expired row": [*_SAVED, ("row expires",), ("open",), ("get", "k")],
    "read of a changed row": [*_SAVED, ("row is changed",), ("open",), ("get", "k")],
    "save after the row is gone": [*_SAVED, ("row is deleted",), ("set", "k", "w"), ("save",)],
    "save of a taken key": [("key is taken",), ("open", TAKEN), ("save", True), ("get", "k")],
    "keys that are taken": [("key is taken",), ("draw", TAKEN, FREE), ("create",)],
    "key taken after the check": [("key is taken",), ("draw unchecked", TAKEN, FREE), ("create",)],
    "delete": [*_SAVED, ("delete",), ("exists", FREE)],
    "delete twice": [*_SAVED, ("delete",), ("delete",)],
    "delete without a key": [("delete",)],
    "delete of another key": [("key is taken",), *_SAVED, ("delete", TAKEN)],
    "exists": [("key is taken",), ("exists", TAKEN), ("exists", FREE)],
    "flush": [*_SAVED, ("flush",), ("get", "k")],
    "cycle the key": [*_REOPENED, ("cycle_key",), ("save",), ("get", "k")],
    "cycle without a key": [("set", "k", "v"), ("cycle_key",), ("get", "k")],
    "clear expired": [*_SAVED, ("row expires",), ("key is taken",), ("clear_expired",)],
    "expiry in seconds": [("set_expiry", 300), ("save",), ("get_expiry_age",)],
    "expiry at a time": [("set_expiry", LATER), ("save",), ("open",), ("get_expiry_date",)],
    "expiry with the browser": [
        ("set_expiry", 0),
        ("save",),
        ("open",),
        ("get_expire_at_browser_close",),
    ],
    "expiry taken back": [("set_expiry", 300), ("save",), ("set_expiry", None), ("save",)],
    "dictionary methods": [
        *_REOPENED,
        ("update", {"n": 1}),
        ("setdefault", "n", 2),
        ("setdefault", "m", 2),
        ("pop", "k"),
        ("pop", "k", "gone"),
        ("has_key", "k"),
        ("save",),
        ("open",),
        ("keys",),
        ("values",),
        ("items",),
    ],
    "pop of a missing key": [*_REOPENED, ("pop", "missing")],
    "test cookie": [("set_test_cookie",), ("save",), ("open",), ("test_cookie_worked",)],
}

# Methods whose synchronous name is not the asynchronous one without its `a`.
_SYNC_SPELLING: dict[str, Callable[..., Any]] = {
    "set": lambda store, key, value: store.__setitem__(key, value),
}


# -- one side ---------------------------------------------------------------------------------------
@dataclass
class Side:
    steps: list[Any] = field(default_factory=list)
    rows: list[Any] = field(default_factory=list)
    shapes: list[Any] = field(default_factory=list)
    logged: list[str] = field(default_factory=list)


class _Script:
    """The store of one side, and what is known of its keys."""

    def __init__(self, store_class: Any, side: Side) -> None:
        self.store_class, self.side = store_class, side
        self.store: Any = store_class()
        self.keys: dict[str, str] = {TAKEN: "taken", FREE: "free"}
        self.drawn: Iterator[str] = iter(())
        self.unchecked = False

    def key(self, key: str | None) -> str | None:
        return None if key is None else self.keys.setdefault(key, f"key-{len(self.keys) - 1}")

    def random(self, *args: Any) -> str:
        return next(self.drawn, None) or _RANDOM(*args)

    def prepare(self, name: str, args: tuple[Any, ...]) -> bool:
        """The steps that only set the scene: whether ``name`` was one."""
        if name == "open":
            self.store = self.store_class(*(args or (self.store.session_key,)))
        elif name in ("draw", "draw unchecked"):
            self.drawn, self.unchecked = iter(args), name == "draw unchecked"
        else:
            return False
        return True

    def note(self, step: Step, result: Any, error: BaseException | None) -> None:
        store = self.store
        kind = type(result).__name__
        if kind in ("dict_keys", "dict_values", "dict_items"):
            result = list(result)
        elif step[0] == "get_expiry_age":
            result = round(result / 10)
        self.side.steps.append(
            (
                step[0],
                kind,
                result,
                None if error is None else (type(error).__name__, str(error)),
                self.key(store.session_key),
                store.accessed,
                store.modified,
                dict(getattr(store, "_session_cache", {"not": "loaded"})),
            )
        )


_RANDOM = get_random_string


def _rows_of_the_table(script: _Script) -> list[Any]:
    now = timezone.now()
    rows = [
        (
            script.key(row.session_key),
            DjangoStore().decode(row.session_data),
            # near enough for two runs a moment apart
            "later"
            if row.expire_date == LATER
            else round((row.expire_date - now).total_seconds() / 100),
        )
        for row in Session.objects.all()
    ]
    return sorted(rows, key=lambda row: str(row[0]))


class _Log(logging.Handler):
    def __init__(self, messages: list[str]) -> None:
        super().__init__()
        self.messages = messages

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(f"{record.name}: {record.getMessage()}")


@contextlib.contextmanager
def _logged_to(messages: list[str]) -> Generator[None]:
    handler, logger = _Log(messages), logging.getLogger("django.security")
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)


def _empty() -> None:
    Session.objects.all().delete()


async def empty_table() -> None:
    await in_sync(_empty)


class _Failed:
    """The statements that failed: mysqlclient does not know their text any more when Django logs them."""

    def __init__(self) -> None:
        self.statements: list[str] = []

    def __call__(self, execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        try:
            return execute(sql, params, many, context)
        except Exception:
            self.statements.append(sql)
            raise

    def text(self, logged: str) -> str:
        return self.statements.pop(0) if logged == "None" else logged


def _drawing(script: _Script) -> Any:
    return mock.patch.object(base, "get_random_string", script.random)


def _django(name: str, in_block: bool) -> Side:
    side = Side()
    script = _Script(DjangoStore, side)
    exists = DjangoStore.exists

    def checked(store: Any, key: str) -> bool:
        return False if script.unchecked and key == TAKEN else exists(store, key)

    def run() -> None:
        for step in SCRIPTS[name]:
            method, *args = step
            if script.prepare(method, tuple(args)):
                continue
            if method in BESIDE:
                BESIDE[method](script.store)
                continue
            result, error, failed = None, None, _Failed()
            connection: Any = connections[ALIAS]
            with fresh_capture(ALIAS) as queries, connection.execute_wrapper(failed):
                try:
                    call = _SYNC_SPELLING.get(method)
                    if call is not None:
                        result = call(script.store, *args)
                    else:
                        result = getattr(script.store, method)(*args)
                except Exception as exc:
                    error = exc
            script.note(step, result, error)
            side.shapes.append([statement_shape(failed.text(query["sql"])) for query in queries])

    _empty()
    with (
        _drawing(script),
        mock.patch.object(DjangoStore, "exists", checked),
        _logged_to(side.logged),
        transaction.atomic() if in_block else contextlib.nullcontext(),
    ):
        run()
        side.rows = _rows_of_the_table(script)
    _empty()
    return side


async def _ours(name: str, in_block: bool) -> Side:
    from asyncopation.sessions.db import SessionStore

    side = Side()
    script = _Script(SessionStore, side)
    aexists = SessionStore.aexists

    async def checked(store: Any, key: str) -> bool:
        return False if script.unchecked and key == TAKEN else await aexists(store, key)

    async def beside(method: str) -> None:
        if in_block:  # another session would wait for the block's row, or not see it
            await IN_THE_BLOCK[method](script.store)
        else:
            await in_sync(lambda: BESIDE[method](script.store))

    async def run() -> None:
        for step in SCRIPTS[name]:
            method, *args = step
            if script.prepare(method, tuple(args)):
                continue
            if method in BESIDE:
                await beside(method)
                continue
            result, error = None, None
            with capture_queries(ALIAS) as queries:
                try:
                    result = await getattr(script.store, f"a{method}")(*args)
                except Exception as exc:
                    error = exc
            script.note(step, result, error)
            side.shapes.append([statement_shape(query.sql) for query in queries])

    await empty_table()
    with (
        _drawing(script),
        mock.patch.object(SessionStore, "aexists", checked),
        _logged_to(side.logged),
    ):
        if in_block:
            async with async_atomic():
                await run()
                side.rows = await _rows_in_the_block(script)
        else:
            await run()
            side.rows = await in_sync(lambda: _rows_of_the_table(script))
    await empty_table()
    return side


def _aq_rows(store: Any) -> Any:
    from asyncopation import aq

    return aq(_rows(store))


async def _take_in_the_block(store: Any) -> None:
    from asyncopation import aq

    await aq(Session.objects).acreate(**_taken())


IN_THE_BLOCK: dict[str, Callable[[Any], Awaitable[Any]]] = {
    "row expires": lambda store: _aq_rows(store).aupdate(
        expire_date=timezone.now() - dt.timedelta(seconds=1)
    ),
    "row is changed": lambda store: _aq_rows(store).aupdate(session_data="tampered:with:it"),
    "row is deleted": lambda store: _aq_rows(store).adelete(),
    "key is taken": _take_in_the_block,
}


async def _rows_in_the_block(script: _Script) -> list[Any]:
    from asyncopation import aq

    rows = await aq(Session.objects.all()).alist()
    with mock.patch.object(Session.objects, "all", return_value=rows):
        return _rows_of_the_table(script)


async def compare(name: str, *, in_block: bool = False) -> tuple[Side, Side]:
    """(ours, Django's) of the script ``name``."""
    django_s = await in_sync(lambda: _django(name, in_block))
    return await _ours(name, in_block), django_s
