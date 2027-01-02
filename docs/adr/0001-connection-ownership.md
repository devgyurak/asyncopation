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
- Amended: 2026-12-01 (#89, PR #92) - Decision 6c and Validation, test pointers only (the PostgreSQL case of a read cancelled inside a `pin()` without a transaction is pinned by two tests since PR #92 split it: `test_a_pin_keeps_reading_after_a_cancelled_read` - the next read succeeds on the same client connection and the pool gets its slot back - and `test_a_pin_keeps_its_connection_after_a_cancelled_read` - the same server session, which only the second test checks and which is skipped behind PgBouncer transaction pooling (`CLIENT_BOUND_TO_BACKEND`, docs/proxy-measurements.md); no Decision or Validation text changes); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: AMEND OK WITH CHANGES (architect review 2026-12-01, changes applied)
- Amended: 2026-12-01 (#22, PR #90) - Decision 3 (the owner finds its own open pins through a table keyed by its task's Context, not only through the contextvar mapping, which a coroutine sharing its Context can drop or replace by writing back a stale copy - Django's `Signal.asend` runs every async receiver of one send in one shared Context, asgiref's `sync_to_async` copies and restores the Context; `pin()` adds its entry to the mapping current after its awaits and refuses an open pin of the alias held by a task sharing its Context, found in that table; `current_executor` returns, when the mapping misses, the owner's own pin (put back) or a sibling's (refused) and prefers the owner's own pin over another task's entry; `adelete()`'s sends put the caller's Context pins back before the send and merge after it, keeping a pin closed before the send and an inherited one; the mapping keeps making a pin visible to other tasks; limits for tasks created in a drop window and for closed pins written back, ADR-0013 Decision 10), Decision 2 (pointer) and Validation; approved by: maintainer (@devgyurak), 2026-12-01 in the PR #90 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-12-01 of the final PR #90 text after the third independent review of the stack (D2), checked against PR #93's `connection/executor.py` and `engine/runner.py` at bd395b4: the owner table keyed by the owner task's Context and its later changes - a sibling's pin found on a mapping miss returned and refused by its owner check, a pin inherited from another Context kept across a send, the pre-send repair of the caller's Context pins (c1) and the owner's own pin preferred over another task's open entry (c2); 5 required changes applied; replacing the earlier verdicts of 2026-12-01 on the PR #90 wording, the same-alias re-check (N1) and the owner lookup by task (R1); final text confirmed 2026-12-01 after the fourth independent review (a1: `request_started.asend` awaited in the task that then runs the request, checked against Django 6.1's `ASGIHandler.handle` and `_run_parallel`, the revived pin failing queries until the request's task opens a block on the alias; e2: a closed pin raises for any task but its owner): APPROVE)
- Amended: 2026-12-01, revised 2026-12-05, 2026-12-06, 2026-12-07, 2026-12-08 and 2026-12-22 (#7, PR #99) - Decision 7 (MySQL/MariaDB, `Capabilities.rollback_discards_open_streams`: (1) the outermost ROLLBACK with a stream open is passed to the connection at once, which discards it instead of draining, without waiting for another task's stream close (maintainer decision 2026-12-01), then the streams are closed; (2) before RELEASE / ROLLBACK TO / COMMIT a close under way in another task is awaited with a guard inside a transaction - unbounded, or at most `STREAM_CLOSE_WAIT` (5 s) when the owner is already being cancelled - and past the bound or on a cancellation during the wait the transaction is ended by that passthrough, the executor broken (`TransactionManagementError` past the bound; a failing passthrough is a note on a cancellation in flight, or past the bound on that error); not at pin exit, where a cancelled wait leaves the driver to drop the connection; (3) after a passthrough or a close the busy flag is `bool(open streams or closes under way)`; (4) the owner's own drain is capped at 5 s only while cancelling, past it broken; (5) a failing close after a failed body is noted on the body's exception, whatever it is but a `GeneratorExit` (`KeyboardInterrupt` and `SystemExit` included; maintainer decision 2026-12-06), which keeps the traceback it had at the stream's exit (revised 2026-12-08), and ends `aclose()` quietly (logged) in a cancelling task (or, once the transaction is broken, in a task that does not own the pin, such as the loop's finalizer), a quiet drain inside a `begin()` transaction that ends with any error other than the statement time limit or `KILL QUERY` breaks it, whatever the cursor (maintainer decisions 2026-12-05; a buffered cursor's close: maintainer decision 2026-12-06), and the broken-state error is raised from the failure that broke the transaction (`broken_by`; the marked-exit error names it in a note while the pin is open); on every backend: the check order, (5), the note on a failed ROLLBACK after a cancelled close, and `broken_by`; the asyncmy driver streaming buffered does not report the capability: there (1) and (2) do not apply - its outermost ROLLBACK waits for another task's close with no bound, also while cancelling, and a cancellation during that wait leaves the ROLLBACK refused by the busy check, a note on it - while (4) and (5) do (revised 2026-12-07)), Decision 10b (those passthroughs skip the busy check; the broken check runs before the busy check, on every backend; the `TransactionState` Protocol gains `forget_rollback_exc()`, and the pin exit clears the slot and drops the error of a state still in it, and a block left after that pin exited keeps no error on its state but the exception of its own body, an outermost one none, marking it unless the executor is broken (which marked-exit errors then have a cause: ADR-0011 Decision 7) (revised 2026-12-07, 2026-12-08 and 2026-12-22)), Validation (new item); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect reviews, oldest first: 2026-12-01 to 2026-12-05, before the PR opened, the drafts and their re-reviews, their changes applied, the last of them (2026-12-05) APPROVE WITH CHANGES, 1 change applied: Decisions 7 (1)-(5) and 10b, with (5) scoped to a begin() transaction, and the Validation item's loop-finalizer half, checked against PinnedExecutor.close_streams(), _end_by_passthrough, _PinnedStream.close, broken_by and MySQLConnection._close_cursor; 2026-12-06, first: APPROVE, no change, after the maintainer decision of 2026-12-06 on the buffered cursor: the statement-time-limit wording and (5) for a buffered cursor's close; 2026-12-06, second: APPROVE, no change: (5)'s body-exception rule (any exception but `GeneratorExit`, checked against `_PinnedStream.close`); 2026-12-07, first: APPROVE WITH CHANGES, 3 changes applied: Decision 7's buffered-driver sentence and Decision 10b's `forget_rollback_exc()`, the Protocol method accepted with its contract stated, checked against PinnedExecutor.rollback, close_streams, _invalidate and MySQLConnection.reset; 2026-12-07, second: APPROVE WITH CHANGES, 1 change applied: Decision 10b's three kinds of exit that leave a state marked and what a block still open, or left after its raw `pin()` exited, raises then, checked against _invalidate, AsyncAtomic.__aexit__ and exit_core; 2026-12-07, third: APPROVE WITH CHANGES, 3 changes applied: Decision 10b's block left after its raw `pin()` exited (an outermost one marks the state without an error, a nested one drops its own exit's error), its header summary and the pre-PR wording, checked against AsyncAtomic.__aexit__, exit_core, _exit_out_of_order and _invalidate; 2026-12-08, first: APPROVE WITH CHANGES, 3 changes applied: Decision 10b's block left after the pin exit that closed the executor (a raw `pin()`'s, or the outermost block's after an exit out of nesting order or refused in another task), a nested block without a savepoint keeping its own body exception as the cause of an enclosing `savepoint=False` block's marked-exit error and the corrected "without the cause that pin exit dropped", the header summary, and Decision 7 (5)'s restored traceback, checked against AsyncAtomic.__aexit__, exit_core, _exit_out_of_order, pin(), _invalidate and _PinnedStream.close; 2026-12-08, second: APPROVE WITH CHANGES, 3 changes applied: Decision 10b's nested block (it drops any error on the state but its own body's exception; a `savepoint=False` block left without an exception while that exception is on the state raises from it and drops it), its header summary, and Decision 7's revision mark, checked against AsyncAtomic.__aexit__, exit_core, AtomicState.mark_for_rollback / forget_rollback_exc and test_atomic_foreign_exit (including the body error that also left the enclosing block and the refused ROLLBACK TO SAVEPOINT between); re-read after the changes: APPROVE; 2026-12-08, third: APPROVE WITH CHANGES, 2 changes applied: Decision 10b reduced to what each exit keeps and drops with a reference to ADR-0011 Decision 7 (the outermost block's "so that" claim removed, the exit that sends no request limited to a `savepoint=False` block left in nesting order without an exception), and its header summary, checked against AsyncAtomic.__aexit__, exit_core, _exit_out_of_order, PinnedExecutor.check_owner / _invalidate and test_atomic_foreign_exit; re-read after the changes: APPROVE; 2026-12-22: APPROVE, no change: Decision 10b's note on a body's exception and the marked state the `savepoint=False` exit needs, and the header summary's broken-by note while the pin is open, checked against AsyncAtomic.__aexit__, exit_core, PinnedExecutor.check_owner / _invalidate and test_atomic_foreign_exit)
- Amended: 2026-12-22 (#15, PR #103) - Decision 7 (what `aiterator()` does with its stream: it holds the connection until the generator ends or is closed; with `prefetch_related` lookups on a pinned connection it opens no stream and fetches every row first; the pool size such loops need; what a nested block changes) and Validation (one new item: reading on after the block or a nested one, and a query in the loop); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-22, changes applied)
- Amended: 2026-12-22 (#98, PR #108) - Decision 3 (the async generators on the stack when a block is opened are recorded; a step of one that another task runs inside the block is refused instead of borrowing or joining that task's own block) and Validation; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: REJECT (one blocker: a generator's record went with its owner task), then APPROVE WITH CHANGES after the fix, the change (the eager-task limit) applied
- Amended: 2026-12-22 (#7, PR #109) - Decision 8 (the `kill_on_cancel` key and its one connection outside the pool); design approved by: maintainer (@devgyurak), 2026-12-01 (issue #7b design session), this text on 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE (architect review 2026-12-23, one change applied)
- Amended: 2026-12-25 (#8, PR #116) - Decision 8 (the pool sizing defaults `min_size=1`, `max_size=10` are no longer provisional; `max_size` from the measurement of 5, 10 and 20 connections in `docs/benchmarks.md`, `min_size` was not measured); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-25, changes applied)
- Amended: 2026-12-25 (#115, PR #128) - Decision 8 (MySQL/MariaDB: borrows that wait because the pool is exhausted are served in the order they asked, through a semaphore in front of asyncmy's pool; `driver.close()` ends them at once) and Validation; direction approved by: maintainer (@devgyurak), 2026-12-25, this text on 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-25, changes applied)
- Amended: 2026-12-27 (#157, PR #164) - Decision 6 (what a cancel does to an Oracle connection) and Decision 8 (the pool of the Oracle driver); approved by: maintainer (@devgyurak), 2026-12-27, as far as ADR-0024 (PR #162) decides it; the question after a cancel (Decision 6) and what `waiting` and `in_use` count (Decision 8): maintainer (@devgyurak), 2026-12-27 (confirmed in the session that wrote PR #165); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-27, required changes applied)
- Amended: 2026-12-29 (#160, PR #174) - Decision 8 (`DATABASES[alias]["ASYNCOPATION"]["password"]` and `["engine"]` on every driver; PostgreSQL accepts only those two keys there and keeps its pool in `OPTIONS["pool"]`; the password function wins over `PASSWORD` and over a password in `OPTIONS`; no configuration `repr()` or log shows the password); approved by: maintainer (@devgyurak), 2026-12-29 in the PR #174 review, with [ADR-0027](0027-changing-database-passwords.md); architect verdict: APPROVE (architect review 2026-12-30, no change)
- Amended: 2027-01-02 (#194, PR #205) - Decision 8 (what PostgreSQL counts as `waiting`; follows from [ADR-0004](0004-lifecycle-and-registry.md) Decision 6, whose architect review covers it); approved by: maintainer (@devgyurak), 2027-01-02, as far as ADR-0004 Decision 6 decides it; architect verdict: APPROVE WITH CHANGES (architect review of the ADR-0004 amendment, 2027-01-02, required changes applied)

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
   *Amended 2026-12-22 (#98, PR #108) - a generator whose steps run in different tasks:* a pin's block may sit
   inside an async generator that another task resumes (`asyncio.create_task(anext(gen))` per step, a
   fixture whose setup and teardown run in two tasks). That task's Context need not hold the pin and
   the table has no row for it, so the body's statements ran on a borrowed connection, silently
   outside the transaction (or inside the resuming task's own block). `pin()` - for a nested block
   too - now counts the block for every async generator among its callers, up to the task's
   coroutine: `(alias, id(frame))` -> the frame's code, a weak reference to the executor and the number
   of blocks the generator is inside of. While any row exists, `current_executor` and `pin()` first
   look for the innermost recorded generator on the current stack: when its executor belongs to
   another task, that executor is returned (its use raises `ConcurrentQueryError`, with a message that
   names the generator's steps), or the new block is refused. Generators driven by
   `asynccontextmanager` count here: only their `async with` body is exempt, and it runs outside
   their frame. The iterating task's own code, outside the generator, is not affected.
   *When the row goes:* when the generator leaves the block - an exit driven by its `async with`, also
   one that finds no record or is refused; such an exit may run on another stack than the entry (the loop
   closes an abandoned inner generator), so the block's rows are kept with it (`AsyncAtomic._held`) and
   all of them are dropped, also that of a generator around the inner one - not when the loop finalizes the pin of an owner task that
   is gone (with one task per step the first task usually is, by the second step). Then the
   transaction has been rolled back and its connection returned, and the later steps are still
   refused until the block's `async with` is left. For that the closed executor is kept until then: by
   the `pin()` manager in the generator's frame, or by the `AsyncAtomic` instance (ADR-0011
   Decision 5). A generator freed without running its exit (its loop was closed) takes the executor
   with it, and the row's weak reference removes the row; one that held a module-level shared
   instance leaves the row for as long as that instance lives. The same holds for a block moved out
   of its generator with `AsyncExitStack.pop_all()` whose owner task is gone: the generator may still
   be refused after the block was left elsewhere, and with a shared instance the row and the closed
   pin stay as long as the instance does (every query of the process then pays for the stack walk).
   *Limits:* the first step's task owns the block, so a later step's task cannot use that alias inside
   the block at all. The code between setup and teardown of a fixture is not the generator's: when
   setup and test run in tasks with separate Contexts, the test body does not see the block and
   borrows, as any task that did not inherit the pin. Tasks that
   the later step starts (`gather` inside the block) inherit no pin and have no generator on their stack:
   they still borrow, outside the transaction. A row that no exit removed is told apart from a reused
   frame id by the code and by its executor being alive, not when a new generator of the same function gets
   the id while the executor lives; CPython reuses the frame of a freed generator for the next one of its
   function as a rule, so that generator is then refused although it is in no block. The two leftovers above
   (a closed loop, `pop_all()`) with a shared instance get there, and a block moved out with `pop_all()` of any
   instance for as long as it is open. A generator that runs the refused exit of a shared instance's block
   entered elsewhere, outside any generator, while a generator it iterates is inside a block of the same
   instance, ends the tracking of that inner block: a later step of it in another task borrows. An eager task created directly over `anext(gen)` inside another async generator has no
   coroutine frame to stop the walk, so that outer generator is recorded too and is refused on the
   alias until the block is left; wrap the step in a coroutine. *Cost:* one empty-dict check per `current_executor` and `pin()` while no generator is
   inside a block anywhere in the process; while one is (a block in an `asynccontextmanager` helper
   counts), one stack walk per call in every task (measured on a loaded machine: about 1 µs at a depth of 5,
   2 µs at 30, 4 µs at 60, against 0.1 µs); one walk per block entry.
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
      *Clarified 2026-12-25 by [ADR-0015](0015-connection-proxies.md) (#89, PR #111): behind PgBouncer the first statement
      after a killed server connection can raise `InternalError`; that error does not mark the executor broken.*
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
      `test_a_pin_keeps_reading_after_a_cancelled_read`,
      `test_a_pin_keeps_its_connection_after_a_cancelled_read` and
      `test_a_begin_after_a_cancelled_read_keeps_the_pin` on PostgreSQL
      (*Amended 2026-12-01 (#89, PR #92): test pointer added; the PostgreSQL case is split in two
      tests: the next read, the same client connection and the pool slot; and the same server
      session*), in
      `tests/integration/test_read_api_differential.py`, and
      `test_a_lost_connection_at_begin_breaks_the_pin` in
      `tests/unit/connection/test_executor_transactions.py`). This is a documented limit of 7a
      (maintainer decision 2026-11-30): `pin()` is not public API. Revisit it before anything pins
      outside a transaction where users reach it, including #19's raw `pin()` block around
      `async_atomic` (ADR-0011 Decisions 4 and 10): one behaviour on both backends (executor
      detection with one error, or a discard on cancel everywhere) is then that change's decision.*
   *Amended 2026-12-27 (#157, PR #164), Oracle ([ADR-0024](0024-oracle-driver.md) Decision 7): inside a transaction a cancelled call always
   discards the connection. Outside one the driver keeps it when the server answered the break, or the call had already ended, and a
   ROLLBACK and a query for a fresh number succeeded, all within 0.5 s; otherwise it discards it. So after a cancelled autocommit statement in a `pin()` the connection may be
   usable, as on PostgreSQL, or gone, as on MySQL. A cancelled autocommit write that waited for a lock may still be written.*
7. **Streams (`aiterator`).** Streams are closed with `async with` or `aclose()`. Inside a
   transaction they use the pinned connection, so another query while a stream is open raises
   (rule 3) - a documented usability cost, chosen for identical behaviour on PostgreSQL and
   unbuffered MySQL. Closing a stream is exempt from the owner check (async-generator finalizers
   run in another task), and `async_atomic` exit closes any stream still open on its connection.
   Reading a stream after its transaction ended raises.
   *Amended 2026-12-22 (#15, PR #103): `aiterator()` holds its connection until the
   generator ends or is closed: outside a transaction one pool connection, so a query in the loop
   (the prefetch of a chunk included) takes a second one while the loop holds the first. When such
   loops hold every connection of the pool, each waits until the acquire timeout and gets
   `OperationalError`: `max_size` must exceed the number of loops that run at once (so at least 2).
   Inside a transaction it streams on the pinned connection, so a query in the loop raises
   `ConcurrentQueryError`. The prefetch of a chunk would meet the same rule, so with
   `prefetch_related` lookups on a pinned connection `aiterator()` opens no stream: it fetches
   every row first and materializes and prefetches them `chunk_size` at a time. A query in that
   loop is allowed; the rows stay in memory until the iteration ends; reading on after the outermost
   block ended raises, as for a stream. A nested block differs: a stream opened in it is closed at
   its exit, so reading on in the outer block raises, while the rows fetched for the lookups stay
   readable there and their prefetches run in the outer block, also after the nested block was
   rolled back (they may then be rows the rollback undid, like the list an `alist()` returned).*
   *Amended 2026-11-30 (#19, PR #78): `async_atomic` closes the streams still open on its
   connection (`PinnedExecutor.close_streams()`) before the exiting block's RELEASE SAVEPOINT,
   ROLLBACK TO SAVEPOINT or COMMIT, so an open stream never makes them fail (the busy rule refuses a
   SAVEPOINT while a stream is open, so every stream open at such an exit was opened inside the
   exiting block, possibly in a nested block without a savepoint); an outermost ROLLBACK closes them itself, and pin exit still closes any
   stream left (ADR-0011 Decision 3).*
   *Amended 2026-12-01, revised 2026-12-05, 2026-12-06, 2026-12-07 and 2026-12-08 (#7, PR #99):
   on a driver that reports
   `Capabilities.rollback_discards_open_streams` (the asyncmy driver when it streams unbuffered;
   ADR-0003 Decisions 2 and 5) the pinned executor ends a transaction with streams open as follows;
   it reads the capability once, when the pin is created. On PostgreSQL (`CLOSE` is constant-time
   and psycopg serializes the calls) (1), (2) and (4) do not apply. The asyncmy
   driver streaming buffered (`DISABLE_SERVER_SIDE_CURSORS`) does not report the capability
   either, but its stream close reads the further results of a call (ADR-0003 Decision 5 (d)):
   (4) and (5) apply to it, (1) and (2) do not - its outermost ROLLBACK closes the streams first,
   so it waits for another task's close with no bound, also while the owner is being cancelled,
   and a cancellation during that wait leaves the ROLLBACK refused by the busy check, a note on the
   cancellation; the transaction then ends when the pin returns the connection (`reset()` rolls
   back, or aborts the connection while that close still reads, ADR-0003 Decision 5 (e))
   (revised 2026-12-07). What changes
   on every backend is: the broken check runs before the busy check (Decision 10b); a failing
   stream close after a failed body is a note on the body's error, and a `GeneratorExit` close of
   a cancelling task, or of a non-owner task once the transaction is broken, ends quietly (5); a ROLLBACK that fails after a cancelled stream
   close is a note on the cancellation (2); and the broken-state `TransactionManagementError` is
   raised `from` the failure that broke the transaction (5).
   (1) `rollback()` (only the outermost `async_atomic` ROLLBACK calls it) with a stream open, or a
   stream close under way in another task (an async-generator finalizer), passes the ROLLBACK to
   the connection at once - through `_run`, skipping the busy check (Decision 10b), so the ADR-0005
   `transaction` event and the query-capture count are those of every other backend - and closes
   its own streams after it, in a `finally`. It never waits for another task's close, cancelled or
   not (maintainer decision 2026-12-01): the connection discards itself instead of sending
   ROLLBACK while a stream's rows may be unread, without reading or writing while another task
   drains (ADR-0003 Decision 5 (d)), so that close ends at once; the server rolls back when it
   reads the closed socket, and each stream close then only forgets its cursor. The transaction
   ended, so the executor is not broken; when the driver discarded it, the pin returns a closed
   connection, which the pool drops; when every open stream had reached the end of its result and
   no close was under way, the ROLLBACK is sent and the connection kept (ADR-0003 Decision 5 (d)).
   A cancelled or failed block therefore does not wait for a drain at its outermost
   ROLLBACK (before: up to 5 s).
   (2) `close_streams()` - called before RELEASE SAVEPOINT, ROLLBACK TO SAVEPOINT and COMMIT - waits
   for a close under way in another task with a guard whenever the executor is open, not broken
   and in a transaction: with no bound, or bounded by the executor's own `STREAM_CLOSE_WAIT` (5 s;
   a constant of `connection/executor.py` that tests patch - the executor never imports a driver)
   when the owner task is already being cancelled (`asyncio.current_task().cancelling() > 0`). Past
   the bound, or as soon as a cancellation lands during the wait (the first or a second one), the
   executor ends the whole transaction with the discarding ROLLBACK passthrough (never a ROLLBACK
   written through a connection another task reads), marks itself broken, and - past the bound -
   raises `TransactionManagementError` ("a stream close in another task did not finish within 5 s
   while the task was being cancelled; the transaction was rolled back"), the failure of the
   request it precedes (ADR-0011 Decision 3), while a cancellation keeps propagating (a failing
   passthrough is then a note on it, never a replacement; the same holds for the ROLLBACK that
   `rollback()` sends after a cancelled stream close on other drivers). Past the bound with no
   cancellation in flight, a passthrough that fails is a note on the `TransactionManagementError`,
   which stays the error raised (the executor is broken either way). The broken state's cause
   (`broken_by`, below) is then the `TransactionManagementError`, or the `CancelledError` that
   landed during the wait, unless something broke the transaction first (e.g. the passthrough
   itself lost the connection). When the executor is
   already broken or closed at that point (a close of another task lost the connection, or
   `close()` gave up on the pin), nothing is passed through. A later call of the same exit finds
   the executor broken and passes nothing through again. On an executor that is already broken
   when `close_streams()` starts, the guarded wait is skipped and a close under way in another
   task is waited for without a bound (as the pin exit does); with a real driver that close ends,
   because the connection that broke the transaction is gone. In a task that is cancelling with no
   `CancelledError` in flight (a cancellation swallowed without `uncancel()`, cleanup code in
   `except CancelledError:` or a `finally`) the block raises that error, its writes rolled back.
   So a cancelled block never waits more than 5 s for another task's drain. At pin exit
   (`_invalidate()`, the executor already closed) the wait stays unbounded and passes nothing;
   when that wait is itself cancelled, the driver's return to the pool drops a connection whose
   stream another task still reads (ADR-0003 Decision 5 (e)), so it never goes back in use.
   (3) After the passthrough the busy flag is `bool(open streams or closes under way)`.
   (4) The closes before RELEASE SAVEPOINT, ROLLBACK TO SAVEPOINT and COMMIT run by the owner itself
   still drain on MySQL/MariaDB (the transaction needs the connection), with no total bound unless
   the task is being cancelled; a drain past the driver's 5 s bound in a cancelling task discards
   the connection with a disconnect-class error, which marks the executor broken (6c), and the
   enclosing blocks send nothing (ADR-0003 Decision 5 (c)). An exception crossing a stream's own
   `async with` drains the same way.
   (5) A pinned stream's close that fails while the stream's body failed (until now both drivers
   kept such a close quiet; the MySQL/MariaDB driver's drain now raises when it is capped in a
   cancelling task inside a transaction, or - after the body failed, inside a `begin()`
   transaction - when its close (a drain, or a buffered cursor's read of further results) loses the
   connection or is ended by any other error than the statement time limit or `KILL QUERY` (maintainer decisions 2026-12-05; a buffered cursor's close: maintainer decision 2026-12-06), ADR-0003 Decision 5 (c) and (d)) is recorded as the driver's failure (a disconnect-class error breaks the transaction, 6c).
   When the body's exception is an `Exception`, the close error is added to it as a note and the
   body's exception propagates (async-correctness rule 4); a `CancelledError` body wins the same
   way, and so does any other `BaseException` but `GeneratorExit` (a `KeyboardInterrupt` or
   `SystemExit` raised in the body; revised 2026-12-06, maintainer decision 2026-12-06: until then
   such a body's exception was replaced by the close error). The body's exception keeps the
   traceback it had when it reached the stream's exit, as `contextlib` restores a thrown
   exception's traceback, not the driver generator's frames it picked up while thrown into the
   driver's stream (revised 2026-12-08: on Python 3.12 those frames kept the caller's frame alive
   until the cyclic GC ran; ADR-0011 Decision 7's listed exit shapes cover only a stream used
   inside an `async_atomic` block). When it is the `GeneratorExit` of `aclose()` run in a task that is being cancelled (as
   `contextlib.aclosing` does while a cancellation propagates), the close error is recorded
   (logged at DEBUG on `asyncopation.connection`) and the generator closes, so the cancellation keeps propagating and is never replaced by the
   driver's error (the executor is broken when that error is a disconnect). The same holds when
   `aclose()` runs in a task that does not own the pin (the loop's async-generator finalizer, which
   nobody awaits, so an error raised there would only reach the loop's exception handler as "Task
   exception was never retrieved") once the transaction is broken: the failure is recorded,
   logged at DEBUG, and the generator closes. A failure while the transaction is not broken still
   propagates out of that task's `aclose()`; from the loop's finalizer task asyncio reports it to
   the loop's exception handler ("Task exception was never retrieved"), as for any failing
   async-generator finalizer - deliberately, so the failure is not lost
   (`test_the_loop_finalizer_s_close_that_breaks_nothing_reaches_the_loop_handler`,
   `test_the_loop_finalizer_s_close_that_breaks_the_transaction_reaches_no_handler`). A disconnect recorded this way breaks the transaction, and the broken-state
   `TransactionManagementError` the owner gets next is raised `from` it (`PinnedExecutor.broken_by`,
   the first failure that broke the transaction, forgotten once the pin exit has closed the
   streams); the marked-exit error of an `async_atomic` block
   that ends normally on a broken transaction keeps no cause (Django's `closed_in_transaction`,
   ADR-0011 Decision 7) and names that failure in a note ("the transaction was broken by ...").
   In the owner task outside a cancellation the close error propagates out of `aclose()`, as any
   failing cleanup of an async generator does.
   The executor's busy flag is `bool(open streams or closes under way)` whenever a close ends.
   A raw `pin()` that outlives such an outermost ROLLBACK holds a closed connection: its next
   statement raises `InterfaceError`, as after a cancelled statement (6c; `pin()` is internal).*
8. **Pools.** Driver pool defaults, configurable per alias in `DATABASES[alias]["OPTIONS"]`; acquire
   timeout raises `django.db.OperationalError`. Sizing defaults are `min_size=1`, `max_size=10` on every
   backend (*Amended 2026-11-25 (#5, PR #52): moved from the ADR-0004 implementation issue to #8, which needs the
   read path of #6*; *Amended 2026-12-25 (#8, PR #116): no longer provisional. `max_size` was chosen from the measurement of 5, 10 and 20 in
   `docs/benchmarks.md`, "Pool size", on a busy machine: 20 gave little more throughput for twice the connections. `min_size=1` was not
   measured and is kept*).
   *Amended 2026-12-29 (#160, PR #174, ADR-0027): `DATABASES[alias]["ASYNCOPATION"]` holds `password` (an async
   function called for every new connection; it wins over `PASSWORD` and a password in `OPTIONS`) and
   `engine` (the canonical engine beside a project backend in `ENGINE`) on every driver. PostgreSQL
   takes only those two keys there; its pool stays in `OPTIONS["pool"]`. Configurations and logs do not
   show the password. Approved by the maintainer with ADR-0027.*
   *Amended 2026-11-24 (#2, PR #46) - implementation note:* the PostgreSQL driver reuses
   `DATABASES[alias]["OPTIONS"]["pool"]`: `OPTIONS["pool"]` accepts `None`, `True`, `False` or any
   mapping of `psycopg_pool` `AsyncConnectionPool` keyword arguments (`min_size`, `max_size`,
   `timeout`, `max_lifetime`, ...). `None`, `True` and `False` all mean "use the defaults"
   (`min_size=1`, `max_size=10`; *Amended 2026-12-25 (#8, PR #116): no longer provisional, see above*): the async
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
   connection; ~~PostgreSQL counts queued requests only~~ *Amended 2027-01-02 (#194, PR #205): PostgreSQL counts such a
   task too, [ADR-0004](0004-lifecycle-and-registry.md) Decision 6*) and reports `in_use = size - freesize`.
   Without a task boundary between `_used.add()` and the return, a timeout can never land after a
   connection was checked out, so none leaks; no `wait_for`, `shield` or `create_task` is used.
   *Amended 2026-12-25 (#115, PR #128): asyncmy's pool gives a returned connection to whoever asks next, even when
   others have waited longer, and one that lost it goes to the end of the queue. So a borrow first takes a turn
   from an `asyncio.Semaphore(max_size)`, and gives it back after the pool has its connection back, or when it fails
   or is cancelled. Turns are given in the order of the requests, as `psycopg_pool` serves its queue. With a turn
   there is always a free connection or room to open one, so nobody waits in asyncmy's queue for a returned
   connection, and once the pool has `max_size` connections they too are taken in that order (a health check runs
   after that, so a later borrow whose check is faster can start its query first). While one is being
   opened (asyncmy opens one at a time, under its lock), a borrow with a turn can wait for that lock and a later
   one can take a returned connection first; the earlier one then opens its own, so this overtaking is bounded.
   The semaphore belongs to one `open()`: a borrow that outlives `close()` has no turn of the next pool.
   `driver.close()` ends the borrows waiting for a turn at once with `OperationalError` ("the connection pool ... is
   closed"), also as `psycopg_pool` (one that waits for the lock ends when that connection is open); before, they
   waited until a connection came back or `close()` gave up on it. `asyncopation.close(timeout)` still serves
   waiting borrows until its timeout, because they count as in flight (Decision 10a). The price: a returned
   connection goes to the first waiter and is idle until that task runs, where asyncmy would let the task that
   returned it borrow again at once. Measured on 2026-12-25 (medians, load benchmark, 50 users on 4 workers of 10
   connections, before and after): p95 of `gather` 39 -> 22 ms on MySQL and 30 -> 20 ms on MariaDB, of `nplus1` 43 -> 31
   and 35 -> 27 ms (five runs each), of `write` 19 -> 15 and 24 -> 17 ms (ten pairs of runs); throughput without a clear
   change; p50 of `write` about 1.2 ms higher; about 0.3 us more client CPU per borrow. Not chosen: waiting for a change in asyncmy (its pool wakes waiters late on
   purpose), and a pool of our own (connecting, recycling and closing would be ours to maintain).* The
   pool options are **not** in `OPTIONS` (Django's MySQL backend forwards every `OPTIONS` key to
   `MySQLdb.connect`, so a `pool` key would break the sync backend on the same alias) but in
   `DATABASES[alias]["ASYNCOPATION"]["pool"]`, a top-level key Django ignores: `min_size`,
   `max_size`, `timeout`, `max_waiting`, `max_idle` (asyncmy `minsize`, `maxsize`,
   `pool_recycle`: whole seconds, an integer >= 1; asyncmy replaces a connection idle that long,
   which is not a total lifetime like PostgreSQL's `max_lifetime`); PostgreSQL rejects `pool` there (*amended 2026-12-29 (#160, PR #174, ADR-0027): `ASYNCOPATION` takes only `password` and `engine` on PostgreSQL*); unknown keys, bad types and `min_size > max_size` raise `ImproperlyConfigured`.
   `OPTIONS` itself is validated against `asyncmy.connect`'s signature (unknown keys, such as
   mysqlclient-only ones, raise `ImproperlyConfigured`; `stmt_cache_size > 0` is rejected because
   asyncmy's prepared-statement path ignores `conv`). `driver.close()` is `pool.close()`, the end of the waiting
   borrows (*added 2026-12-25 (#115, PR #128), see above*), a bounded `wait_closed()`, then `terminate()`. Transactions: `begin()` is `BEGIN` on an autocommit connection; when the server ends the transaction itself (deadlock rollback, DDL implicit commit) the next statement starts a new one, like Django's `autocommit = False` (ADR-0003 Decision 5). *Amended 2026-11-26 (#7, PR #70): that is now done as described in the ADR-0003 Decision 5 amendment of that date (after a server-ended transaction the session switches to `SET autocommit = 0`, restored on commit, rollback and release; the next statement is not a second `BEGIN`; a failed `COMMIT`, `ROLLBACK` or autocommit restore discards the connection).* A statement cancelled in flight makes asyncmy close that
   connection (the server keeps running the query: asyncmy sends no `KILL`; *amended 2026-12-22 (#7,
   PR #109): unless `DATABASES[alias]["ASYNCOPATION"]["kill_on_cancel"]` is true, the second key next to
   `pool`, ADR-0003 Decision 7; the driver then holds at most one connection more than `max_size`, from the first KILL on*), so a cancel costs a
   reconnect. When `waiting` has reached `max_waiting` the next acquire raises
   `django.db.OperationalError` at once (as PostgreSQL's too-many-requests error is mapped). `CONN_MAX_AGE` is ignored (the async side always
   pools; `max_idle` maps to `pool_recycle`); with `CONN_HEALTH_CHECKS` true a borrowed connection is
   checked with `ping(reconnect=False)` and a failed one is discarded and replaced by another acquire within the same
   timeout. Sizing defaults are the same as on PostgreSQL (*Amended 2026-12-25 (#8, PR #116): decided, see above*).
   *Amended 2026-12-27 (#157, PR #164) - implementation note, Oracle:* the driver has a pool of its own
   (`drivers/oracle/pool.py`), because python-oracledb's has no way to drop a connection at once ([ADR-0024](0024-oracle-driver.md) Decision 6). Its
   options are those of MySQL in the same place, `DATABASES[alias]["ASYNCOPATION"]["pool"]`, with the same defaults and checks
   (`drivers/pool_options.py`). `OPTIONS["pool"]` is Django's own and does nothing here. Borrows get their turn in the order they asked, from an
   `asyncio.Semaphore(max_size)`; the connection that came back last is lent first; one that was idle longer than `max_idle` is replaced at a
   borrow. A borrow that finds none idle opens one itself, within its `timeout`. `CONN_HEALTH_CHECKS` pings at each borrow. `PoolStats.waiting`
   counts the acquires in progress, as on MySQL (ADR-0004 Decision 6), and `in_use` also the connections that are being opened or checked.
9. **Sync code in the same request.** Sync receivers called directly from our coroutines raise
   `SynchronousOnlyOperation`. Code run in a thread (`Signal.asend` sync receivers, user
   `sync_to_async`) uses Django's own sync connection: it is not part of the `async_atomic`
   transaction, cannot see its uncommitted writes and can block on row locks it holds until the
   lock-wait timeout. Documented limitation.
   *Clarified 2026-12-25 by [ADR-0016](0016-django-connection-guard.md) (PR #114): inside an open block a write or a row
   lock on Django's connection of the same alias raises `TransactionEscapeError` and a read warns, unless
   `allow_django_connection()` is open.*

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
       pin exits. (Revised 2026-12-07 (#7, PR #99): an exit that does not end the transaction
       (refused by the owner check, cancelled while it waited for another task's stream close
       before its ROLLBACK or COMMIT on a driver without `rollback_discards_open_streams`, or
       failed with an error that is not the
       database's) leaves the state, marked, in the slot so the gate refuses the owner's next
       statement; the pin exit that closes the executor (`_invalidate`, also when it raises)
       clears the slot and calls `forget_rollback_exc()`, the one method the Protocol (read-only
       until then) gains - synchronous, no I/O, must not raise; it drops `rollback_exc` and keeps
       `needs_rollback` - because clearing the slot alone would leave the error's traceback and
       the state in a reference cycle through the block's frames (ADR-0011 Decision 7); the
       properties stay read-only. Nothing reaches the gate once the pin has exited: a block still
       open on it raises the closed pin's `ConcurrentQueryError` at an exit that sends a request (a
       note when its body raised), and, the state being marked, a nested `savepoint=False` block
       left in nesting order without an exception, whose exit sends none, raises the marked-exit
       error without the cause that pin exit dropped. A block left after its enclosing raw `pin()`
       exited, or a nested block left after the outermost block's exit (out of nesting order, or
       refused in another task) closed the pin, finds its state already out of the slot: an
       outermost one leaves no error on it (and marks it, unless the executor is broken); a nested
       one keeps no error on it but the exception of its own body (also one an inner block raised)
       and drops any other (the error its own exit's request or nesting check marked it with, if
       any, or the exception an inner block's body left there); which marked-exit errors then have
       a cause, and what an exit out of nesting order or a broken executor changes, ADR-0011
       Decision 7 states (revised 2026-12-07: the outermost one had kept no error and left the
       state unmarked, so a nested `savepoint=False` block left after it raised nothing, and a
       nested one kept its exit's error, the cause of that marked-exit error, and its frames until
       the cyclic GC ran; revised 2026-12-08: the nested one dropped its body's exception too;
       revised 2026-12-22, wording only: the note on a body's exception and the marked state the
       `savepoint=False` exit needs).)
       While `transaction.needs_rollback` is true, every statement, every stream
       (`stream()` and entering it) and the `savepoint` / `release_savepoint` /
       `rollback_to_savepoint` passthroughs raise `TransactionManagementError` with the
       broken-transaction message, chained from `rollback_exc`, after the owner, closed and busy checks
       and before `_run` (no ADR-0005 event); `begin` / `commit` /
       `rollback` are not gated. The owner check is public (`check_owner()`: the closed and
       owner checks - *amended 2026-11-30 (#19, PR #88): and the suspended-generator check of
       Decision 3* - not the busy check; used by `on_commit`), and so is the stream teardown (`close_streams()`, used before a block's
       closing statement, Decision 7).*
       *Amended 2026-12-01 (#7, PR #99): two passthroughs skip the busy check: the outermost
       `rollback()` while a stream is open on a driver with
       `Capabilities.rollback_discards_open_streams` (Decision 7 (1)), and the passthrough that ends
       the transaction when the guarded wait for another task's stream close runs past its bound
       or is cancelled (Decision 7 (2)). The owner, closed and broken checks still apply; afterwards the busy flag is `bool(open
       streams or closes under way)`.*
       *Amended 2026-12-01 (#7, PR #99): the broken check now runs before the busy check (closed,
       owner, suspended holder, broken, busy, then the rollback gate): a broken executor's connection is gone, so a
       stream close still running in another task (busy) must not turn the broken-transaction
       error into `ConcurrentQueryError` (Decision 7 (2)). The gate still comes after the busy
       check. The broken-state error is raised `from` the failure that broke the transaction
       (`broken_by`, Decision 7 (5)).*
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
- *Amended 2026-12-22 (#98, PR #108):* unit: the second step of a generator that opened its block in the first, run by
  another task - a statement, a stream, a block and `on_commit`, directly or in a helper, for
  `async_atomic` and `pin`, with the block nested, opened through an `asynccontextmanager`
  or by an inner generator, and when the other task holds its own block - raises
  `ConcurrentQueryError`, borrows nothing and sends nothing; a statement of another task, of another
  alias, of the owner's step or after the block runs; the same refusal when the first task is gone, 0
  to 20 loop turns later, also for a shared instance, through `AsyncExitStack` and in an
  `asynccontextmanager`'s exit part, after which the generator runs on and no row is left;
  integration: no row is written, with the first transaction already rolled back.
- integration: gathered queries run concurrently (wall time < sum of `pg_sleep`s)
- integration: pinned connection is reused inside `async_atomic`; released on cancel
- integration: `gather` / `TaskGroup` children querying inside `async_atomic` raise
  `ConcurrentQueryError`; the transaction still rolls back cleanly
- integration: a `create_task` child querying after the block exited raises
- integration: a savepoint opened from a `TaskGroup` child raises
- integration: a statement cancelled mid-query discards the connection (pool stats unchanged)
- *Added 2026-11-25 (#7, PR #70):* integration (MySQL, MariaDB; run on every supported Python, since `asyncio.timeout` / `uncancel` behaviour differs between versions): acquires that time out or are cancelled while the pool is exhausted or opening a connection, in a stress run with many tasks and timeouts near completion, leave `size == freesize + borrowed` and no connection leaked (counted per run, through the connection ids the pool opened); `max_waiting` and `CONN_HEALTH_CHECKS` behave as the implementation note says. The pool wrapper relies on asyncmy's pool internals (`_acquire` has no await between taking a connection and returning it, `release()` discards a closed connection or one released inside a transaction, the `RuntimeError` text `closing pool`; *added 2026-12-25 (#115):* a pool with fewer than `maxsize` connections borrowed never waits for one to come back): the dependency is `asyncmy>=0.2.18,<0.3` (a new minor must be re-checked) and tests pin what is observable (acquire after close, release inside a transaction, the stress run).
- *Added 2026-12-25 (#115, PR #128):* unit (asyncmy's own pool, scripted connections) and integration (MySQL, MariaDB):
  with every connection borrowed, a later borrow never overtakes a waiting one, and waiting ones are served in
  their order; `driver.close()` ends them before the borrowed connection is back. Integration: after the stress run
  `max_size` connections can be borrowed at once (a lost turn does not show in the pool counters). Unit only: a
  borrow that is cancelled (also in the tick its turn comes), times out, or fails while connecting, pinging,
  resetting or giving back leaves exactly one turn to the next; borrows are all served while the pool grows
- integration (*added 2026-11-25 (#5, PR #61)*): a statement cancelled inside a pinned transaction
  makes later statements raise `TransactionManagementError` and leaving the pin discards the
  connection; a cancel while waiting in `getconn`, and a cancel racing the acquisition, return the
  connection (6a)
- integration: breaking out of an `aiterator` inside a transaction leaks nothing; reading after the
  transaction ended raises
- *Added 2026-12-22 (#15, PR #103):* integration, with and without `prefetch_related` lookups: an
  `aiterator()` read on after its `async_atomic` block ended raises `ConcurrentQueryError` at the next
  chunk; with lookups a query in the loop inside the block runs, without them it is refused; after a
  nested block, released or rolled back, a stream is closed and fetched rows are read on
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
  `test_a_pin_keeps_reading_after_a_cancelled_read` - the next read, the same client connection
  and the slot - and `test_a_pin_keeps_its_connection_after_a_cancelled_read` - the same server
  session; *Amended 2026-12-01 (#89, PR #92): test pointer added, the item is unchanged*); on
  MySQL / MariaDB a `begin()` there raises `InterfaceError` and breaks the executor, so the next
  read raises `TransactionManagementError` (`test_a_begin_after_a_cancelled_read_breaks_the_pin`),
  while on PostgreSQL `begin()` and the next read work in the same pin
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
- *Added 2026-12-01, revised 2026-12-05 and 2026-12-06 (#7, PR #99):* unit (fake driver, `tests/unit/connection/test_executor_rollback_streams.py`):
  `PinnedExecutor.rollback()` with a stream open passes the ROLLBACK first when the driver reports
  `rollback_discards_open_streams` and closes the streams after it, and closes them first
  otherwise; the passthrough keeps the owner check, the streams are closed even when it raises,
  the busy flag stays set until they are; beside a close under way in another task `rollback()`
  passes at once, cancelled or not (and on a driver without the capability waits, a refused
  ROLLBACK after a cancelled wait being a note on the cancellation); `close_streams()` waits for
  such a close, for a close that ends within the bound too, ends the transaction past the bound
  or at once on a first or second cancellation during the wait (a failing passthrough is a note on
  the cancellation; past the bound with no cancellation it is a note on the
  `TransactionManagementError`), passes nothing once broken or once `close()` gave up on the pin,
  does not bound a wait outside a transaction, and the pin exit waits without a bound; past the
  bound the next statement raises `TransactionManagementError`, raised from the failure that broke
  the transaction; a close error after a failed body is a note
  on the body's exception (a `CancelledError` body too, and any other `BaseException` but
  `GeneratorExit`), breaks the transaction when it is a
  disconnect, and ends `aclose()` quietly in a cancelling task or, once broken, in a task that does
  not own the pin (a finalizer's drain that failed inside a transaction leaves no unretrieved task
  exception, and the owner's error names it), while a close failure that broke nothing propagates
  out of `aclose()` - from the owner task's own `aclose()` to its caller, and from the loop's
  finalizer task to the loop's exception handler ("Task exception was never retrieved")
  (`test_aclose_in_the_owner_task_raises_a_close_that_lost_the_connection`,
  `test_the_loop_finalizer_s_close_that_breaks_nothing_reaches_the_loop_handler`); the first failure that broke the transaction stays
  the cause and the pin exit forgets it
  (`test_the_first_failure_that_broke_the_transaction_stays_its_cause`,
  `test_the_pin_exit_forgets_what_broke_the_transaction`). Integration (PostgreSQL, MySQL,
  MariaDB, `tests/integration/transaction/test_stream_exits.py`; the backend differences are
  separate tests marked `DRAINS_STREAMS_ONLY` / `CLOSES_CURSORS_ONLY`): the outermost exit without
  a drain, counted once, without waiting for another task's close; after a passthrough ROLLBACK a
  raw `pin()` is not broken and its next statement raises `InterfaceError` on MySQL/MariaDB and
  runs on PostgreSQL; a cancelled block whose stream another task (a finalizer) closes with a slow
  drain ends within the bound at a nested exit, at the COMMIT when the first cancellation lands
  during the wait, and with `contextlib.aclosing` (`CancelledError` propagates, the other task's
  close ends without an error, the session is gone on MySQL/MariaDB) and writes nothing on the
  connection, also after a second cancellation (MySQL/MariaDB); a normal exit of a cancelling task
  past the bound raises `TransactionManagementError`; a drain that loses the connection breaks the
  transaction before COMMIT; the ADR-0003 Decision 5 item of the same date.
