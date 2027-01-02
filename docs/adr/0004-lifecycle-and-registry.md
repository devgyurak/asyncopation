# ADR-0004: Lifecycle, driver registry and server-info preload

- Status: Accepted
- Date: 2026-11-24
- Deciders: maintainer (@devgyurak)
- Architect review: APPROVE WITH CHANGES (2026-11-24); required changes incorporated
- Amended: 2026-11-24 (#2, PR #46) - Decision 2 (the driver, not the probe, builds `Capabilities`; PostgreSQL probe reads `driver.capabilities`; the once-per-alias probe takes the first successfully opened driver's capabilities; MySQL/MariaDB asyncmy driver builds them from its own connection and the probe result must equal it), Decision 3 (`open()` connects directly first: fail-fast, order open -> probe), Decision 4 (same order on the lazy path), new Validation item for MySQL/MariaDB; approved by: maintainer (@devgyurak), 2026-11-24 in the PR #46 review; architect verdict: AMEND OK WITH CHANGES (architect review 2026-11-24, changes applied)
- Amended: 2026-11-25 (#5, PR #52) - Decision 1 (`configure()` is re-callable until a driver is open or opening and reads the configured settings through `_django`; `asyncopation.apps` is a top-level entry module; a per-alias preparation failure or unsupported ENGINE is recorded and raised at that alias's first open, never in `ready()`; an open fails closed when `DATABASES` changed since `configure()`), Decision 2 (the probe is a pure synchronous function published with `setdefault`; server info survives `close()`), Decision 3 (`setup()` opens only aliases with a supported engine by default; explicit aliases must be usable; all or nothing for the drivers it opened), Decision 5 (`close(timeout)` semantics, bounded wait for an open in progress, overlapping closes), Decision 7 (`LifespanApp(app)` consumes the `lifespan` scope and does not forward it; no `aliases` argument), Consequences (loops that end without `close()`), new Implementation note (pool sizing -> #8, see ADR-0001 D8) and Validation items; approved by: maintainer (@devgyurak), 2026-11-25 in the PR #52 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-11-25, re-review after the maintainer's LifespanApp scope decision, changes applied)
- Amended: 2026-11-25 (#5, PR #61) - Decision 5 (`close()` also waits for open pin blocks and streams); approved by: maintainer (@devgyurak), 2026-11-25 in the PR #61 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-11-25, changes applied)
- Amended: 2026-11-25 (#7, PR #70) - Decision 2 (the probe is the same pure synchronous function for every engine: MySQL/MariaDB read ~~`capabilities` and~~ `driver.server_data` only; no engine's probe runs a query), Decision 5 (asyncmy close sequence), Decision 6 (`PoolStats.waiting` differs per driver), Validation; approved by: maintainer (@devgyurak), 2026-11-25 (issue #7a design session); architect verdict: APPROVE WITH CHANGES (architect review 2026-11-25, changes applied); later rewrites of L82 (Decision 2) re-confirmed by maintainer (@devgyurak), 2026-11-30 in the PR #70 review
- Amended: 2026-11-26 (#7, PR #70) - Decision 1 (the unsupported-ENGINE example no longer names MySQL/MariaDB: they have a driver); the Decision 2 summary of the 2026-11-25 line is aligned with its inline mark (`capabilities` struck); approved by: maintainer (@devgyurak), 2026-11-30 in the PR #70 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-11-30 of the working tree for PR #70; changes applied)
- Amended: 2026-12-01 (#7, PR #96) - Validation (new item: the second-loop, probe, `configure()` and e2e lifespan items run on MySQL and MariaDB too, with the server info checked against the driver's `server_data` and a positive control for the zero sync connections); approved by: maintainer (@devgyurak), 2026-12-01 in the PR #96 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-12-01, changes applied)
- Amended: 2026-12-22 (#7, PR #109) - Decisions 3 and 5 (the asyncmy driver owns one worker task between `open()` and `close()` with `kill_on_cancel`; no other); design approved by: maintainer (@devgyurak), 2026-12-01 (issue #7b design session), this text on 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-23, two rounds, changes applied)
- Amended: 2026-12-25 (#115, PR #128) - Decision 5 (the asyncmy driver ends the borrows that wait for a connection before it waits for the borrowed ones); direction approved by: maintainer (@devgyurak), 2026-12-25, this text on 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-25, changes applied)
- Amended: 2026-12-25 (#8, PR #116) - Implementation note (the pool sizes are decided in ADR-0001 Decision 8); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-25, changes applied)
- Amended: 2026-12-27 (#157, PR #164) - Decision 3 (the tasks of the Oracle driver, the time limit of its `open()`), Decision 5 (its bounded close) and Decision 6 (its counters); approved by: maintainer (@devgyurak), 2026-12-27, as far as ADR-0024 (PR #162) decides it; the time limit of `open()` (Decision 3), the times of the logoff and of the last wait and the cancel after it (Decision 5), and what the counters count (Decision 6): maintainer (@devgyurak), 2026-12-27 (confirmed in the session that wrote PR #165); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-27, required changes applied)
- Amended: 2026-12-27 (#158, PR #168) - Decision 5 (`close()` keeps an entry that `rolled_back()` holds) and Decision 6 (the driver of an entry can be exchanged for a test); decided by [ADR-0025](0025-test-rollback.md), whose architect review covers it; approved by: maintainer (@devgyurak), 2026-12-27 (confirmed in the session that wrote PR #168); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0025, 2026-12-27, required changes applied)
- Amended: 2026-12-30 (#160, PR #174) - Decision 3 (the PostgreSQL and MySQL/MariaDB drivers run failed-startup pool cleanup in a task of its own, always awaited before `open()` returns, shielded from cancellation; the MySQL/MariaDB drain waits up to 5 s, then cancels and awaits its cancellation before closing what remains abruptly), Decision 5 (an open in progress that is cancelled while its failed-startup cleanup runs can make `close()` outlast its `timeout`, because that cleanup is shielded and awaited), Decision 7 (`lifespan.startup.failed` reports a password-function error only by class name, while direct `setup()` callers still receive the original error object); approved by: maintainer (@devgyurak), 2026-12-31, after the merge of PR #174, with [ADR-0027](0027-changing-database-passwords.md) (2026-12-29); architect verdict: APPROVE (architect review 2026-12-30, changes verified)
- Amended: 2027-01-01 (#177) - Decision 3 (MySQL/MariaDB `open()` bounds the probe connection and each `min_size` connection with its own `OPTIONS["connect_timeout"]` deadline, using `asyncio.timeout` in the caller's task; no task is created, a caller's cancellation or enclosing timeout propagates unchanged, the time of an `ASYNCOPATION["password"]` function is excluded (ADR-0027 Decision 6), and failure or cancellation closes the pool and leaves the driver retryable); approved by: maintainer (@devgyurak), 2027-01-01 (PR #181 review); architect verdict: APPROVE WITH CHANGES (architect review 2027-01-01, required changes applied)
- Amended: 2027-01-02 (#194, PR #205) - Decision 6 (`asyncopation.connection.pool_stats()` and `PoolStats` are public API; what the three numbers count, which corrects the 2026-11-25 and 2026-12-27 marks on `waiting`) and Validation; approved by: maintainer (@devgyurak), 2027-01-02 (the design, confirmed in the session that wrote PR #205); architect verdict: APPROVE WITH CHANGES (architect review 2027-01-02, required changes applied)

## Context
The compile-only `DatabaseWrapper` must know the server version/features before the first
`as_sql()`, otherwise Django opens a sync connection (`pg_version`, `mysql_server_data`,
`connection.features`). Pools must be created inside the running loop (async-correctness rule 5).
Django's `ASGIHandler` does not handle the `lifespan` scope (`django/core/handlers/asgi.py`:
"Django can only handle ASGI/HTTP connections"). Nothing defines who creates drivers, when the
probe runs, or how shutdown happens.

Prior art:
- psycopg_pool: construct with `open=False`, `await pool.open(wait=True)` in the lifespan,
  `await pool.close()`; opening in the constructor is deprecated (wrong-loop asyncio objects).
- SQLAlchemy: `first_connect` runs `dialect.initialize()` once-unless-exception; engines must not be
  shared across loops; explicit `await engine.dispose()`.
- Tortoise: connections in a contextvar were invisible to requests because lifespan runs in a
  different task (`_enable_global_fallback`, issues #1694, #1676).
- Piccolo: I/O in `Engine.__init__` caused loop problems.
- Prisma ADR 159: create (no I/O) -> connect -> acquire; use before connect fails fast.

## Options
### A - Lazy everything (open pool and probe on first query)
+ zero configuration. - first request pays the probe; failures surface mid-request.

### B - Explicit lifecycle only (`setup()` in the lifespan, error if missing)
+ predictable. - scripts and tests must call setup; easy to forget.

### C - Explicit lifecycle with a lock-guarded lazy fallback
+ production uses the lifespan; scripts/tests still work. - two open paths to keep identical.

## Decision
**C.**

1. **Configure** (`AppConfig.ready()`; `asyncopation` must be in `INSTALLED_APPS`): build per-alias
   config/factory objects from `DATABASES`. No database I/O, no asyncio objects (and never inside the
   running loop: it reads the tz database from disk; *Amended 2026-11-25 (#5, PR #52)*).
   *Amended 2026-11-25 (#5, PR #52): the input is Django's configured `DATABASES` (defaults applied),
   read through `asyncopation._django.connections.configured_databases()` (a structure copy; dict/list structure copied, leaves shared; ADR-0008
   Decision 6, ledger `BaseConnectionHandler.settings`). `configure()` is idempotent and callable
   again until a driver is open or opening (`RuntimeError` afterwards): the test runner renames `NAME` after
   `ready()`, so tests call it again once the test database exists; an alias whose configuration
   changed loses its server info. For PostgreSQL `build_config()` runs here (it reads the tz
   database), never inside the loop. An ENGINE without a driver yet (~~MySQL/MariaDB until #7~~ *Amended 2026-11-26 (#7, PR #70): MySQL/MariaDB have the asyncmy driver; SQLite or PostGIS, for example*) is
   recorded and raises `ImproperlyConfigured` at the first open / `setup()`, not in `ready()`, so
   projects that never open a driver keep starting. The app config `asyncopation.apps` is a
   top-level entry module above every layer and reaches `connection` only inside `ready()`.
   One alias never breaks `ready()`: any exception raised while preparing that alias (e.g. a
   `build_config` `ImproperlyConfigured`, a bad per-database `TIME_ZONE`, a missing driver library)
   is recorded for that alias and raised by its first open. Because the test
   runner changes `DATABASES` after `ready()`, an open compares the live configured settings with
   the configured snapshot and fails closed (`ImproperlyConfigured`: call
   `asyncopation.configure()` after the test databases are created) instead of reaching the
   original database.*
2. **Probe** (once per alias per process; server info is loop-independent): run Django's own
   server-info queries on an async connection - PostgreSQL `info.server_version` for `pg_version`;
   MySQL the exact `mysql_server_data` `SELECT` (version, sql_mode, isolation, lower-case names,
   `@@sql_auto_is_null`, the `CONVERT_TZ` zoneinfo test) - and inject the results into the
   compile-only wrapper's cached properties. Every derived property (`mysql_version`,
   `mysql_is_mariadb`, `sql_mode`, dependent features) follows from these. Django's own
   `connections[alias]` does not receive this data; the compile-only wrapper is the only recipient (ADR-0008).
   *Amended 2026-11-24 (#2, PR #46): ~~The frozen `Capabilities` (ADR-0003) are built here.~~ The
   probe no longer builds `Capabilities`: the driver builds them in `open()` and
   `driver.capabilities` is the single owner of runtime facts. PostgreSQL: the probe reads
   `server_version` / `pg_version` from `driver.capabilities` (taken from the startup parameters of
   `open()`'s direct connection, no query) and runs no second query. ~~MySQL/MariaDB: the future
   asyncmy driver's `open()` builds `Capabilities` from its own connection's server version
   before/while the probe runs, and the probe's `mysql_server_data` result must equal it (see
   Validation).~~ *(Amended 2026-11-25 (#7, PR #70): superseded below - the driver's `open()` runs
   `mysql_server_data` itself and builds `Capabilities` from the same result.)* The once-per-alias probe takes the first successfully opened driver's
   `driver.capabilities`; `server_version` is loop-independent, so later loops need no re-read. If
   the first open fails the probe stays once-unless-exception (retried on the next open).*
   *Amended 2026-11-25 (#7, PR #70): the MySQL/MariaDB probe does not run `mysql_server_data` itself. The asyncmy driver's `open()` runs it on its first direct connection (ADR-0003 Decision 2) and exposes the frozen result through the optional `SupportsServerData` protocol; the engine's `probe` reads `driver.server_data` only (`Capabilities.server_version` comes from the same `VERSION()` string, so there is nothing else to read) and builds `MySQLServerInfo` (all six fields, `sql_mode` as a string), so it stays pure and synchronous like PostgreSQL's. A driver without `SupportsServerData` makes the MySQL probe raise `TypeError`. The sentence above about the probe's `mysql_server_data` result equalling `Capabilities` is satisfied by construction (one query, one `VERSION()` string).*
   *Amended 2026-11-25 (#5, PR #52): the probe is a pure synchronous function of an open driver's
   `capabilities` (no I/O, no `await`), published with an atomic `dict.setdefault(alias, info)`;
   a loop that opens while the info is already stored injects that stored value, and loops that probe concurrently derive equal values from the same server, so the compile wrapper never sees a different one for long (`wrapper_for` replaces a wrapper whose info changed). Server
   info is process state: `close()` keeps it, `configure()` drops it for a changed alias. A probe
   or injection failure closes the driver just opened, leaves no open driver and stores no server info.*
3. **Open** (per `(alias, event loop)`): create the `AsyncDriver` and its pool inside that loop and
   open it. Triggered by `await asyncopation.setup()`.
   *Amended 2026-11-25 (#5, PR #52): `setup()` without arguments opens every alias that has a
   supported engine and skips the others with an INFO log, so a MySQL-only alias does not stop a
   PostgreSQL one; aliases named explicitly must be usable (otherwise `ImproperlyConfigured`), a
   single `str` is a `TypeError`. A failed or cancelled `setup()` closes only the drivers that call
   opened.*
   *Amended 2026-11-24 (#2, PR #46): `open()` first connects once directly, so bad credentials or
   `assume_role` fail immediately with the sync backend's Django exception and leave no pool
   behind; only then is the pool opened (the pool object is built earlier, without I/O, only to
   validate its sizes). The resulting order is open -> probe (reads
   `driver.capabilities`), no longer probe -> open.*
   *Amended 2026-12-22 (#7, PR #109): with `kill_on_cancel` (ADR-0003 Decision 7) the asyncmy driver's
   `open()` starts one worker task, in an empty `contextvars` Context (a lazy open runs in a request's
   task); its `close()` ends and awaits it, and it uses its own connection only. It is the only task our
   driver code creates; another one needs an amendment of this Decision.*
   *Amended 2026-12-27 (#157, PR #164): the Oracle driver creates tasks too: one for each call that waits for the server on an open connection
   (opening one runs in the caller's task), because python-oracledb
   does not end a cancelled call by itself ([ADR-0024](0024-oracle-driver.md) Decision 7). A caller that is cancelled may leave its task behind for as long as
   the connection takes to close. The driver keeps every task until it ends and reads its error. No other task is allowed. Its `open()` has the limit of
   a borrow, `timeout`, because python-oracledb has none with asyncio.*
   *Amended 2026-12-30 (#160, PR #174): the PostgreSQL and MySQL/MariaDB drivers also run the close of a pool whose startup failed in a task of
   its own, always awaited before `open()` returns and shielded from cancellation, because their pool libraries skip closing detached connections
   when interrupted; the MySQL/MariaDB drain waits up to 5 s, then cancels the drain and awaits its cancellation before closing what remains
   abruptly (not a hard bound if the drain does not finish on cancellation). No other task is allowed.*
   *Amended 2027-01-01 (#177): the MySQL/MariaDB driver's `open()` gives each connection attempt - the probe and each of the `min_size` connections, one at a time - its own `OPTIONS["connect_timeout"]` deadline (default 10 s) from TCP and TLS through the login, the session setup queries and the probe SELECT; `asyncio.timeout` runs in the caller's task, so no task is created and a caller's cancellation or enclosing timeout propagates unchanged. The time of the `ASYNCOPATION["password"]` function is excluded and stays limited by the pool timeout; `init_command` and the probe query are included, unlike Django's `connect_timeout`. Expiry raises Django's `OperationalError(2013)`; failure or cancellation aborts the transports of the connection being opened and of every connection already in the pool (including TLS, without waiting 30 s for close_notify), closes the pool, and leaves the driver closed and retryable.*
4. **Lazy fallback:** a query before `setup()` runs the same open/probe (*Amended 2026-11-24 (#2,
   PR #46): open first, then probe, as in Decision 3*) under an `asyncio.Lock`
   created inside that loop for that `(alias, loop)` entry, once-unless-exception, and logs a
   warning recommending the lifespan wrapper.
5. **Close** (`await asyncopation.close()`): stop new acquires, wait for in-flight statements up to a
   configurable timeout, then close the pools of the current loop and drop their registry entries.
   *Amended 2026-11-25 (#5, PR #52): `close(timeout)` (default `DEFAULT_CLOSE_TIMEOUT`, 10 s) marks the loop as closing (a per-loop counter, so overlapping closes are safe and each removes only the entries it began with) (`ensure_driver` raises
   `RuntimeError` meanwhile), waits on the per-`(alias, loop)` in-flight counter, closes the drivers
   (shielded from cancellation) even when the wait timed out, then raises `TimeoutError`; the
   marker is cleared afterwards so a restarted lifespan can reopen. An open in progress gets until
   the same `timeout` deadline (its driver is then closed); after that it is cancelled, so a hung
   connect cannot make shutdown outlast `timeout` (only an open is cancelled; a hung `driver.close()`
   is not bounded). A driver that fails to close is raised in preference to the `TimeoutError`
   (the timeout is logged). Only the current loop is touched.*
   *Amended 2026-11-25 (#7, PR #70): asyncmy's `Pool.wait_closed()` waits for every borrowed connection, so the asyncmy driver closes the pool, waits for it under a bound, then `terminate()`s it, which keeps the shielded driver close finite.*
   *Amended 2026-12-25 (#115, PR #128): before it waits, it ends the borrows that still wait for a turn, with
   `OperationalError`, as `psycopg_pool` does (ADR-0001 Decision 8).*
   *Amended 2026-12-22 (#7, PR #109): with `kill_on_cancel` it then gives the queued KILLs at most 5 s more
   and ends the worker task.*
   *Amended 2026-11-25 (#5, PR #61): the in-flight counter also counts every open pin block and
   open stream (ADR-0001 Decision 10), so `close()` waits for them up to its timeout and then closes
   anyway; pins still open then are marked closed first (the registry tracks them), so they raise
   `ConcurrentQueryError` instead of running on a closed pool; a pin whose connection arrives after
   that point (it was waiting in the pool) is marked closed on arrival.*
   *Amended 2026-12-27 (#157, PR #164): the Oracle driver ends the borrows that wait for a turn at once, waits 5 s for borrowed connections, logs the
   idle ones off (0.5 s each), terminates what is left, and waits up to 5 s for the tasks of Decision 3; those left are cancelled and
   get 0.5 s more. A connection that a borrow is opening meanwhile is not waited for: it is closed when the server
   answers, at the latest after the `timeout` of that borrow. With ten idle connections that is at most about 15.5 s, which `asyncopation.close(timeout)` does not shorten.*
   *Amended 2026-12-27 (#158, PR #168): an entry that `asyncopation.testing.rolled_back()` holds stays: `close()` waits and refuses new queries
   as before, but keeps its driver, and a later query or `setup()` goes on in the transaction of the test (ADR-0025 Decision 10).*
   *Amended 2026-12-30 (#160, PR #174): the statement that only an open is cancelled and a hung close is not bounded has a further
   exception: `close()` waits for an open it cancelled, and that open awaits its shielded failed-startup cleanup before returning
   (ADR-0004 Decision 3): a PostgreSQL pool close or the MySQL/MariaDB drain. So a cancelled open whose cleanup hangs can make `close()`
   outlast its `timeout`; `timeout` bounds only the wait before the open is cancelled.*
6. **Registry:** process-global, owned by `asyncopation.connection`, keyed by `(alias, loop)` for
   drivers/pools and by `alias` for server info. Never in a contextvar (the transient `compile_scope` swap of ADR-0008 uses asgiref's contextvar-backed storage but carries no state across an `await`), never populated at import.
   It exposes read-only pool stats per entry (in use / idle / waiting) for tests and metrics.
   *Amended 2026-11-25 (#7, PR #70): `waiting` means different things per driver: psycopg_pool counts requests queued for a connection; the asyncmy driver counts acquires in progress, which includes a task that is itself opening a new connection. `in_use` is `size - idle` for both, so it also counts connections still opening. Tests wait for the pool to settle; the `PoolStats` docstring says the same.*
   *Amended 2026-12-27 (#157, PR #164): the Oracle driver counts as asyncmy's does: `waiting` is every acquire in progress, and `in_use` includes the
   connections that are being opened or checked.*
   *Amended 2026-12-27 (#158, PR #168): for the time of a test, `rolled_back()` puts a driver of its own in front of the one of an entry (`put_in_front()`,
   `take_away()`). While one is there, a query on another configured alias, or on the same alias from another loop, raises `RuntimeError` (ADR-0025 Decision 1). What was in flight on
   the exchanged driver does not count after it. Outside tests two things change: when a `close()` is itself interrupted, the pools that it did not reach stay registered, open, where
   they were forgotten before; and a cancel that comes in the moment in which `open()` of a driver has succeeded closes that pool again: nobody had it, and it stayed open. A `setup()` that fails during a test leaves the pool that the test uses to `rolled_back()`, which closes it (Decision 3). A block that a test left open is over with the test (`PinnedExecutor.retire()`). The driver of `rolled_back()` is also the third place that may start tasks (async-correctness rule 6): each call runs in one of its own, which the
   borrower waits for, so a failed statement and its undo are never separated by a cancel.*
   *Amended 2027-01-02 (#194, PR #205): the counters are public, as `asyncopation.connection.pool_stats(alias="default")`, which returns an
   `asyncopation.connection.PoolStats` with `in_use`, `idle` and `waiting`. `registry.pool_stats()` with its `loop` argument stays internal.*
   - *Synchronous: it reads counters, opens no pool and sends nothing. It is not exported at the root of the package, where the names are those of every project.*
   - *The pool of the running event loop only, so one process and one loop. All are 0 while that pool is not open and once `close()` closes it, which it does after
     its wait for the queries under way. Without a running loop it raises `RuntimeError`: zeros would look like an idle pool.*
   - *An alias that is unknown, has an unsupported ENGINE or settings that could not be prepared raises the `ImproperlyConfigured` that a query on it raises. Zeros would hide a typing mistake.*
   - *`waiting` is the number of tasks that asked for a connection and do not have it yet, on every driver. That corrects the marks of 2026-11-25 and 2026-12-27: `psycopg_pool` counts a
     task for which a connection is being opened as well. PostgreSQL differs with `CONN_HEALTH_CHECKS` only: a task does not count
     while `psycopg_pool` checks its connection, nor in the pause before the next try when checks fail (about 1 s, then longer), so after a failover the numbers can show an idle pool
     while queries wait. On MySQL, MariaDB and Oracle it counts; with `kill_on_cancel` (MySQL and MariaDB) also while the id of a new connection is read. The extra connection of `kill_on_cancel` (ADR-0003 Decision 7) is in none of the numbers.*
   - *`idle` is the open connections that nobody has. One that the server closed counts until a borrow finds it. The pools of MySQL, MariaDB and Oracle have no task in the background,
     so there one that was idle for longer than `max_idle` does too. They also forget a discarded connection at once, while `psycopg_pool` replaces it and counts it in `in_use` until then.*
   - *Under `rolled_back()` they are those of the real pool: one connection is in use, and the tasks that wait for their turn on it are not in `waiting`.*
   - *No `size` or `max_size`: the one is `in_use + idle`, the other a setting. A field can be added later, at the end and with a default, so the documents ask to read the fields by name and not to
     create or compare a `PoolStats`.*
7. **ASGI lifespan wrapper:** `asyncopation.connection.asgi.LifespanApp(django_asgi_app)` handles
   the `lifespan` scope (setup on startup, close on shutdown) and delegates `http` to Django.
   *Amended 2026-11-25 (#5, PR #52): the public surface is `LifespanApp(app)` only. It consumes
   the `lifespan` scope (startup calls `setup()` and reports `lifespan.startup.failed` on error;
   shutdown calls `close()` and reports `lifespan.shutdown.failed`, logging the exception) and
   never forwards it to the wrapped app, because Django's `ASGIHandler` cannot handle `lifespan`
   (it raises for any scope but `http`) so forwarding has no effect for the default use, and the
   default scope of `setup()` (aliases with a supported engine; Decision 3) removes the need for
   an `aliases` argument. Both can be added later without breaking callers. To combine the
   wrapper with other startup/shutdown work, call `asyncopation.setup()` / `asyncopation.close()`
   from your own lifespan handler.*
   *Clarified 2026-12-25 by [ADR-0018](0018-asgi-handler.md) (#119, PR #123): `LifespanApp` wraps the handler of
   `asyncopation.asgi.get_asgi_application()` as it wraps Django's.*
   *Amended 2026-12-30 (#160, PR #174): when `setup()` failed because of the project's password
   function, the `lifespan.startup.failed` message names only the error class (`the password
   function failed with <Class>`), never the provider's message; direct `setup()` callers still
   receive the original error object unchanged.*

## Consequences
+ No sync I/O on the SQL generation path, by construction. + One place owns pools.
- Two open paths (explicit and lazy) must stay identical. - Per-loop entries can leak pools if a
loop is discarded without `close()`; tests assert the registry is empty after teardown.
  *Amended 2026-11-25 (#5, PR #52): the registry drops the entries of closed loops (their pools
  cannot be closed any more) with an ERROR log, so a dead loop never blocks `configure()`; test
  teardown still fails on such a leak.*
- Users must add `asyncopation` to `INSTALLED_APPS` and wrap their ASGI app.

## Implementation note
*Amended 2026-11-25 (#5, PR #52).* Pool sizing (ADR-0001 Decision 8: provisional `min_size=1`,
`max_size=10`) is decided by benchmark in #8, not in the implementation of this ADR (*Amended 2026-12-25 (#8, PR #116): decided there,
the sizes stay*). Modules:
`connection.registry` (drivers by `(alias, loop)`, server info by alias, read-only `PoolStats`,
in-flight counters), `connection.engines` (per-ENGINE `prepare` / `probe` / `inject`, imports psycopg
lazily so `import asyncopation` and MySQL-only installs load no driver), `connection.lifecycle`
(`configure`, the single open path `ensure_driver`, `setup`, `close`), `connection.asgi.LifespanApp`
(consumes the `lifespan` scope, never forwarding it to the wrapped app: startup -> `setup()`,
failure -> `lifespan.startup.failed`; shutdown -> `close()`; everything else is delegated), `asyncopation.apps`. `setup()` is all or nothing for the running loop (a failing alias closes the ones already opened);
`configure()` is rejected while a driver is open *or opening*; `close()` closes every driver even when
one close fails (the first error is raised afterwards). Registry bookkeeping assumes one thread per loop; starting
several loops in several threads before `setup()` is best effort (equal probe results make the
race benign).

*Amended 2026-11-24 (#2, PR #46).*
- **Capabilities ownership (PostgreSQL).** `open()` connects once directly, reads `server_version`
  from that connection's startup parameters (no query) and builds the frozen `Capabilities`;
  `driver.capabilities` is the single owner of runtime facts and is available only while the
  driver is open (`RuntimeError` before `open()` and after `close()`). The Decision 2 probe (#3,
  once per alias) takes `server_version` / `pg_version` from the first opened driver's
  `Capabilities` and must not run a second source of truth; the registry builds the alias-level
  server info from it. For MySQL/MariaDB the asyncmy driver's `open()` builds `Capabilities` from its own
  connection and the `mysql_server_data` probe result must equal it (Validation).
- **Fail-fast open.** The direct connection in `open()` happens before the pool is opened (the pool object is constructed first, with `open=False`, only to validate its sizes).
- **Pool options and `CONN_HEALTH_CHECKS`** (validation rule, defaults, the extra round trip per
  borrow) are specified in ADR-0001 Decision 8 (implementation note).

## Validation
- integration: no `SynchronousOnlyOperation` and no sync connection opened during `as_sql()` after
  `setup()` (plan Phase 1 checklist item); the differential suite also runs with Django's sync
  `connect` patched to raise.
- integration: concurrent first queries without `setup()` run the probe exactly once.
- integration: a second event loop gets its own pool; server info is probed once per process.
- e2e: uvicorn lifespan opens and closes pools; pool stats are zero after shutdown.
- *Amended 2026-11-24 (#2, PR #46):* integration (MySQL/MariaDB, asyncmy driver issue):
  `Capabilities.server_version` equals the version derived by the `mysql_server_data` probe.
  *Amended 2026-11-25 (#7, PR #70):* the probe result equals Django's sync `mysql_server_data` field by field (including with an `init_command` that changes `sql_mode`); `Engine.probe` for MySQL runs no query (a fake driver proves it); zero sync connections during `as_sql()` after `setup()` on MySQL and MariaDB; `driver.close()` with a leaked borrow finishes within its bound.
- *Amended 2026-11-25 (#5, PR #52):* integration: `configure()` after the test database exists reflects its
  name, and is rejected while a driver is open; a failed first open stores no server info and is
  retried; `close()` leaves no registry entry and zero pool stats; `import asyncopation` imports no
  database driver (subprocess test).
- *Amended 2026-11-25 (#5, PR #52):* integration: an open after `DATABASES` changed (the test runner's `NAME` rename) fails closed until `configure()` is called again; the pool is verified closed through `pg_stat_activity` (a unique `application_name`), not through the registry alone; `configure()` survives a bad alias and a missing driver library; a close waits for an open in progress and closes its driver.
- *Added 2027-01-01 (#177):* MySQL/MariaDB `open()` with a local socket that stalls at each login point fails with `OperationalError(2013)` within the limit, closes every connection and leaves no open driver; the next `setup()` works; a caller's cancellation or enclosing `asyncio.timeout` propagates; `setup()` and the lazy first query are bounded (`tests/unit/drivers/test_mysql_login_timeout.py`).
- *Added 2026-12-01 (#7, PR #96):* integration on MySQL and MariaDB too: a second event loop gets
  its own driver and both entries are listed while it is open, the probe runs once per process
  across loops, the registry's server info equals the `server_data` the driver's `open()` read,
  `configure()` reflects the test database name and raises `RuntimeError` while a driver is open,
  and the driver reaches the test database (`tests/integration/connection/test_lifecycle_mysql.py`).
  The zero sync connections after `setup()` have a positive control there: a cursor asked of the
  injected MySQL wrapper is counted (a MySQL wrapper never injected has no `mysql_server_data` to
  read with a query, unlike PostgreSQL's `pg_version`). e2e: the lifespan tests
  (`tests/e2e/test_lifespan.py`) run on every backend, CI included; the harness counts the server's
  sessions through `pg_stat_activity` (an `application_name`) on PostgreSQL and, on MySQL / MariaDB,
  through the processlist sessions of a database user created for that server alone.
- *Added 2027-01-02 (#194, PR #205):* unit: the public function for the default and a named alias, every refused alias, no running loop, a pool that is not open (and stays so), closing and closed,
  another loop, and no driver imported. Integration on every backend, with the same numbers: one of two connections lent, a task that waits for the only connection, the first
  connection while it is being opened (held up at its password function), and `rolled_back()` (`tests/integration/connection/test_pool_stats.py`).
