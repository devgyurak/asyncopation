"""Process-global registry (ADR-0004 Decision 6): drivers by ``(alias, loop)``, server info by alias.

Never a contextvar and never filled at import. The registry is synchronous bookkeeping: it opens
nothing (see ``lifecycle``). Entries are keyed by the running loop, so a second loop never sees
another loop's pool.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from asyncopation.compile.server_info import ServerInfo
from asyncopation.connection.engines import Engine
from asyncopation.drivers.base import AsyncDriver, PoolStats

type Key = tuple[str, asyncio.AbstractEventLoop]

logger = logging.getLogger("asyncopation.connection")

_ZERO = PoolStats(0, 0, 0)


@dataclass(frozen=True)
class AliasConfig:
    """The configure-phase result of one alias; ``engine`` is ``None`` for an unsupported ENGINE.

    ``engine_name`` is the resolved canonical engine (the ``FACTORIES`` / ``TRAITS`` key) for a
    supported alias, and the raw ``ENGINE`` for an unsupported or refused one.
    """

    engine_name: str
    settings_dict: dict[str, Any] = field(repr=False)
    use_tz: bool
    time_zone: str
    engine: Engine | None = field(default=None, compare=False)
    factory: Callable[[], AsyncDriver] | None = field(default=None, compare=False)
    error: Exception | None = field(default=None, compare=False)
    """Why this alias could not be prepared (``configure()`` records it; the first open raises)."""


class Entry:
    """One ``(alias, loop)``. Created inside that loop, so its lock belongs to it (rule 5)."""

    __slots__ = (
        "closing",
        "driver",
        "ends_with_the_test",
        "lock",
        "opener",
        "opening",
        "real",
        "warned",
    )

    def __init__(self) -> None:
        self.driver: AsyncDriver | None = None
        self.real: AsyncDriver | None = (
            None  # the pool behind `driver`, while the alias is rolled back
        )
        self.ends_with_the_test = False  # nobody else closes that pool: rolled_back() does
        self.opening: asyncio.Task[Any] | None = None  # the task inside open(), for close()
        self.opener: weakref.ReferenceType[asyncio.Task[Any]] | None = None  # who ran open()
        self.lock = asyncio.Lock()
        self.warned = False
        self.closing = False


class _Flight:
    """In-flight statements of one ``(alias, loop)``; ``idle`` is set while the count is zero."""

    __slots__ = ("count", "idle")

    def __init__(self) -> None:
        self.count = 0
        self.idle = asyncio.Event()
        self.idle.set()


_entries: dict[Key, Entry] = {}
_server_info: dict[str, ServerInfo] = {}
_configs: dict[str, AliasConfig] = {}
_closing_loops: dict[asyncio.AbstractEventLoop, int] = {}  # overlapping close() calls count
_flights: dict[Key, _Flight] = {}
_leaked: list[Key] = []
_pins: dict[Key, weakref.WeakSet[Any]] = {}  # open pinned executors, for close()
_pins_closed: set[asyncio.AbstractEventLoop] = set()  # close_pins ran, close() not finished
testing = False
"""Whether ``asyncopation.testing.rolled_back()`` was used in this process (ADR-0025). Every query asks."""
rolled_back: set[Key] = set()
"""Where it is open."""
_ended: set[asyncio.AbstractEventLoop] = set()  # whose RollbackTestCase test is over


# -- configuration ---------------------------------------------------------------------------
def configs() -> dict[str, AliasConfig]:
    return _configs


def set_configs(new: dict[str, AliasConfig]) -> None:
    """Replace the configuration; drop the server info of every alias whose config changed."""
    for alias in list(_server_info):
        if new.get(alias) != _configs.get(alias):
            del _server_info[alias]
    _configs.clear()
    _configs.update(new)


# -- drivers ---------------------------------------------------------------------------------
def entry(alias: str, loop: asyncio.AbstractEventLoop) -> Entry | None:
    return _entries.get((alias, loop))


def entry_or_create(alias: str, loop: asyncio.AbstractEventLoop) -> Entry:
    key = (alias, loop)
    found = _entries.get(key)
    if found is None:
        found = _entries[key] = Entry()  # no await between check and set: single-threaded loop
    return found


def purge_closed_loops() -> None:
    """Drop the entries of loops that are closed (they were never ``close()``d).

    Such a pool cannot be closed from here (its loop is gone), so it is only forgotten, with an
    ERROR log, and remembered in ``take_leaked()`` for test teardown. Without this a discarded
    loop would block ``configure()`` for the rest of the process.
    """
    for loop in [loop for loop in list(_closing_loops) if loop.is_closed()]:
        del _closing_loops[loop]
    for key in [key for key in list(_flights) if key[1].is_closed()]:
        del _flights[key]
    for key in [key for key in list(_pins) if key[1].is_closed()]:
        del _pins[key]
    for loop in [loop for loop in list(_pins_closed) if loop.is_closed()]:
        _pins_closed.discard(loop)
    for key in [key for key in tuple(rolled_back) if key[1].is_closed()]:
        rolled_back.discard(key)
    for loop in [loop for loop in tuple(_ended) if loop.is_closed()]:
        _ended.discard(loop)
    for key, found in list(_entries.items()):
        if not key[1].is_closed():
            continue
        if _entries.pop(key, None) is None:
            continue  # another thread's purge got it first
        if found.driver is not None:
            _leaked.append(key)
            logger.error(
                "asyncopation: the event loop of %r was closed without asyncopation.close(); "
                "its connection pool cannot be closed any more and was dropped",
                key[0],
            )


def take_leaked() -> list[Key]:
    """Entries dropped by ``purge_closed_loops`` since the last call (test teardown)."""
    leaked = list(_leaked)
    _leaked.clear()
    return leaked


def entries() -> list[Key]:
    """Keys that hold an open driver (entries of closed loops are purged first)."""
    purge_closed_loops()
    return [key for key, found in list(_entries.items()) if found.driver is not None]


def is_empty() -> bool:
    """No open driver in any loop (server info and configuration are not drivers)."""
    return not entries()


def is_idle() -> bool:
    """No open driver and no open in progress (``configure()`` may replace the configuration)."""
    purge_closed_loops()
    return all(
        found.driver is None and not found.lock.locked() for found in list(_entries.values())
    )


def pool_stats(alias: str, loop: asyncio.AbstractEventLoop | None = None) -> PoolStats:
    """Read-only pool counters of ``(alias, loop)`` (the running loop by default); zeros if none."""
    found = _entries.get((alias, loop or asyncio.get_running_loop()))
    driver = found.driver if found is not None else None
    stats = getattr(driver, "pool_stats", None)
    return stats() if stats is not None else _ZERO


# -- a driver in front of another one (asyncopation.testing, ADR-0025) ---------------------------
def put_in_front(alias: str, loop: asyncio.AbstractEventLoop, driver: AsyncDriver) -> None:
    """Give out ``driver`` instead of the open pool of ``(alias, loop)``, which ``close()`` then leaves alone."""
    global testing
    testing = True
    found = _entries[alias, loop]
    found.real, found.driver = found.driver, driver
    rolled_back.add((alias, loop))


def take_away(alias: str, loop: asyncio.AbstractEventLoop) -> Entry:
    """Give out the pool again. What is still in flight cannot reach it: a stream that was not read to its end, for
    example. ``close()`` and the next ``rolled_back()`` do not wait for it."""
    found = _entries[alias, loop]
    found.driver, found.real = found.real, None
    found.ends_with_the_test = False
    rolled_back.discard((alias, loop))
    flight = _flights.pop((alias, loop), None)
    if flight is not None:
        flight.idle.set()  # for a close() that waits
    # A block that is still open: in a generator that nobody finished, for example.
    for pin in list(_pins.pop((alias, loop), ())):
        pin.retire()
    return found


class _Test:
    """A test of ``RollbackTestCase``, or its class. Its Context has it, and so has what the test leaves for later: a
    callback of a future that is done after the test, for example."""

    __slots__ = ("over", "running")

    def __init__(self) -> None:
        self.running = False  # its transaction is open, or about to be
        self.over = False


_test: ContextVar[_Test | None] = ContextVar("asyncopation_test", default=None)


@contextmanager
def around_a_test() -> Generator[_Test]:
    """A query in this block, and one of what begins in it, raises unless ``running`` is set: it would commit."""
    global testing
    testing = True
    before, test = _test.get(), _Test()
    _test.set(test)
    try:
        yield test
    finally:
        test.running, test.over = False, True
        _test.set(before)  # no token: a runner may leave the class in another Context


def is_of_this_test(task: asyncio.Task[Any]) -> bool:
    """Whether ``task`` began in the test of the caller."""
    return task.get_context().get(_test) is _test.get()


def end_test(loop: asyncio.AbstractEventLoop) -> None:
    """No pool is opened in ``loop`` any more: a query after the rollback would commit."""
    _ended.add(loop)


def after_test(loop: asyncio.AbstractEventLoop) -> None:
    """The runner has gone on. ``loop`` is closed by now, unless the runner itself runs in it."""
    _ended.discard(loop)


def is_after_its_test(loop: asyncio.AbstractEventLoop) -> bool:
    """Whether the caller is something that a test left behind."""
    test = _test.get()
    return loop in _ended or (test is not None and test.over)


def is_before_its_test() -> bool:
    """Whether the caller is a synchronous hook such as ``setUp()``, which has no transaction."""
    test = _test.get()
    return test is not None and not test.running and not test.over


def is_given_out(alias: str, loop: asyncio.AbstractEventLoop) -> bool:
    """Whether a query may have the open driver of ``(alias, loop)`` without a further question."""
    if not rolled_back:
        return not is_after_its_test(loop) and not is_before_its_test()
    test = _test.get()
    return (alias, loop) in rolled_back and (test is None or test.running)


def busy_outside_the_test() -> list[str]:
    """The aliases with a statement or a block under way, in any loop, that is not rolled back."""
    return sorted(
        {
            key[0]
            for key, flight in list(_flights.items())
            if flight.count and key not in rolled_back and not key[1].is_closed()
        }
    )


def not_rolled_back(loop: asyncio.AbstractEventLoop) -> list[Entry]:
    """The other entries of ``loop``."""
    return [found for key, found in list(_entries.items()) if key[1] is loop and found.real is None]


def is_rolled_back(alias: str, besides: asyncio.AbstractEventLoop | None = None) -> bool:
    """Whether a loop that is not closed has ``alias`` rolled back. Asked from every thread."""
    return any(
        name == alias and loop is not besides and not loop.is_closed()
        for name, loop in tuple(rolled_back)
    )


# -- server info -----------------------------------------------------------------------------
def server_info(alias: str) -> ServerInfo | None:
    return _server_info.get(alias)


def publish_server_info(alias: str, info: ServerInfo) -> ServerInfo:
    """Store the first successful probe of ``alias``; later callers get the stored winner."""
    return _server_info.setdefault(alias, info)


# -- closing ---------------------------------------------------------------------------------
def begin_closing(loop: asyncio.AbstractEventLoop) -> list[Entry]:
    _closing_loops[loop] = _closing_loops.get(loop, 0) + 1
    mine = [found for key, found in list(_entries.items()) if key[1] is loop]
    for found in mine:
        found.closing = True
    return mine


def end_closing(loop: asyncio.AbstractEventLoop, mine: list[Entry]) -> None:
    """Finish one ``close()``: forget only the entries it began with, clear the marker last. An entry that is
    rolled back still has its driver, and is used again."""
    for key, found in list(_entries.items()):
        if found in mine and found.driver is None:
            del _entries[key]
    remaining = _closing_loops.get(loop, 1) - 1
    if remaining > 0:
        _closing_loops[loop] = remaining
        return
    _closing_loops.pop(loop, None)
    _pins_closed.discard(loop)
    for key, found in list(_entries.items()):
        if key[1] is loop:
            found.closing = False
    # A flight that still counts a statement (the close timed out) stays, so the statement's
    # own ``statement_finished`` keeps balancing the same counter after a re-open.
    for key in [key for key in list(_flights) if key[1] is loop and _flights[key].count == 0]:
        del _flights[key]


def forget(entry: Entry) -> None:
    """Drop one entry (a failed ``setup()`` closing the drivers it opened)."""
    for key, found in list(_entries.items()):
        if found is entry:
            del _entries[key]


def is_closing(loop: asyncio.AbstractEventLoop) -> bool:
    return loop in _closing_loops


# -- in-flight statements (used by connection.executor) ----------------------------------------
def _flight(alias: str) -> _Flight:
    key = (alias, asyncio.get_running_loop())
    flight = _flights.get(key)
    if flight is None:
        flight = _flights[key] = _Flight()
    return flight


def statement_started(alias: str) -> _Flight:
    """The counter it is in, for ``statement_finished()``."""
    flight = _flight(alias)
    flight.count += 1
    flight.idle.clear()
    if testing and rolled_back and (alias, asyncio.get_running_loop()) not in rolled_back:
        # ``ensure_driver()`` had allowed it when another thread entered rolled_back(). That looks for counted statements
        # after it is known, and this one for it after it is counted, so one of them sees the other.
        statement_finished(alias, flight)
        raise RuntimeError(
            f"a query on {alias!r} that rolled_back() in another thread does not roll back: it would commit"
        )
    return flight


def statement_finished(alias: str, started: _Flight | None = None) -> None:
    flight = _flights.get((alias, asyncio.get_running_loop()))
    if flight is None or (started is not None and flight is not started):
        return  # the loop was closed, or the test ended, meanwhile: nothing to account for
    flight.count = max(flight.count - 1, 0)
    if flight.count == 0:
        flight.idle.set()


def in_flight(alias: str) -> int:
    flight = _flights.get((alias, asyncio.get_running_loop()))
    return 0 if flight is None else flight.count


async def wait_idle(loop: asyncio.AbstractEventLoop) -> None:
    """Wait until no statement of ``loop`` is in flight."""
    while True:  # flights created while waiting count too
        busy = [
            flight
            for key, flight in list(_flights.items())
            if key[1] is loop and not flight.idle.is_set()
        ]
        if not busy:
            return
        await busy[0].idle.wait()


# -- open pinned executors (used by connection.executor) ---------------------------------------
def register_pin(alias: str, pin: Any) -> None:
    _pins.setdefault((alias, asyncio.get_running_loop()), weakref.WeakSet()).add(pin)


def unregister_pin(alias: str, pin: Any) -> None:
    pins = _pins.get((alias, asyncio.get_running_loop()))
    if pins is not None:
        pins.discard(pin)


def close_pins(loop: asyncio.AbstractEventLoop) -> None:
    """``close()`` is about to close the drivers of ``loop``: pins still open (it gave up waiting
    for them) must not run another statement on a pool that is going away. That of ``rolled_back()`` stays."""
    _pins_closed.add(loop)  # a pin that gets its connection later is closed on arrival
    for key in [key for key in list(_pins) if key[1] is loop and key not in rolled_back]:
        for pin in list(_pins.pop(key)):
            pin.mark_drivers_closed()


def pins_closed(alias: str, loop: asyncio.AbstractEventLoop) -> bool:
    """``close()`` already gave up on the pins of ``loop`` and has not finished yet. It leaves ``rolled_back()`` alone."""
    return loop in _pins_closed and (alias, loop) not in rolled_back


def reset() -> None:
    """Forget everything without closing anything (test teardown helper)."""
    global testing
    _entries.clear()
    _server_info.clear()
    _configs.clear()
    _closing_loops.clear()
    _flights.clear()
    _pins.clear()
    _pins_closed.clear()
    rolled_back.clear()
    _ended.clear()
    testing = False
    _leaked.clear()
