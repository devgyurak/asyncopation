# ADR-0001: Connection ownership - per-query borrowing + transaction pinning

- Status: Accepted
- Date: 2026-11-24
- Deciders: maintainer (@devgyurak)
- Architect review: APPROVE WITH CHANGES (2026-11-24); required changes incorporated
- Amended: 2026-11-24 (#2, PR #46) - Decision 8: pool options are `OPTIONS["pool"]` (validation rule, `None`/`True`/`False` all mean defaults, size defaults: a missing `max_size` becomes `max(10, min_size)`, `min_size > max_size` raises `ValueError` from `open()`) and `CONN_HEALTH_CHECKS` behaviour (implementation note); approved by: maintainer (@devgyurak), 2026-11-24 in the PR #46 review; architect verdict: AMEND OK WITH CHANGES (architect review 2026-11-24, changes applied)
- Amended: 2026-11-25 (#5, PR #52) - Decision 8 (pool sizing defaults are decided by benchmark in #8, not in the ADR-0004 implementation issue; the provisional `min_size=1`, `max_size=10` stay); approved by: maintainer (@devgyurak), 2026-11-25 in the PR #52 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-11-25, changes applied)
- Amended: 2026-11-25 (#5, PR #61) - Decision 3 (D1: one public exception in `asyncopation.errors`, three messages; `pin`, `PinnedExecutor` and the owner/re-entrancy/closed checks), Decision 4 (a same-alias pin from a non-owner task raises with its own message), Decision 6c (D2: a broken transaction raises Django's `TransactionManagementError`; the pool drops the closed connection), new Decision 10 (D3: a pin is one in-flight unit; D4: transaction-control passthroughs without policy) and Validation; approved by: maintainer (@devgyurak), 2026-11-25 in the PR #61 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-11-25, changes applied)
- Amended: 2026-11-25 (#7, PR #70) - Decision 8 (MySQL/MariaDB pool implementation note: options live in `DATABASES[alias]["ASYNCOPATION"]["pool"]`, the acquire timeout and waiting counter are added around asyncmy's pool, bounded close, `max_waiting` and `CONN_HEALTH_CHECKS`/`CONN_MAX_AGE` behaviour), Validation; approved by: maintainer (@devgyurak), 2026-11-25 (issue #7a design session); architect verdict: APPROVE WITH CHANGES (architect review 2026-11-25, changes applied); later rewrites of L197-219 (the Decision 8 MySQL/MariaDB note) and L293 (Validation) (L164-186 and L252 at 76b2218, before the PR #88 rebase) re-confirmed by maintainer (@devgyurak), 2026-11-30 in the PR #70 review
- Amended: 2026-11-26 (#7, PR #70) - Decision 8 (MySQL/MariaDB transaction note points to the ADR-0003 Decision 5 amendment: `SET autocommit = 0` after a server-ended transaction, a failed `COMMIT` / `ROLLBACK` / autocommit restore discards the connection); approved by: maintainer (@devgyurak), 2026-11-30 in the PR #70 review; architect verdict: AMEND OK WITH CHANGES (architect review 2026-11-26, changes applied)
- Amended: 2026-11-30 (#19, PR #78) - Decision 7 (`async_atomic` closes a stream still open before the block's closing statement, ADR-0011), Decision 10b (the executor enforces one flag of the `async_atomic` policy: the `PinnedExecutor.transaction` slot typed by a read-only `TransactionState` Protocol (`needs_rollback`, `rollback_exc`), the `needs_rollback` gate on statements, streams and savepoint calls but not on `begin` / `commit` / `rollback`, public `check_owner()` and `close_streams()`; the policy itself is ADR-0011) and new Validation items; approved by: maintainer (@devgyurak), 2026-11-30 in the PR #78 review (direction chosen by the maintainer 2026-11-30 on #19); architect verdict: APPROVE (architect review 2026-11-30, final PR #78 text)
- Amended: 2026-11-30 (#19, PR #88) - Decision 3 (a pin opened inside an async generator is usable only while that generator runs, ADR-0011 Decision 5 amendment; only the pin's creator is recorded, so a nested block held by a generator goes through ADR-0011 Decision 6; the frame walks stop at the current task's coroutine frame (a task whose coroutine has no `cr_frame` walks the whole stack)), Decision 10b (`check_owner()` includes that check) and Validation; approved by: maintainer (@devgyurak), 2026-11-30 in the PR #88 review (direction chosen by the maintainer 2026-11-30 on the #19 implementation review); architect verdict: APPROVE WITH CHANGES (architect review 2026-11-30 of the generator-held pin guard, 6 changes applied; the bounded frame walk and the `cr_frame` limit: APPROVE WITH CHANGES, changes applied)
- Amended: 2026-11-30 (#7, PR #70) - Decision 6c (a cancelled autocommit statement is cancelled and rolled back by the driver on PostgreSQL; on MySQL / MariaDB asyncmy discards the connection and the server keeps running the statement, ADR-0003 Decision 7; the cancel itself does not break the executor, but a later statement in the same `pin()` outside a transaction raises `InterfaceError` on MySQL / MariaDB, and a later `begin()` there breaks the executor; maintainer decision 2026-11-30: a documented limit of 7a, revisited before anything pins outside a transaction where users reach it, including #19's raw `pin()` block), Validation (new item); approved by: maintainer (@devgyurak), 2026-11-30 in the PR #70 review; architect verdict: APPROVE (architect review 2026-11-30, round 13 of PR #70)
- Amended: 2026-12-01 (#7, PR #96) - Validation (new item: the executor integration items, and the live tests of Decision 6c's lost connection and Decision 10a, run on PostgreSQL, MySQL and MariaDB; the one backend difference is Decision 6c); approved by: maintainer (@devgyurak), 2026-12-01 in the PR #96 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-12-01, changes applied)
- Amended: 2026-12-01 (#22, PR #90) - Decision 3 (the owner finds its own open pins through a table keyed by its task's Context, not only through the contextvar mapping, which a coroutine sharing its Context can drop or replace by writing back a stale copy - Django's `Signal.asend` runs every async receiver of one send in one shared Context, asgiref's `sync_to_async` copies and restores the Context; `pin()` adds its entry to the mapping current after its awaits and refuses an open pin of the alias held by a task sharing its Context, found in that table; `current_executor` returns, when the mapping misses, the owner's own pin (put back) or a sibling's (refused) and prefers the owner's own pin over another task's entry; `adelete()`'s sends put the caller's Context pins back before the send and merge after it, keeping a pin closed before the send and an inherited one; the mapping keeps making a pin visible to other tasks; limits for tasks created in a drop window and for closed pins written back, ADR-0013 Decision 10), Decision 2 (pointer) and Validation; approved by: maintainer (@devgyurak), 2026-12-01 in the PR #90 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-12-01 of the final PR #90 text after the third independent review of the stack (D2), checked against PR #93's `connection/executor.py` and `engine/runner.py` at bd395b4: the owner table keyed by the owner task's Context and its later changes - a sibling's pin found on a mapping miss returned and refused by its owner check, a pin inherited from another Context kept across a send, the pre-send repair of the caller's Context pins (c1) and the owner's own pin preferred over another task's open entry (c2); 5 required changes applied; replacing the earlier verdicts of 2026-12-01 on the PR #90 wording, the same-alias re-check (N1) and the owner lookup by task (R1); final text confirmed 2026-12-01 after the fourth independent review (a1: `request_started.asend` awaited in the task that then runs the request, checked against Django 6.1's `ASGIHandler.handle` and `_run_parallel`, the revived pin failing queries until the request's task opens a block on the alias; e2: a closed pin raises for any task but its owner): APPROVE)

## Context
Django's connections are thread-local (plan §1.3). Asyncopation replaces them with
`contextvars` (plan §4.2). Child tasks created by `asyncio.gather` / `TaskGroup` copy the parent
context, so a connection stored in a contextvar would be shared by concurrent tasks, and a single
psycopg/asyncmy connection cannot run two queries concurrently. psycopg 3's `AsyncConnection`
serializes concurrent use internally (an accidental lock); asyncmy does not guard at all and
desyncs its protocol.

Prior art (details in [design/software-architecture.md](../design/software-architecture.md)):
- encode/databases stored the connection in a ContextVar; gathered children shared it and failed
  with "another operation is in progress" until it switched to task-keyed connections (PR #546).
- EF Core, Hibernate Reactive and SQLx forbid concurrent use of one session/connection and report
  it as a programmer error. Only Ecto serializes, and only in an explicit shared mode.
- Tortoise ORM serializes queries on a transaction connection with an `asyncio.Lock`.
- Django core's async work (ticket #35629, PRs #18408 / #19576) and django-async-backend pin one
  connection per task per alias; there is no per-query borrowing.

## Options
### A - One connection per context, serialized with a lock
+ simple, few connections. - no parallelism inside a request; deadlock risk with nested awaits.

### B - Borrow per query outside transactions
+ real parallelism for `gather`. - one pool checkout per query; read-your-writes only via commit.

### C - Pin a connection inside a transaction
+ transactional semantics. - other tasks touching the transaction must be serialized or rejected.

### C1 - Pinned connection: serialize other tasks with a lock (Tortoise)
+ `gather` inside a transaction "just works". - hides a programmer error, statement order becomes
scheduler-dependent, nested awaits can deadlock.

### C2 - Pinned connection: reject use from other tasks (EF Core, Hibernate Reactive, SQLx)
+ deterministic statement order, fails fast with an actionable message, identical behaviour on
psycopg and asyncmy. - work inside `async_atomic` must stay in the task that opened it.

## Decision
**B + C with C2.**

1. **Borrowed executor.** Outside `async_atomic`, every query borrows a pooled connection. For
   buffered results the connection is released after the fetch and before materialization.
2. **Pinned executor.** The outermost `async_atomic` pins one connection in a contextvar and
   records `asyncio.current_task()` as its owner. Both executors implement one protocol.
   *Amended 2026-12-01 (#22, PR #90): the owner also finds its own open pins through a table keyed
   by its task's Context (Decision 3).*
3. **Owner rule.** Any use of a pinned executor from a task other than its owner raises
   `asyncopation.ConcurrentQueryError`. Re-entrant use within the owner task while a statement or
   stream is in flight also raises. Message: "queries inside async_atomic must run in the task that
   opened it; move concurrent work outside the transaction". The error subclasses `RuntimeError`,
   not `DatabaseError`, so retry loops that catch database errors do not swallow a programmer
   error. A counter in a contextvar is not used: gathered children copy the context.
   *Amended 2026-11-25 (#5, PR #61) - implementation note (D1):* the exception is
   `asyncopation.errors.ConcurrentQueryError` (a module that imports nothing, so `import asyncopation`
   exposes it without loading Django or a driver) re-exported as `asyncopation.ConcurrentQueryError`.
   One class covers three cases that differ only in message: use from a non-owner task (the message
   above), re-entrant use while a statement or stream is in flight, and any use after the pin block
   exited. The owner is stored as a weak reference to the task; a missing task is a non-owner. The
   pinned executor lives in a contextvar *mapping* (alias -> executor) that is replaced on entry and
   on exit, never mutated; exit removes only its own entry from the *current* mapping (no reset
   token: the block may exit in another Context, e.g. an async generator finalized by another task,
   and a restored copy would revive or drop other pins' entries). A closed executor stays visible to
   child tasks that copied the context (they get the error); `current_executor` hands the owner
   task a borrowed executor again once its own block has ended.
   *Amended 2026-11-30 (#19, PR #88) - a pin held by a suspended async generator:* an async
   generator shares the context of the task that iterates it, so a pin its body opened stays in that
   task's context while the generator is suspended - after `async for ... break` the task's later
   statements, blocks and `on_commit` calls would run in the generator's transaction, which its
   finalizer later rolls back (sync Django closes such a generator at once by reference counting).
   So `pin()` records the innermost async generator among its callers - skipping generators driven
   by `contextlib.asynccontextmanager`, whose suspension inside an `async with` body is intended - as
   the identity and code of its frame (not the frame itself, which would keep its locals alive).
   While that frame is not on the current call stack, every use of the executor that passes the
   owner check (statements, streams, savepoints, transaction control, `check_owner()` for
   `on_commit`, and re-pinning the alias) raises `ConcurrentQueryError` with a message of its own
   that names `contextlib.aclosing`; the generator's own exit (it resumes the frame) is unaffected.
   This includes the body of an `async for` over the generator, which sync Django runs in the
   generator's transaction (ADR-0011 divergence). The exemption matches the code of `contextlib`'s
   `_AsyncGeneratorContextManager.__aenter__` / `__aexit__` only; that code also runs for
   `AsyncExitStack.enter_async_context` and FastAPI yield dependencies. Generators driven by any
   other wrapper (third-party equivalents, subclasses that override these methods) count as held
   and fail loudly. Only a pin's creator is recorded: when a generator holds a *nested* block, the
   iterating code runs inside the generator's savepoint until the enclosing block exits, which
   then rolls back and raises (ADR-0011 Decision 6). The walk stops at the current task's
   coroutine frame: below it run the loop or, for an eager task (`asyncio.eager_task_factory`)
   started inside a generator, the code that created the task. A task whose coroutine has no
   `cr_frame` (a task running an `async_generator_asend` / `athrow`, or a coroutine of a compiled
   extension) walks the whole stack, so an eager one of those created inside a generator is still
   refused its own block (fails loudly). The walk relies on CPython's
   `sys._getframe` and on `f_back` linking a running generator frame to the frame that resumed it.
   The identity is valid while the frame lives: an executor that outlives its holder frame (a
   shared `async_atomic` instance refusing the generator's exit, ADR-0011 Decision 5) is marked
   held for good; a generator collected without running its exit at all (no loop finalizer) is a
   residual risk of identity reuse. The cost is one walk of the caller frames per new pin
   (`sys._getframe` creates the frame objects along it) and, only for a generator-held pin, one
   walk per use (a refusal walks the whole stack, on the error path only).
   *Amended 2026-12-01 (#22, PR #90): the owner finds its own open pins through a table keyed by
   its task's Context, not only through the contextvar. `pin()` records each executor it opens in
   a module table keyed by the `id()` of the owner task's Context (tasks sharing one Context share
   an entry, which holds at most one open pin per alias) and verified against the executor's weak
   owner reference, whose task must run in that Context (the merge after a send compares the
   Context itself, through a weak reference kept on the executor; a reused id never matches; neither a
   task, a Context nor an executor is referenced strongly, ADR-0011 Decision 5); the block's exit
   removes it, in whichever Context the exit runs. Code that copies a Context and later writes the
   copy back - Django's `Signal.asend` (`_restore_context`), asgiref's `sync_to_async` - would
   otherwise drop the entry of a coroutine sharing that Context (Django runs every async receiver
   of one send in one shared Context) and run its statements on a borrowed connection outside its
   transaction, or put a closed entry back. `current_executor` looks in the mapping first; when the
   mapping has no open pin of the alias, it returns the open pin the table holds for the current
   task's Context - the task's own (open, or given up by `close()`), put back into the mapping, or
   a sibling's, whose owner check refuses the use instead of borrowing - and when the mapping holds
   another task's open pin, it still prefers the task's own open pin from the table. `pin()` asks
   the table first (a nested block reuses the task's own pin and puts it back), and refuses, with
   `ConcurrentQueryError`, an open pin of the alias the table holds for another task of its
   Context (which a write-back cannot hide) before its awaits (`ensure_driver`, the pool checkout)
   and again after them, together with a live entry of the alias in the mapping current then, to
   which it adds its own entry ("replaced on entry and on exit" now also "and on repair"). The
   mapping keeps its role of making an open pin visible to tasks that copied the context and to
   coroutines sharing it (they get `ConcurrentQueryError`, Decisions 3 and 5). The signal sends of
   `adelete()` first put the open pins of the caller's Context back into its mapping (so the
   receivers' copy carries them; `run_core` keeps its executor, so a core never repairs the
   mapping through its own statements), and after the send merge the caller's mapping
   ([ADR-0013](0013-async-collector-and-adelete.md) Decision 10): pins of the caller's Context
   closed during the send are removed, open ones kept or put back, and a pin closed before the
   send, or inherited from another Context (closed before or during the send: its later use still
   raises for any task but its owner, Decision 5), kept. Limits: a task the owner creates after its entry was dropped and
   before the next repair (its next statement through `current_executor`, block, `on_commit`, or
   signal send of `adelete()`) borrows; a closed pin written back into a Context cannot be told
   from one a child inherited (Decision 5), so a later query on that alias in that Context raises
   `ConcurrentQueryError` - after any `Signal.asend` or `sync_to_async` that is not one of
   `adelete()`'s sends, including Django's own: the ASGI handler awaits `request_started.asend`
   in the task that then runs the request, so a pin revived there fails the request's queries on the alias until the request's task opens a block on that
   alias (the block replaces the entry and its exit removes it). Cost (bytecode instruction counts, paired, measured for PR #93 and recorded in
   its description): about 5-10 instructions per statement with no pin open in the process;
   about 30 per statement inside a pin (the owner check); while another task holds a pin, about
   55 per unpinned statement (0.3-0.7% of a no-I/O read); about 220 more per outermost block
   entry and exit, about 320 for a block with one nested block (tracking, the sibling check);
   about 180 per signal send of `adelete()` with receivers (the repair and the merge; about 5.6%
   of the instructions of a 124-row cascade with receivers, 248 sends, of which the pre-send
   repair adds 1.7%).*
4. **Nested blocks.** `async_atomic` on the same alias in a non-owner task raises (it never opens an
   independent transaction on another connection; *amended 2026-11-25 (#5, PR #61): `pin()` raises
   `ConcurrentQueryError` with its own message*). `async_atomic` on a different alias is
   independent and allowed.
5. **Invalidation on exit.** When the outermost block exits, the pinned executor is marked closed;
   any later use (e.g. from a task created inside the block that still holds a copy of the context)
   raises instead of touching a connection that is back in the pool.
6. **Cancellation.**
   a. If a pool acquire completes after the caller was cancelled, the connection is returned.
   b. A connection whose statement was cancelled mid-flight is discarded (asyncmy) or cancelled and
      rolled back (psycopg) - never returned in an unknown state.
   c. Inside `async_atomic`, a cancelled statement marks the transaction broken: later statements
      raise and exit discards the connection.
      *Amended 2026-11-25 (#5, PR #61) - implementation note (D2):* the executor tracks an open
      transaction from the `begin()` passthrough. Any statement, stream open/read/close or
      transaction-control call (including `BEGIN` and `COMMIT`) cancelled while one is open, and a
      lost connection (`driver.is_disconnect`) while one is open, mark the pinned executor `broken`.
      Every later statement and every transaction-control call except `rollback()` raises
      `django.db.transaction.TransactionManagementError` (the exact type Django's sync `atomic`
      raises for a broken transaction; it is re-exported by `asyncopation._django.transaction`, the
      one name of `django.db.transaction` the guards let through). `rollback()` on a broken executor
      is a no-op that never raises for the broken state (the owner and closed checks still apply),
      so cleanup code cannot replace the error that broke the transaction. The connection itself is
      already closed by the driver (ADR-0003 Decision 7); pin exit does not touch it and the pool
      drops it. A cancelled statement without `begin()` (autocommit) is not broken: the driver
      cancels and rolls back (a cancelled `BEGIN` does mark the executor broken, because the driver
      may already have discarded the connection; a cancelled autocommit stream leaves the driver to
      discard it, and the executor never saw a transaction). A cancelled `COMMIT` leaves its outcome
      unknown and also marks the executor broken. *Amended 2026-11-30 (#7, PR #70): "the driver
      cancels and rolls back" holds for PostgreSQL; asyncmy (MySQL / MariaDB) discards the
      connection and the server keeps running the cancelled statement, so a cancelled autocommit
      write may commit (ADR-0003 Decision 7). The cancel itself does not break the executor (no
      `TransactionManagementError`), but inside a `pin()` with no open transaction the asyncmy
      connection is gone: a later statement in the same pin raises `django.db.InterfaceError`, and a
      later `begin()` raises it too and marks the executor broken, so every statement after it
      raises `TransactionManagementError` although no transaction is open; psycopg keeps the pinned
      connection usable. Leave the pin and enter a new one (pinned by
      `test_a_pin_loses_its_connection_after_a_cancelled_read` and
      `test_a_begin_after_a_cancelled_read_breaks_the_pin` on MySQL / MariaDB,
      `test_a_pin_keeps_its_connection_after_a_cancelled_read` and
      `test_a_begin_after_a_cancelled_read_keeps_the_pin` on PostgreSQL, in
      `tests/integration/test_read_api_differential.py`, and
      `test_a_lost_connection_at_begin_breaks_the_pin` in
      `tests/unit/connection/test_executor_transactions.py`). This is a documented limit of 7a
      (maintainer decision 2026-11-30): `pin()` is not public API. Revisit it before anything pins
      outside a transaction where users reach it, including #19's raw `pin()` block around
      `async_atomic` (ADR-0011 Decisions 4 and 10): one behaviour on both backends (executor
      detection with one error, or a discard on cancel everywhere) is then that change's decision.*
7. **Streams (`aiterator`).** Streams are closed with `async with` or `aclose()`. Inside a
   transaction they use the pinned connection, so another query while a stream is open raises
   (rule 3) - a documented usability cost, chosen for identical behaviour on PostgreSQL and
   unbuffered MySQL. Closing a stream is exempt from the owner check (async-generator finalizers
   run in another task), and `async_atomic` exit closes any stream still open on its connection.
   Reading a stream after its transaction ended raises.
   *Amended 2026-11-30 (#19, PR #78): `async_atomic` closes the streams still open on its
   connection (`PinnedExecutor.close_streams()`) before the exiting block's RELEASE SAVEPOINT,
   ROLLBACK TO SAVEPOINT or COMMIT, so an open stream never makes them fail (the busy rule refuses a
   SAVEPOINT while a stream is open, so every stream open at such an exit was opened inside the
   exiting block, possibly in a nested block without a savepoint); an outermost ROLLBACK closes them itself, and pin exit still closes any
   stream left (ADR-0011 Decision 3).*
8. **Pools.** Driver pool defaults, configurable per alias in `DATABASES[alias]["OPTIONS"]`; acquire
   timeout raises `django.db.OperationalError`. Sizing defaults are fixed and benchmarked in #8
   (*Amended 2026-11-25 (#5, PR #52): moved from the ADR-0004 implementation issue to #8, which needs the
   read path of #6*).
   *Amended 2026-11-24 (#2, PR #46) - implementation note:* the PostgreSQL driver reuses
   `DATABASES[alias]["OPTIONS"]["pool"]`: `OPTIONS["pool"]` accepts `None`, `True`, `False` or any
   mapping of `psycopg_pool` `AsyncConnectionPool` keyword arguments (`min_size`, `max_size`,
   `timeout`, `max_lifetime`, ...). `None`, `True` and `False` all mean "use the defaults"
   (provisional `min_size=1`, `max_size=10` until the #8 benchmark *Amended 2026-11-25 (#5, PR #52): the benchmark moved from the ADR-0004 implementation issue to #8*): the async
   side always pools, a deliberate divergence from Django, where `pool=False` means no pool, and the
   driver ignores `CONN_MAX_AGE`. Other types, unknown keys, `close_returns` unless it is exactly
   `False`, and the keys `name`, `configure`, `kwargs`, `conninfo` and `open` (the driver passes
   those itself) are rejected with `ImproperlyConfigured`; `OPTIONS["cursor_factory"]` (not a pool
   key) is still rejected by name. `min_size` and `max_size` must be integers (`max_size` may be
   `None`), `max_waiting` an integer >= 0, `num_workers` an integer >= 1, and `timeout`,
   `max_lifetime`, `max_idle` and `reconnect_timeout` an `int` or `float`; a `bool` is never
   accepted for any of them. `connection_class` is allowed only as a subclass of
   `psycopg.AsyncConnection` - the key must be absent otherwise, and `None` is rejected like any
   other bad value; any other callable value is rejected too (sync hooks do not fit an async pool).
   An explicit `check=None` switches the `CONN_HEALTH_CHECKS` check off. A size the user gives is
   never corrected (a missing `max_size` defaults to `max(10, min_size)`), so `min_size > max_size`
   is not fixed up: `psycopg_pool`'s builtin `ValueError` is raised from `open()` before any
   connection is made (an explicit exception to ADR-0003 Decision 4, which covers database errors;
   this is a configuration error).
   Side effect: Django's own sync backend reads the same key and would also enable its sync pool
   for that alias (`CONN_MAX_AGE` must then stay 0, otherwise Django raises
   `ImproperlyConfigured`). With `CONN_HEALTH_CHECKS` true the driver passes `psycopg_pool`'s
   `check_connection`, which costs one extra round trip per borrow (same meaning as Django's
   pool; referenced from ADR-0004).
   *Amended 2026-11-25 (#7, PR #70) - implementation note, MySQL/MariaDB:* asyncmy's pool has neither an acquire timeout
   nor a waiter count, so the driver wraps `pool.acquire()` in `asyncio.timeout(timeout)` (default
   30 s) and raises `django.db.OperationalError` on expiry (the first path of this Decision), keeps
   its own `waiting` counter (acquires in progress, which includes a task still opening a
   connection; PostgreSQL counts queued requests only) and reports `in_use = size - freesize`.
   Without a task boundary between `_used.add()` and the return, a timeout can never land after a
   connection was checked out, so none leaks; no `wait_for`, `shield` or `create_task` is used. The
   pool options are **not** in `OPTIONS` (Django's MySQL backend forwards every `OPTIONS` key to
   `MySQLdb.connect`, so a `pool` key would break the sync backend on the same alias) but in
   `DATABASES[alias]["ASYNCOPATION"]["pool"]`, a top-level key Django ignores: `min_size`,
   `max_size`, `timeout`, `max_waiting`, `max_idle` (asyncmy `minsize`, `maxsize`,
   `pool_recycle`: whole seconds, an integer >= 1; asyncmy replaces a connection idle that long,
   which is not a total lifetime like PostgreSQL's `max_lifetime`); PostgreSQL rejects the key; unknown keys, bad types and `min_size > max_size` raise `ImproperlyConfigured`.
   `OPTIONS` itself is validated against `asyncmy.connect`'s signature (unknown keys, such as
   mysqlclient-only ones, raise `ImproperlyConfigured`; `stmt_cache_size > 0` is rejected because
   asyncmy's prepared-statement path ignores `conv`). `driver.close()` is `pool.close()`, a bounded
   `wait_closed()`, then `terminate()`. Transactions: `begin()` is `BEGIN` on an autocommit connection; when the server ends the transaction itself (deadlock rollback, DDL implicit commit) the next statement starts a new one, like Django's `autocommit = False` (ADR-0003 Decision 5). *Amended 2026-11-26 (#7, PR #70): that is now done as described in the ADR-0003 Decision 5 amendment of that date (after a server-ended transaction the session switches to `SET autocommit = 0`, restored on commit, rollback and release; the next statement is not a second `BEGIN`; a failed `COMMIT`, `ROLLBACK` or autocommit restore discards the connection).* A statement cancelled in flight makes asyncmy close that
   connection (the server keeps running the query: asyncmy sends no `KILL`), so a cancel costs a
   reconnect. When `waiting` has reached `max_waiting` the next acquire raises
   `django.db.OperationalError` at once (as PostgreSQL's too-many-requests error is mapped). `CONN_MAX_AGE` is ignored (the async side always
   pools; `max_idle` maps to `pool_recycle`); with `CONN_HEALTH_CHECKS` true a borrowed connection is
   checked with `ping(reconnect=False)` and a failed one is discarded and replaced by another acquire within the same
   timeout. Sizing defaults stay with #8.
9. **Sync code in the same request.** Sync receivers called directly from our coroutines raise
   `SynchronousOnlyOperation`. Code run in a thread (`Signal.asend` sync receivers, user
   `sync_to_async`) uses Django's own sync connection: it is not part of the `async_atomic`
   transaction, cannot see its uncommitted writes and can block on row locks it holds until the
   lock-wait timeout. Documented limitation.

10. **Pin accounting and transaction control** (*added 2026-11-25 (#5, PR #61)*).
    a. (D3) A pin counts as one in-flight unit (`registry.statement_started` /
       `statement_finished`) for its whole lifetime; statements inside it do not count again, so
       `close(timeout)` waits for open pin blocks and open streams up to its timeout and then closes
       anyway. A pin that outlives the timeout is marked closed when `close()` closes the drivers
       (the registry tracks open pinned executors per `(alias, loop)` in a `WeakSet`): its next
       statement or transaction-control call raises `ConcurrentQueryError` ("the drivers were
       closed by close()"; `current_executor` keeps returning the pin to its owner for as long as the
       block is open, so nothing silently runs outside the transaction), and leaving the block
       closes its connection (also a pin whose connection arrived after `close()` passed). An executor calls
       `ensure_driver` first and starts its unit right after it returns, with no `await` in between
       (`statement_started` has no closing check); the borrowed executor counts from before the pool
       acquire to after the release, and a stream for its whole lifetime.
    b. (D4) `PinnedExecutor` passes `begin` / `commit` / `rollback` / `savepoint` /
       `release_savepoint` / `rollback_to_savepoint` straight to the connection after the owner,
       re-entrancy and broken checks. It has no policy: nesting, `durable`, `on_commit` and
       `needs_rollback` belong to `async_atomic` (#19). The same task pinning the same alias again
       reuses the executor (`depth` + 1); another task doing so raises (Decision 4); another alias is
       independent.
       *Amended 2026-11-30 (#19, PR #78): the policy is
       [ADR-0011](0011-async-atomic.md); the executor enforces exactly one flag of it, as Django's
       `validate_no_broken_transaction` does. `PinnedExecutor.transaction` is a slot (`None` by
       default) typed by `TransactionState`, a read-only Protocol defined in
       `connection/executor.py` (read-only `needs_rollback: bool` and `rollback_exc: BaseException | None`, so nothing
       imports upwards); the
       outermost `async_atomic` block sets it to its state and sets it back to `None` before the
       pin exits. While `transaction.needs_rollback` is true, every statement, every stream
       (`stream()` and entering it) and the `savepoint` / `release_savepoint` /
       `rollback_to_savepoint` passthroughs raise `TransactionManagementError` with the
       broken-transaction message, chained from `rollback_exc`, after the owner, closed and busy checks
       and before `_run` (no ADR-0005 event); `begin` / `commit` /
       `rollback` are not gated. The owner check is public (`check_owner()`: the closed and
       owner checks - *amended 2026-11-30 (#19, PR #88): and the suspended-generator check of
       Decision 3* - not the busy check; used by `on_commit`), and so is the stream teardown (`close_streams()`, used before a block's
       closing statement, Decision 7).*
    c. Every call to a connection from either executor - statements, streams and transaction
       control (`begin` / `commit` / `rollback` / savepoint calls) - goes through one internal
       function (`_run`), the place where the ADR-0005 hooks run (#4); `EVENT_KINDS` maps each call
       to its ADR-0005 Decision 2 kind (`query`, with SAVEPOINT statements, or `transaction` for
       connection-level BEGIN / COMMIT / ROLLBACK). No hook is implemented here.

**Divergence from Django core:** core pins per task; we borrow per query outside transactions to
get real `gather` parallelism. Public names stay aligned with core (`async_atomic(using,
savepoint, durable)`, `on_commit` accepting async callables) so a future migration is mechanical.

## Consequences
Connection count tracks concurrent queries, not threads. `gather` is parallel outside
transactions and an error inside them; features that fan out (prefetch levels, `afetch` batches)
run sequentially when a pinned executor is active (ADR-0007). Frameworks that run downstream code
in a new task (Starlette `BaseHTTPMiddleware`, anyio task groups, `asyncio.shield`) cannot share an
outer `async_atomic`. Leak checks use the registry pool stats from ADR-0004.

## Validation
- *Amended 2026-11-30 (#19, PR #88):* unit and integration: after `async for ... break` over an
  async generator whose body opened the pin, a statement, a stream, a new block and `on_commit` in
  the iterating task raise `ConcurrentQueryError` and send nothing; a pin opened in an
  `asynccontextmanager` generator serves its `async with` body; statements inside the generator
  between yields run; once the generator is closed the task borrows again; under
  `asyncio.eager_task_factory`, a task created inside an async generator gets its own block (the
  walk stops at the task's coroutine frame).
- integration: gathered queries run concurrently (wall time < sum of `pg_sleep`s)
- integration: pinned connection is reused inside `async_atomic`; released on cancel
- integration: `gather` / `TaskGroup` children querying inside `async_atomic` raise
  `ConcurrentQueryError`; the transaction still rolls back cleanly
- integration: a `create_task` child querying after the block exited raises
- integration: a savepoint opened from a `TaskGroup` child raises
- integration: a statement cancelled mid-query discards the connection (pool stats unchanged)
- *Added 2026-11-25 (#7, PR #70):* integration (MySQL, MariaDB; run on every supported Python, since `asyncio.timeout` / `uncancel` behaviour differs between versions): acquires that time out or are cancelled while the pool is exhausted or opening a connection, in a stress run with many tasks and timeouts near completion, leave `size == freesize + borrowed` and no connection leaked (counted per run, through the connection ids the pool opened); `max_waiting` and `CONN_HEALTH_CHECKS` behave as the implementation note says. The pool wrapper relies on asyncmy's pool internals (`_acquire` has no await between taking a connection and returning it, `release()` discards a closed connection or one released inside a transaction, the `RuntimeError` text `closing pool`): the dependency is `asyncmy>=0.2.18,<0.3` (a new minor must be re-checked) and tests pin what is observable (acquire after close, release inside a transaction, the stress run).
- integration (*added 2026-11-25 (#5, PR #61)*): a statement cancelled inside a pinned transaction
  makes later statements raise `TransactionManagementError` and leaving the pin discards the
  connection; a cancel while waiting in `getconn`, and a cancel racing the acquisition, return the
  connection (6a)
- integration: breaking out of an `aiterator` inside a transaction leaks nothing; reading after the
  transaction ended raises
- bench: `gather` scenario connection peak vs asgi-core
- integration (*added 2026-11-30 (#19, PR #78)*): with `transaction.needs_rollback` set, a
  statement, a stream and a savepoint call raise `TransactionManagementError` chained from
  `rollback_exc` and emit no event (a `gather` child gets `ConcurrentQueryError` instead),
  while `begin` / `commit` / `rollback` still run; a stream left open is closed before the
  block's closing statement and the block commits
- *Added 2026-11-30 (#7, PR #70):* integration: after a read cancelled by `asyncio.timeout` inside a
  `pin()` with no open transaction, the next read in the same pin raises `django.db.InterfaceError`
  on MySQL / MariaDB and succeeds on PostgreSQL in the same session, and the pool gets its slot
  back on both (`test_a_pin_loses_its_connection_after_a_cancelled_read`,
  `test_a_pin_keeps_its_connection_after_a_cancelled_read`); on MySQL / MariaDB a `begin()` there
  raises `InterfaceError` and breaks the executor, so the next read raises
  `TransactionManagementError` (`test_a_begin_after_a_cancelled_read_breaks_the_pin`), while on
  PostgreSQL `begin()` and the next read work in the same pin
  (`test_a_begin_after_a_cancelled_read_keeps_the_pin`, all in
  `tests/integration/test_read_api_differential.py`; unit:
  `test_a_lost_connection_at_begin_breaks_the_pin`).
- *Added 2026-12-01 (#7, PR #96):* the integration items above on gathered queries, the pinned
  connection, the owner rule, a statement cancelled inside a pinned transaction (the PR #61 item),
  breaking out of a stream and the pool waiters (6a), and the live tests of a session ended from
  outside (Decision 6c, a lost connection) and of `close()` giving up on an open pin (Decision 10a),
  run on PostgreSQL, MySQL and MariaDB
  (`tests/integration/connection/test_executor_live.py`; on MySQL / MariaDB the slow statement is
  `SLEEP()`, the test's sessions are its pool's server thread ids, a session is ended with `KILL`, and
  "no session left" waits for the server to finish the cancelled statement, ADR-0003 Decision 7).
  The one difference is Decision 6c: after a statement cancelled in a `pin()` with no open
  transaction the pin stays usable on PostgreSQL
  (`test_a_statement_cancelled_without_a_transaction_does_not_break_the_pin`), while on MySQL /
  MariaDB the next statement raises `InterfaceError` (asyncmy closed the connection, ADR-0003
  Decision 7) and the executor is not broken
  (`test_a_statement_cancelled_without_a_transaction_closes_the_pinned_connection`).
- *Added 2026-12-01 (#22, PR #90):* unit (fake driver): a block's owner keeps its pinned executor
  (its statements inside its BEGIN / COMMIT, no new connection) when a coroutine sharing its
  Context writes back a stale copy (a nested `Signal.asend`, `sync_to_async`), and a nested block,
  `on_commit` and children created after the repair see the pin; the owner's own open pin wins
  over another task's open entry written back over it (a query) and over another task's closed
  entry written back over it (a nested block reuses it, no second connection); a sibling's
  query on an alias whose entry was dropped is refused; the owner table is empty after exits, exits
  run in another task, an exit run with no running loop and collected tasks and executors (a pin
  whose exit never runs leaves no row), and a reused id never matches; the documented limits are
  characterization tests named `test_limit_*` (a task created between a drop and the owner's next
  statement borrows; a sibling's query on a revived closed pin raises; a receiver's pin left open
  after a send stays visible to the caller); two
  coroutines sharing one Context that pin the same alias: the second is refused, also after a
  write-back dropped the first's entry, the first keeps its pin, and the refused pin returns its
  connection (the fake driver's release record) and ends its in-flight unit
  ([ADR-0013](0013-async-collector-and-adelete.md) Validation).
