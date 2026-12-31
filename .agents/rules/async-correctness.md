---
description: Event-loop safety, connection ownership, cancellation and concurrency rules
paths:
  - "src/**"
---
# Async correctness rules

1. **Never block the loop.** No sync I/O in coroutines - including Django calls that may
   lazily open a sync connection (`connection.features`, `pg_version`, `mysql_server_data`).
   If Django code you call might touch a connection, route it through the compile-only wrapper
   (ADR-0008: `compile_scope` swaps it into `connections[alias]` synchronously; never `await` inside).
   One known exception: python-oracledb resolves the host name with a blocking call when it opens a connection, and reads
   `tnsnames.ora` when `NAME` is a TNS alias (ADR-0024, Consequences).
2. **Ownership through `contextvars`, never thread-locals.** A task inherits a *copy* of the
   context; children spawned by `asyncio.gather`/`TaskGroup` see the parent's values. Coroutines
   may also *share* one Context: Django's `Signal.asend` runs every async receiver of one send in
   one Context and copies it back into the caller's, and code that copies a Context and writes
   the copy back later (a nested `asend`, asgiref's `sync_to_async`, i.e. every Django native
   `a*` call) can overwrite a contextvar of a coroutine sharing that Context with a stale value.
   So a contextvar update reads the current value when it sets it, never a value read before an
   `await`; a check made before an `await` (is the alias already pinned?) is made again after
   it; and state a task must not lose is also kept outside the contextvar, keyed by the task's
   Context, the contextvar only making it visible to other tasks (`pin()`'s owner table,
   ADR-0001 Decision 3). One receiver's pin is visible to its siblings (ADR-0013 Decision 10).
   The ADR-0005 scoped hooks (`observe()`, `intercept()`, `capture_queries`) follow it too:
   `connection/hooks.py` keeps each open registration per Context and `active()` puts a dropped
   one back (Decision 6).
3. **One connection = one in-flight query.** Outside a transaction borrow a pooled connection
   per query and return it in `finally`/`async with` (buffered results: release before
   materialization). Inside `async_atomic` the connection is pinned to the task that opened it;
   use from any other task, or re-entrant use while a statement/stream is in flight, raises
   `ConcurrentQueryError` - never serialize with a lock. A pin opened inside an async generator
   (not one driven by `asynccontextmanager`) serves only that generator's body: while it is
   suspended, use raises too, and so does a step of that generator run by another task (ADR-0001
   Decision 3 amendments). The pinned executor is invalidated on
   exit (use afterwards raises), a pin counts as one in-flight unit, an executor starts its unit
   right after `ensure_driver` returns (no `await` between) and finishes it exactly once, and
   closing a stream is exempt from the owner check. A cancelled statement inside a transaction
   marks it broken (`TransactionManagementError`), which is reported before the busy refusal. Two
   calls may run beside an open stream: on a driver that reports
   `rollback_discards_open_streams`, the ROLLBACK passthrough (outermost ROLLBACK, or the end of a
   guarded wait for another task's stream close), which the driver serves without reading or
   writing while that close drains (ADR-0001 Decisions 7 and 10b); and the connection's return to
   the pool while a close whose wait the pin exit gave up is still under way, which aborts a
   connection another task still drains instead of reading it too (ADR-0003 Decision 5 (e)). No counter lives in a contextvar; the pinned
   executor sits in a contextvar mapping that is replaced, never mutated. Follow ADR-0001
   (`docs/adr/0001-connection-ownership.md`); do not invent a new strategy.
4. **Cancellation safety.** Every acquire has a matching release on `CancelledError`, including
   an acquire that completes after the caller was cancelled. A connection whose statement was
   cancelled mid-flight is discarded or reset, never returned as-is; inside a transaction it marks
   the transaction broken. Never swallow `CancelledError`. A core's cleanup (`core.close()` in
   the runner) never replaces the original exception: an Exception it raises, ScopeContextError
   included, is attached as a note; a BaseException from it, and an error entering or leaving the
   runner's own compile_scope, propagate. Elsewhere a cleanup call either does not raise in
   practice (psycopg close(), pool putconn() / close()) or its error is suppressed or logged,
   never raised over the original. A stream close that fails after the stream's body failed is a
   note on the body's exception (any exception but `GeneratorExit`: a `CancelledError`,
   `KeyboardInterrupt` or `SystemExit` too), and a ROLLBACK passthrough that fails
   while a cancellation propagates is a note on the cancellation (ADR-0001 Decision 7 (2), (5)).
   The one exception: a shared `AsyncAtomic` (entered more than
   once) refuses an exit from a task that holds none of its records, or whose frame entered another
   task's record (that task's generator closed here), with `RuntimeError`, which
   replaces the exit's exception (usually a finalizer's `GeneratorExit`; ADR-0011 Decisions 5
   and 9).
5. **No hidden global state.** Drivers and pools live in the registry keyed by `(alias, loop)`
   and are created inside the running loop; server info is probed once per alias. Never create
   pools at import time, never store them in a contextvar (ADR-0004).
6. **Structured concurrency.** Prefer `asyncio.TaskGroup`; never fire-and-forget tasks.
   Four exceptions; another one needs an ADR-0004 amendment. (a) The `kill_on_cancel` worker of the asyncmy driver
   (`drivers/mysql/kill.py`), started in `open()` in an empty Context, ended and awaited in `close()`, using only its
   own connection. (b) The Oracle driver runs each call that waits for the server in a task of its own
   (`drivers/oracle/session.py`), because python-oracledb does not end a cancelled call while the server waits. Start
   them only through `Calls`, which keeps each one until it ends, reads its error, and is waited for in `close()`; wait
   with `asyncio.wait()`, never `shield()` or `wait_for()` (ADR-0024 Decision 7). (c) In tests only: the driver of
   `rolled_back()` runs each call in a task that it always waits for (`testing/rollback_driver.py`, ADR-0025).
   (d) The MySQL/MariaDB and PostgreSQL drivers close a pool whose startup failed in a task of their own
   (`drivers/mysql/driver.py::_close_pool`, `drivers/postgresql/driver.py::_close_failed_pool`), always awaited
   before `open()` returns and shielded from cancellation; the MySQL/MariaDB drain waits up to 5 s, then cancels the
   drain and awaits its cancellation before closing what remains abruptly (not a hard bound). Instrumentation observers are synchronous; apart from (b) and (c) (and (d) during a failed open), nothing in the hot path
   schedules tasks (ADR-0005).
7. **Resource leaks are bugs.** Cursors, server-side cursors and pooled connections are always
   closed via `async with`. Tests should assert pool stats where practical.
8. **Errors map to Django's.** Drivers translate exceptions into `django.db` exception classes
   (`IntegrityError`, `OperationalError`, ...) with `DatabaseErrorWrapper` semantics so user code
   behaves the same as with the sync ORM (ADR-0003). A function that raises an error it was given
   drops its references to it (`finally: del exc`): the frame is in the error's traceback, so a
   reference left there is a cycle that keeps the caller's frames alive (ADR-0003 Decision 4).
