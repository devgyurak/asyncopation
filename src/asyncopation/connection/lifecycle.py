"""Configure, open, probe and close (ADR-0004).

``configure()`` runs once at ``AppConfig.ready()`` (no I/O, no asyncio objects) and may be called
again while no driver is open. ``ensure_driver`` is the single open path - ``setup()`` and the
lazy fallback both use it: build the driver, ``open()`` it, probe, inject, in that order, under the
``(alias, loop)`` lock.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Iterable
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from asyncopation._django.connections import configured_databases
from asyncopation.connection import engines, registry
from asyncopation.connection.password_logs import install_for
from asyncopation.connection.registry import AliasConfig
from asyncopation.drivers.base import AsyncDriver, PoolStats
from asyncopation.drivers.errors import clear_library_frames

logger = logging.getLogger("asyncopation.connection")

DEFAULT_CLOSE_TIMEOUT = 10.0

__all__ = [
    "close",
    "close_entries",
    "compile_wrapper",
    "configure",
    "configure_if_changed",
    "ensure_driver",
    "is_configured_alias",
    "pool_stats",
    "require_alias",
    "setup",
]


def configure() -> None:
    """Build the per-alias configuration from Django's configured ``DATABASES``.

    Idempotent. Callable again until a driver is open or opening (``RuntimeError`` afterwards),
    e.g. after a test runner renamed ``NAME`` (tests call ``asyncopation.configure()`` once the
    test databases exist); an alias whose configuration changed loses its server info. Never inside
    the loop: resolving a time zone name reads the tz database from disk.

    Also has every connection Django opens from now on checked for use inside an open block (ADR-0016).

    One alias never breaks ``ready()``: an unsupported ENGINE, a bad setting (``ImproperlyConfigured``
    from the driver's settings) or a missing driver library is recorded for that alias and raised
    by its first open.
    """
    from asyncopation.connection import django_guard  # imports the executors, which import this

    django_guard.install()
    if not registry.is_idle():
        raise RuntimeError(
            "configure() cannot run while a driver is open or opening; close() first"
        )
    use_tz, time_zone = bool(settings.USE_TZ), str(settings.TIME_ZONE)
    new: dict[str, AliasConfig] = {}
    databases = configured_databases()
    install_for(databases.values())
    for alias, settings_dict in databases.items():
        new[alias] = config = _prepare(alias, settings_dict, use_tz, time_zone)
        if config.error is not None:
            # It is raised at the first open, and an error report shows the settings in our frames.
            clear_library_frames(config.error, "asyncopation")
    registry.set_configs(new)


def configure_if_changed() -> None:
    """``configure()``, unless the configuration is the one that Django has now (``RollbackTestCase``)."""
    configs = registry.configs()
    unchanged = configs.keys() == configured_databases().keys()
    if not unchanged or any(_changes(alias, config) for alias, config in configs.items()):
        configure()


def _prepare(
    alias: str, settings_dict: dict[str, Any], use_tz: bool, time_zone: str
) -> AliasConfig:
    raw_name = settings_dict["ENGINE"]
    canonical = raw_name
    try:
        name = engines.resolve_engine(alias, raw_name, settings_dict.get("ASYNCOPATION"))
        canonical = name
        factory = engines.FACTORIES.get(name)
        if factory is None:
            return AliasConfig(raw_name, settings_dict, use_tz, time_zone)
        engine = factory()
        driver_factory = engine.prepare(alias, settings_dict, use_tz=use_tz, time_zone=time_zone)
    except Exception as exc:  # whatever is wrong with this alias must not break the others
        logger.warning("asyncopation: database %r cannot be prepared: %s", alias, exc)
        return AliasConfig(canonical, settings_dict, use_tz, time_zone, error=exc)
    return AliasConfig(name, settings_dict, use_tz, time_zone, engine, driver_factory)


async def ensure_driver(alias: str, *, lazy: bool = True) -> AsyncDriver:
    """The open driver of ``alias`` in the running loop, opening it (once) when needed."""
    loop = asyncio.get_running_loop()
    entry = registry.entry(alias, loop)
    if (
        entry is not None
        and entry.driver is not None
        and not entry.closing
        and (not registry.testing or registry.is_given_out(alias, loop))
    ):
        return entry.driver
    registry.purge_closed_loops()
    _refuse_outside_the_test(alias, loop, lazy=lazy)
    if registry.is_closing(loop):
        raise _closing_error(alias)
    _config(alias)  # fail early for an unknown or unsupported alias
    entry = registry.entry_or_create(alias, loop)
    async with entry.lock:
        if entry.closing:
            raise _closing_error(alias)
        _refuse_outside_the_test(alias, loop, lazy=lazy)  # it may have begun while we queued
        if entry.driver is not None:
            return entry.driver
        config = _config(alias)  # re-read: configure() may have replaced it while we queued
        _check_unchanged(alias, config)
        if lazy and not entry.warned:
            entry.warned = True
            logger.warning(
                "asyncopation opened %r lazily on first use; await asyncopation.setup() at "
                "startup (asyncopation.connection.asgi.LifespanApp does it)",
                alias,
            )
        if config.engine is None or config.factory is None:  # narrowed by _config
            raise ImproperlyConfigured(f"asyncopation: {alias!r} has no engine")
        driver: AsyncDriver = config.factory()
        # The open runs in its own task so that close() can cancel just the open, never the caller
        # (a request handler that opened the pool lazily). The driver's open() cleans up after
        # itself when it fails or is cancelled (ADR-0003).
        is_open = False

        async def open_it() -> None:
            nonlocal is_open
            await driver.open()
            is_open = True  # also when a cancel comes now, which makes this a cancelled task

        opening = asyncio.ensure_future(open_it())
        entry.opening = opening
        try:
            await opening  # a caller cancelled here cancels `opening` too
        except asyncio.CancelledError:
            if is_open:
                await _discard(driver)  # nobody has it
            caller = asyncio.current_task()
            if entry.closing and caller is not None and caller.cancelling() == 0:
                raise _closing_error(alias) from None  # close() cancelled the open, not us
            raise
        finally:
            entry.opening = None
        try:
            if entry.closing:  # a close() began while we were opening: it must not get this pool
                raise _closing_error(alias)
            _refuse_outside_the_test(alias, loop, lazy=lazy)  # or while we were opening
            info = registry.server_info(alias)  # probed once per alias per process
            if info is None:
                info = config.engine.probe(driver)
            config.engine.inject(alias, config.settings_dict, info)
            registry.publish_server_info(alias, info)  # only after a successful injection
        except BaseException:
            await _discard(driver)  # still holding the entry lock until the pool is closed
            raise
        entry.driver = driver
        task = asyncio.current_task()
        entry.opener = None if task is None else weakref.ref(task)
        return driver


def _refuse_outside_the_test(alias: str, loop: asyncio.AbstractEventLoop, *, lazy: bool) -> None:
    """While ``rolled_back()`` is open, what it could not roll back raises (ADR-0025 Decision 1). ``setup()`` may open
    the pool of another alias (``lazy=False``): that writes nothing."""
    if registry.is_after_its_test(loop):
        raise RuntimeError(
            f"a query on {alias!r} after the test has ended: it would commit. Await every task before the test ends, and"
            " use asyncTearDown() instead of tearDown()"
        )
    if lazy and registry.is_before_its_test():  # a fixture may call setup() there
        raise RuntimeError(
            f"a query on {alias!r} outside the transaction of a RollbackTestCase: it would commit. Use asyncSetUp() and"
            " asyncTearDown() instead of setUp(), setUpTestData() and the like"
        )
    if not registry.rolled_back or (alias, loop) in registry.rolled_back:
        return
    if registry.is_rolled_back(alias):
        raise RuntimeError(
            f"rolled_back() holds {alias!r} in another event loop: a query from this one would have a connection of its"
            " own, and commit. Run it in the loop of the test, or use TransactionTestCase"
        )
    if lazy and alias in registry.configs():
        raise RuntimeError(
            f"a query on {alias!r} while rolled_back() is open for other databases: it would commit. Name it as well:"
            f" rolled_back(..., {alias!r}), or add it to `databases` of the RollbackTestCase"
        )


def is_configured_alias(alias: str) -> bool:
    """Whether ``alias`` is a configured database (whatever its engine); raises when not configured."""
    return alias in _require_configured()


def require_alias(alias: str) -> None:
    """Raise the ``ImproperlyConfigured`` that ``ensure_driver(alias)`` would raise for an unknown
    or unusable alias, without opening anything (``on_commit``, ADR-0011 Decision 10)."""
    _config(alias)


def pool_stats(alias: str = "default") -> PoolStats:
    """The connections of ``alias`` that are in use, idle and waited for, in the pool of the running event loop.

    Counters only: it opens no pool and sends nothing. All are 0 while the pool is not open and once ``close()``
    closes it. Another process, and another event loop of this one, has a pool and numbers of its own, or
    zeros without a pool.

    Raises ``ImproperlyConfigured`` for an alias that Asyncopation cannot use, as a query does, and ``RuntimeError``
    without a running event loop (ADR-0004 Decision 6).
    """
    require_alias(alias)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        raise RuntimeError(
            "pool_stats() reads the pool of the running event loop, and no loop runs here: call it from a task of"
            " the loop that runs the queries"
        ) from None
    return registry.pool_stats(alias, loop)


def compile_wrapper(alias: str) -> Any:
    """The compile-only wrapper of ``alias``; its driver must have been opened (``ensure_driver``).

    The server info exists only after the first successful open of the alias (ADR-0004 Decision 2),
    so asking earlier is a programming error, not a runtime condition.
    """
    config = _config(alias)
    info = registry.server_info(alias)
    if info is None or config.engine is None:
        raise RuntimeError(f"asyncopation: {alias!r} is not open; await ensure_driver() first")
    return config.engine.inject(alias, config.settings_dict, info)


async def _discard(driver: AsyncDriver) -> None:
    """Close a driver that must not be kept, to completion even when this task is cancelled again.

    A failing close is logged, never raised (it must not mask the error that made us discard the
    driver); a cancellation that arrived meanwhile is re-raised once the pool is closed.
    """
    closing = asyncio.ensure_future(driver.close())
    cancelled: asyncio.CancelledError | None = None
    while not closing.done():
        try:
            await asyncio.shield(closing)
        except asyncio.CancelledError as exc:
            cancelled = exc
        except Exception:
            break  # reported below
    if not closing.cancelled() and (error := closing.exception()) is not None:
        logger.error("asyncopation: closing a discarded driver failed: %r", error)
    if cancelled is not None:
        raise cancelled


def _closing_error(alias: str) -> RuntimeError:
    return RuntimeError(f"asyncopation is closing in this event loop; cannot open {alias!r}")


def _check_unchanged(alias: str, config: AliasConfig) -> None:
    """Fail closed when ``DATABASES`` changed after ``configure()`` (e.g. a test runner's rename).

    Opening with the stale configuration would reach the original database instead of the test
    database.
    """
    if changed := _changes(alias, config):
        raise ImproperlyConfigured(
            f"{', '.join(changed)} changed since configure(); call asyncopation.configure() "
            "after the test databases are created"
        )


def _changes(alias: str, config: AliasConfig) -> list[str]:
    changed = []
    if configured_databases().get(alias) != config.settings_dict:
        changed.append("DATABASES")
    if bool(settings.USE_TZ) != config.use_tz:
        changed.append("USE_TZ")
    if str(settings.TIME_ZONE) != config.time_zone:
        changed.append("TIME_ZONE")
    return changed


def _require_configured() -> dict[str, AliasConfig]:
    configs = registry.configs()
    if not configs:
        raise ImproperlyConfigured(
            "asyncopation is not configured: add 'asyncopation' to INSTALLED_APPS "
            "(or call asyncopation.configure())"
        )
    return configs


def _config(alias: str) -> AliasConfig:
    config = _require_configured().get(alias)
    if config is None:
        raise ImproperlyConfigured(f"asyncopation: unknown database alias {alias!r}")
    if config.error is not None:
        raise ImproperlyConfigured(
            f"asyncopation: database {alias!r} cannot be used: {config.error}"
        ) from config.error
    if config.engine is None:
        raise ImproperlyConfigured(
            f"asyncopation: ENGINE {config.engine_name!r} of {alias!r} is not supported "
            f"(supported: {', '.join(sorted(engines.FACTORIES))})"
        )
    return config


async def setup(aliases: Iterable[str] | None = None) -> None:
    """Open the drivers of ``aliases`` in the running loop.

    Without ``aliases`` every configured alias that has a supported engine is opened and the others
    are skipped with an INFO log (an alias with another ENGINE, SQLite for example, does not stop a
    PostgreSQL one). Aliases named
    explicitly must be usable: an unsupported or misconfigured one raises. A single ``str`` is a
    ``TypeError`` (it would be read as a sequence of characters).

    All or nothing: when an alias fails (or the call is cancelled), the drivers this call opened are
    closed again before raising; drivers that were already open stay open.
    """
    if isinstance(aliases, str):
        raise TypeError("setup(aliases) takes an iterable of alias names, not a single str")
    _require_configured()  # before any name is computed from an empty configuration
    names = _supported_aliases() if aliases is None else list(aliases)
    loop = asyncio.get_running_loop()
    opened: list[registry.Entry] = []
    try:
        for alias in names:
            before = registry.entry(alias, loop)
            was_open = before is not None and before.driver is not None
            await ensure_driver(alias, lazy=False)
            entry = registry.entry_or_create(alias, loop)
            # only a driver this very call opened: a concurrent task may have opened it meanwhile
            if (
                not was_open
                and entry.opener is not None
                and entry.opener() is asyncio.current_task()
            ):
                opened.append(entry)
    except BaseException:
        for entry in opened:
            entry.ends_with_the_test = entry.real is not None  # rolled_back() uses it: not now
        opened = [entry for entry in opened if entry.real is None]
        for entry in opened:
            entry.closing = (
                True  # a concurrent opener now fails instead of opening on a doomed entry
            )
        try:
            await asyncio.shield(close_entries(opened))  # logs the failures it cannot raise
        finally:
            for entry in opened:
                registry.forget(entry)
        raise


def _supported_aliases() -> list[str]:
    usable: list[str] = []
    for alias, config in registry.configs().items():
        if config.engine is not None and config.error is None:
            usable.append(alias)
        else:
            logger.info("asyncopation.setup(): skipping %r (%s)", alias, _skip_reason(config))
    return usable


def _skip_reason(config: AliasConfig) -> str:
    if config.error is not None:
        return f"not usable: {config.error}"
    return f"ENGINE {config.engine_name!r} is not supported"


async def close(timeout: float = DEFAULT_CLOSE_TIMEOUT) -> None:  # noqa: ASYNC109 - public API, applied via asyncio.timeout
    """Close the running loop's drivers and drop their entries; server info is kept.

    New opens are refused first, then in-flight statements get ``timeout`` seconds to finish.
    The drivers are closed either way; ``TimeoutError`` is raised afterwards when statements were
    still running; a driver that failed to close is raised instead (and the timeout is logged).
    Pools of other loops are not touched. An open in progress is awaited first (its
    driver is then closed, and its caller gets a ``RuntimeError``) until the timeout, then it is
    cancelled; its driver's shielded failed-startup cleanup can still outlast the timeout
    (ADR-0004 Decision 5). Overlapping ``close()`` calls are safe: each one
    removes only the entries it began with. A pool that ``rolled_back()`` holds stays open, and is used again
    after this (ADR-0025 Decision 10).
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    mine = registry.begin_closing(loop)
    timed_out = False
    failures: list[Exception] = []
    try:
        try:
            async with asyncio.timeout(timeout):
                await registry.wait_idle(loop)
        except TimeoutError:
            timed_out = True
    finally:
        failures = await asyncio.shield(_close_and_end(loop, mine, deadline))
    if failures:
        if timed_out:
            logger.error("asyncopation: statements were still in flight after %ss", timeout)
        raise failures[0]  # every failure was logged where it happened
    if timed_out:
        stays = " but for those that rolled_back() holds" if any(e.real for e in mine) else ""
        raise TimeoutError(
            f"statements still in flight after {timeout}s; drivers were closed{stays}"
        )


async def _close_and_end(
    loop: asyncio.AbstractEventLoop, mine: list[registry.Entry], deadline: float
) -> list[Exception]:
    try:
        registry.close_pins(loop)  # pins that outlived the wait lose their connection with it
        return await close_entries(mine, deadline)
    finally:
        registry.end_closing(loop, mine)


async def _acquire(entry: registry.Entry, deadline: float | None) -> None:
    """Take the entry lock; an open still running at ``deadline`` is cancelled (ADR-0004 D5)."""
    if deadline is not None:
        try:
            async with asyncio.timeout_at(deadline):
                await entry.lock.acquire()
            return
        except TimeoutError:
            if entry.opening is not None:
                entry.opening.cancel()  # the driver's open() cleans up after itself
    await entry.lock.acquire()


async def close_entries(
    entries: list[registry.Entry], deadline: float | None = None
) -> list[Exception]:
    """Close each entry's driver; one failure does not stop the rest.

    An open in progress gets until ``deadline`` to finish (its driver is then closed); after that
    it is cancelled, so a hung connect does not hold the open past its timeout. The cancelled open
    still awaits its driver's shielded failed-startup cleanup before returning, which can outlast
    the timeout (ADR-0004 Decision 5).
    """
    failures: list[Exception] = []
    for entry in entries:
        await _acquire(entry, deadline)
        try:
            if entry.real is not None:  # rolled_back() has its connection, and the rows of the test
                continue
            driver, entry.driver = entry.driver, None
            if driver is not None:
                try:
                    await driver.close()
                except Exception as exc:
                    logger.error("asyncopation: a driver failed to close: %r", exc)
                    failures.append(exc)
        finally:
            entry.lock.release()
    return failures
