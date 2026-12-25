# ADR-0011: `async_atomic` - nested savepoints, rollback marking and awaitable `on_commit`

- Status: Accepted
- Date: 2026-11-30
- Deciders: maintainer (@devgyurak) - directions D1-D8 agreed 2026-11-30 on #19; the ADR-0001
  Decision 10b amendment and the plain `async def` shape of `on_commit` chosen 2026-11-30 after
  the architect design check; accepted by: maintainer (@devgyurak), 2026-11-30 in the PR #78 review
- Architect review: design check 2026-11-30: APPROVE WITH CHANGES (11 points, required changes
  applied); review of the draft 2026-11-30: APPROVE WITH CHANGES (15 changes applied); final
  review 2026-11-30: APPROVE WITH CHANGES (2 changes applied); Decision 7 D3 scope sentence
  (PR #78 review) 2026-11-30: APPROVE WITH CHANGES (3 changes applied; final: APPROVE);
  ADR-0001 / ADR-0003 / ADR-0007 amendment verdicts on their own Amended lines
- Amended: 2026-11-30 (#19, PR #88) - Decision 5 (record fields; the cross-task fallback only for an
  instance entered once, a shared instance always refuses, done tasks' records dropped, the exit
  with no record), Decision 6 (exit out of nesting order), Decisions 7, 8 and 9 (that exit's error
  and mark; the refusal as the one exception to Decision 9), Consequences, the divergence table and
  Validation; approved by: maintainer (@devgyurak), 2026-11-30 in the PR #88 review; architect
  verdict: APPROVE WITH CHANGES (architect review 2026-11-30, 7 changes applied). Then, after the implementation review (same PR): Decision 5 (an
  outermost block held by a suspended async generator; done-callback wording; an exit matched to the
  record its frame entered, looking down only past records entered inside suspended async
  generators; an exit whose frame entered another task's record is refused for a shared instance
  (this replaces the "ends its own block, cannot be told apart" consequence the maintainer's
  direction had asked to document); an exit no record matches takes the task's last record entered
  inside the exiting side's innermost async generator (a limit: an exit of another scope's block run
  inside a generator that holds a record), else the last one not entered inside a suspended async
  generator; the enclosing-block workaround for the loop body), Decision 6 (the state is detached
  only when the exit ended the transaction; `__aenter__` / `__aexit__`, not the drive loop, take the
  snapshot of `broken`), Decision 9 (`__aexit__` sets `rollback_exc` after a `BaseException`),
  Decision 10 (`check_owner()`), Consequences, the divergence table and Validation; approved by:
  maintainer (@devgyurak), 2026-11-30 in the PR #88 review (confirmed: the refusal of an exit that
  closes another task's generator supersedes the maintainer's earlier direction and was approved by
  the maintainer, 2026-11-30 in the PR #88 review); architect verdict: APPROVE WITH CHANGES (architect review 2026-11-30,
  6 changes applied; the fallback and workaround changes after the maintainer's re-review of PR #88:
  APPROVE WITH CHANGES, 3 changes applied; the generator-held fallback (N4) after the second
  re-review: APPROVE WITH CHANGES, 3 changes applied)
- Amended: 2026-11-30 (#7, PR #70) - Decision 12 (the asyncmy driver arrives and `XFAIL_UNTIL_ASYNCMY` is removed, so the #19 integration tests will need no marker); approved by: maintainer (@devgyurak), 2026-11-30 in the PR #70 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-11-30, round 9 of PR #70, changes applied)
- Amended: 2026-12-01 (#9, PR #79) - Decision 6 (the broken branch follows Django's
  `closed_in_transaction` branch by analogy only: after a call of the block lost the connection
  Django still tries the ROLLBACK, or, after a normal exit of a block not marked for rollback, the
  COMMIT and then the ROLLBACK, closes the connection and reconnects at the outermost exit, while
  `async_atomic` sends nothing more), Decision 7 (Django is not silent after a lost connection in a
  block not marked for rollback: its failed COMMIT ends the block with an `OperationalError`) and
  the divergence table (a new row, and a mark on the row of a marked or broken block); the chosen
  Option, the decided behaviour of `async_atomic` and every Validation item are unchanged (PR #79's
  integration tests pin both sides, ADR-0005 Decision 7); approved by: maintainer (@devgyurak),
  2026-12-01 in the PR #79 review; architect verdict: APPROVE WITH CHANGES (architect review
  2026-12-01, final PR #79 text: the Decision 6 Broken mark, the Decision 7 mark and the
  divergence-table rows checked against Django 6.1.3's `Atomic.__exit__` and
  `BaseDatabaseWrapper.close()` (`closed_in_transaction` set
  only by a `close()` inside a block; the outermost exit's failed ROLLBACK closes, and its `finally`
  reconnects; a marked block's failed ROLLBACK is swallowed, so Django is silent there and sends no
  COMMIT) and against the broken-transaction counts, statement types and errors PR #79 pins on
  PostgreSQL, MySQL and MariaDB; an in-place clarification with the Option, the behaviour of
  `async_atomic` and every Validation item unchanged; 5 required changes applied (the outermost
  COMMIT / ROLLBACK case in the new row, the mark on the D3 row, the Amended-line wording, "tries"
  in the Decision 6 mark, the "not silent" and COMMIT-then-ROLLBACK statements limited to a block
  not marked for rollback))
- Amended: 2026-12-01 (#22, PR #90) - Decision 1 (`mark_for_rollback_on_error` leaves the out-of-scope list: an internal port in `transaction.atomic`, not exported, arrives with #22's delete and update cores and marks only for the task that owns the pin; [ADR-0013](0013-async-collector-and-adelete.md) Decision 7), Decisions 7 and 8 (the exception that left it is a new source of the rollback mark and of `rollback_exc`) and Validation (a pointer to ADR-0013's tests); approved by: maintainer (@devgyurak), 2026-12-01 in the PR #90 review; architect verdict: APPROVE (architect review 2026-12-01 of the final wording; the draft review's APPROVE WITH CHANGES, 16 changes, applied; re-confirmed 2026-12-01 after the `__all__` wording (PR #90 review))
- Depends on amendments made in the same PR: ADR-0001 Decisions 7 and 10b, ADR-0003 Decision 7,
  ADR-0007 Option D and Decisions 1 and 5
- Amended: 2026-12-01, revised 2026-12-05, 2026-12-06, 2026-12-07, 2026-12-08 and 2026-12-22 (#7, PR #99) - Decision 3 (MySQL/MariaDB streaming unbuffered: the outermost `_Rollback` with a stream open discards the connection instead of draining; the outermost ROLLBACK does not wait for a stream close under way in another task; before a savepoint request or the COMMIT that close is awaited with a guard - at most 5 s while the task is being cancelled - and past that bound, or when a cancellation lands during the wait, the transaction is ended by the discarding ROLLBACK), Decision 11 (ii) (that ROLLBACK closes the connection without sending; while the task is being cancelled a cancelled nested exit drains for at most 5 s, past it the transaction is broken; a stream close under way in another task is awaited with that guard before a nested request or the COMMIT, never at the outermost ROLLBACK), Decision 7 (a broken block's marked-exit error, raised while its pin is open, names the failure that broke the transaction in a note; the errors of the exit shapes Validation lists do not keep the block's frame alive through a reference cycle (narrowed 2026-12-07, maintainer decision 2026-12-07, from "no error the exit raises"; the shapes the review found outside the list were fixed and added to it, maintainer decisions 2026-12-07 and 2026-12-08, the list closed on 2026-12-08; the guarantee is the transaction and connection layers', which unit tests check on a fake driver: errors a real driver raises keep the block's frame alive through the driver's error translation until #7b PR 2b, maintainer decision 2026-12-08); a state kept marked for the owner's next statement is cleared from the slot, its error dropped, by the pin exit that closes the executor, and a block left after that pin ended keeps no error on its state but the exception of its own body, an outermost one none, marking it unless the executor is broken, so that a marked-exit error raised then has a cause only when an inner block kept its body's exception there and no block left since dropped it, and at most one is raised from that exception each time a block keeps it (revised 2026-12-07, 2026-12-08 and 2026-12-22)), Decision 4 (the `TransactionState` Protocol's `forget_rollback_exc()`, revised 2026-12-07), Decision 8 (the broken check now precedes the busy check), Decision 12 (what the ROLLBACK event means then, and which stream closes break the transaction), Validation (new items, one of them on the frame-alive unit test); depends on the amendments of the same PR to ADR-0001 (Decisions 7 and 10b), ADR-0003 (Decisions 2, 5 and 7) and ADR-0005 (Decisions 1 and 7); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect reviews, oldest first: 2026-12-01 to 2026-12-05, before the PR opened, the drafts and their re-reviews, their changes applied, the last of them (2026-12-05) APPROVE: Decisions 3, 7, 8, 11 (ii) and 12 checked against close_streams(), exit_core and the narrowed quiet-drain rule, scoped to begin(); 2026-12-06, first: APPROVE WITH CHANGES, 1 change applied: Decision 7's frame and rollback_exc revision checked against drive(), AsyncAtomic.__aexit__ and the frame-alive unit test, with the kept-marked-state exception, and the wording pass of Decision 12; 2026-12-06, second: APPROVE WITH CHANGES, 1 change applied (the executor's `transaction` slot wording): the drive loop's return path, the kept-marked state cleared once the pin exit closed the executor and the widened Validation item, checked against drive(), AsyncAtomic.__aexit__ and the exit-shape and refused-exit unit tests; 2026-12-07, first: APPROVE WITH CHANGES, 4 changes applied: Decisions 3, 4 and 7 (the pin exit drops a kept state's error through `forget_rollback_exc()`, stream-close exit shapes, buffered streaming) and Validation, checked against _invalidate, _close_streams_of, AsyncAtomic.__aexit__ and exit_core; 2026-12-07, second: APPROVE WITH CHANGES, 3 changes applied: Decision 7 narrowed to the exit shapes Validation lists (maintainer decision 2026-12-07), Decision 4's kept state, Validation's shape list and Python versions, checked against PinnedExecutor.rollback, _rollback_dropping_streams, _driver_failed, AsyncAtomic.__aexit__ and _leave_pin; 2026-12-07, third: APPROVE WITH CHANGES, 5 changes applied: Decision 7's handled-error clause limited to the listed shapes (header and body), a nested block left after its outermost block and the raw `pin()` drops its own exit's error (two shapes added, maintainer decision 2026-12-07), and Validation's driver conditions, groups and 44 shapes, checked against AsyncAtomic.__aexit__, exit_core, _exit_out_of_order, PinnedExecutor.close_streams, _driver_failed and _ObservedStream.__aexit__; 2026-12-08, first: APPROVE WITH CHANGES, 6 changes applied: Decision 7's nested block left after the pin exit that closed the executor (its refused request's or misordered exit's error dropped, a note on the body's exception when the body failed, a block without a savepoint keeping its body exception as the cause), the list closed (maintainer decision 2026-12-08, Decision 7 and Validation), the header summary, and Validation's 54 shapes (driver conditions of the observed stream shapes, the gave-up COMMIT's wait-bound error, the observer-abort and failed-close-after-a-body-error shapes, path-and-error distinctness, the stream scope), checked against EXIT_ERRORS, EXIT_PATHS, AsyncAtomic.__aexit__, exit_core, _exit_out_of_order, _emit and _PinnedStream.close; 2026-12-08, second: APPROVE WITH CHANGES, 6 changes applied: Decision 7's guarantee scoped to the transaction and connection layers (maintainer decision 2026-12-08; any error a real driver raises, through its traceback and context) and its cause chain once the pin is closed, with Decision 7 reflowed, the header summary, the Validation item's driver scope and cause-chain tail (four levels, a body error that also left the enclosing block, a refused ROLLBACK TO SAVEPOINT between), and the CHANGELOG entry, checked against AsyncAtomic.__aexit__, exit_core, raise_mapped, MySQLConnection._fail, translate_errors, the fake driver of EXIT_SHAPES and test_atomic_foreign_exit; re-read after the changes: APPROVE; 2026-12-08, third: APPROVE WITH CHANGES, 4 changes and 3 linked applied: Decision 7's cause chain once the pin is closed restated as a mechanism (each exit keeps only its own body's exception; the marked-exit error is raised from the error on the state when its exit begins; an outermost exit refused by the closed pin or the owner check leaves the blocks open; the outermost one out of nesting order raises `ConcurrentQueryError`; a block whose savepoint was taken away exits as one without a savepoint), Decision 7's reflowed scope sentence, the header summary and Validation (the nesting-order and no-earlier-body-error conditions, the path's faults and raised notes, the pin-closing self-test), with the CHANGELOG entry and two `AsyncAtomic.__aexit__` comments, checked against exit_core, _exit_out_of_order, AsyncAtomic.__aexit__, _invalidate, ExitPath, blocks_left_after_the_pin_closed, test_atomic_foreign_exit and test_unit_atomic_support; re-read after the changes: APPROVE; 2026-12-22: APPROVE WITH CHANGES, 3 changes applied: Decision 7's outermost exit out of nesting order whose ROLLBACK was cancelled or failed with an error that is not the database's (the blocks stay open), the broken-by note after any pin exit that closed the executor, and the 2026-12-22 revision mark; the rest of the wording pass (one marked-exit error each time a block keeps the exception, the outermost exit on a broken executor once the pin is closed, the Validation tail's conditions and the path's faults) checked against AsyncAtomic.__aexit__, _marked_exit_error, exit_core, _exit_out_of_order, PinnedExecutor.check_owner / rollback / _invalidate, the fake driver's _control_gate, ExitPath, blocks_left_after_the_pin_closed, test_atomic_foreign_exit and test_unit_atomic_support; re-read after the changes: APPROVE WITH CHANGES, 2 more applied as worded by the review (the ROLLBACK request, not the ROLLBACK, returned; no broken-by note when the executor broke before that pin exit ended), APPROVE with them)
- Amended: 2026-12-22 (#7, PR #101) - Decision 5 (a block entered inside a raw `pin()` on a state an earlier outermost exit left marked is refused), Decision 7 and Validation (a real driver's errors no longer keep the block's frame alive: ADR-0003 Decision 4), Validation (the refused entry); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-22, 1 change applied: Decision 5's account of the earlier behaviour per backend and of the refusal's extent; checked against `AsyncAtomic.__aenter__` / `__aexit__`, `enter_core`, `exit_core`, `PinnedExecutor._check` and both drivers' `begin()` / `rollback()`)
- Amended: 2026-12-22 (#20, PR #106) - Decision 1 (`mark_for_rollback_on_error` stays internal) and Validation (the e2e scenario is no longer an xfail); decided by [ADR-0014](0014-async-writes.md) Decision 9; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0014, 2026-12-22, required changes applied)
- Amended: 2026-12-22 (#98, PR #108) - Decision 5 (a generator's step run by another task inside the generator's block is refused, ADR-0001 Decision 3, for which an instance keeps the closed pin of an abandoned block until the generator leaves it) and the divergence table; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: REJECT (one blocker: a generator's record went with its owner task), then APPROVE WITH CHANGES after the fix, the change (an abandoned generator's exit is refused) applied

## Context
Django 6.1.3 has no async transaction API: `django/db/transaction.py` and
`django/db/backends/base/base.py` contain no `async def`, and `ContextDecorator` (used by `atomic`
as a decorator) has no coroutine handling, so `@atomic` on an `async def` returns a sync function
that enters and leaves the block around creating the coroutine (on the event loop's thread it
raises `SynchronousOnlyOperation` from `ensure_connection`), and Django's handler sees a sync view.
Plan §1.3 lists the missing async `transaction.atomic`; issue #19 asks for nested savepoints,
`durable`, rollback on error, async `on_commit` with Django's ordering, and rollback plus
connection release on cancellation.

What already exists (ADR-0001, #5): `connection.executor.pin(alias)` pins one pooled connection to
the task that opened it; `PinnedExecutor` passes `begin` / `commit` / `rollback` / `savepoint` /
`release_savepoint` / `rollback_to_savepoint` to the connection after the owner, re-entrancy and
broken checks; a cancelled statement inside a transaction marks it `broken` (later statements
raise Django's `TransactionManagementError`, `rollback()` is a no-op, the driver has already
discarded the connection). ADR-0001 Decision 10b leaves nesting, `durable`, `on_commit` and
`needs_rollback` to this issue. Every call to a connection emits ADR-0005 events (BEGIN / COMMIT /
ROLLBACK as `transaction`, savepoint statements as `query`). When a pooled connection is returned,
the psycopg driver's `PostgresConnection.reset()` rolls back an open transaction or discards the
connection (`src/asyncopation/drivers/postgresql/connection.py`); no ADR states that contract yet.

Django facts (6.1.3; `T` = `django/db/transaction.py`, `B` = `django/db/backends/base/base.py`):

- `Atomic.__enter__` (T:193-233): the durable check (T:196-204: `durable and
  connection.atomic_blocks and not atomic_blocks[-1]._from_testcase` raises
  `RuntimeError("A durable atomic block cannot be nested within another atomic block.")`); the
  outermost block resets `commit_on_exit` / `needs_rollback` and, when autocommit is off, takes the
  non-autocommit entry branch (T:209-214); a nested block creates a savepoint only when
  `self.savepoint and not connection.needs_rollback` and appends `None` otherwise (T:221-225); the
  outermost one calls `set_autocommit(False)` (BEGIN).
- `Atomic.__exit__` (T:235-324): `closed_in_transaction` -> nothing at every level; normal exit
  without `needs_rollback` -> RELEASE SAVEPOINT (on `DatabaseError`: ROLLBACK TO + RELEASE, an
  `Error` there sets `needs_rollback`, then re-raise) or COMMIT (on `DatabaseError`: ROLLBACK, an
  `Error` there closes the connection, then re-raise); otherwise `needs_rollback = False` first
  (T:286; savepoint SQL goes through the cursor and would be refused), then a nested block without
  a savepoint re-marks `needs_rollback`, one with a savepoint rolls back to it and releases it (an
  `Error` sets `needs_rollback` and is swallowed), and the outermost block rolls back (an `Error`
  closes the connection and is swallowed). The outermost `finally` restores autocommit, which runs
  the commit hooks (B:490-492). A block that exits **without** an exception while `needs_rollback`
  is set rolls back silently.
- `validate_no_broken_transaction` (B:519-524) runs for every cursor statement, savepoint SQL
  included, but not for BEGIN / COMMIT / ROLLBACK: `TransactionManagementError("An error occurred
  in the current transaction. You can't execute queries until the end of the 'atomic' block.")`,
  raised `from self.rollback_exc` (set only by `mark_for_rollback_on_error`, never cleared).
- `on_commit` (B:727-747): `TypeError("on_commit()'s callback must be a callable.")`; inside a
  block it appends `(set(savepoint_ids), func, robust)`; outside it runs the callback now (robust:
  `except Exception` logged as `"Error calling %s in on_commit() (%s)."`). `savepoint_rollback`
  drops every hook whose sid set contains the rolled-back sid once the statement has succeeded
  (B:416-420); `rollback()` clears all hooks and `needs_rollback` (B:340-341).
  `run_and_clear_commit_hooks` (B:749-766) swaps the list out, runs it FIFO, logs robust failures
  as `"Error calling %s in on_commit() during transaction (%s)."` with `logger.exception` on the
  logger `django.db.backends.base` (the name is `getattr(func, "__qualname__", func)`), and a
  non-robust failure propagates and drops the remaining hooks. Savepoint ids are
  `"s%s_x%d" % (thread id, counter)` (B:397).

Upstream async work (read 2026-11-30): Django PR #19576 (open, unmerged; ticket #35629 leaves
`atomic` out of scope) and django-async-backend (v6.1.5) both provide `async_atomic(using=None,
savepoint=True, durable=False)` as an async context manager and decorator and an awaitable
`await connection.on_commit(func, robust=False)` (a connection method) that accepts sync and
async callables (`await_maybe(func())`) and awaits the callback inline outside a transaction.
Both run the hooks inside the outermost `__aexit__` while the connection is still held, keep
Django's silent rollback, accept a sync function under the decorator (it fails when awaited) and
build savepoint ids from the thread id.

Layering: `asyncopation.transaction` (layer 3) sits below `engine` and above `connection`, so it
cannot use the engine runners `run_core` / `run_scopeless_core` (ADR-0007 Decision 1). It may import `connection` and `_django`.

## Options
### A - `async def` port of `Atomic` (django-async-backend, Django PR #19576)
+ direct, closest to upstream. - mixes our I/O into ported logic, testable only against a database,
against ADR-0007 (ported orchestration is a sans-I/O core).

### B - Sans-I/O cores in `transaction`, driven by that layer's own loop; state on the pin
+ the `Atomic` / `BaseDatabaseWrapper` logic is written once, with Django's structure and branch
order, and unit-testable over a recording driver or a sync runner; the layering stays as it is.
- another drive loop beside the engine's `run_core` / `run_scopeless_core` that must keep the same
contract;
ADR-0007 Option D and Decisions 1 and 5 need an amendment.

### C - Sans-I/O cores served by the engine runner
+ one runner. - `async_atomic` would have to move above `engine` (a layer-order change), and the
engine's own future `Atomic` / `Savepoint` requests (get_or_create, ADR-0007) would then be served
by a layer above it; the transaction-control requests need none of `run_core`'s machinery
(`compile_scope`, `Compile`, `Convert`).

## Decision
**B.**

1. **Public API.** `asyncopation.transaction` exports (`__all__`) `async_atomic` and `on_commit`;
   the package root re-exports both lazily (PEP 562, like `observe`), so `import asyncopation`
   still imports neither Django nor a driver. No new public exception type.
   - `async_atomic(using=None, savepoint=True, durable=False)` returns an `AsyncAtomic`: an async
     context manager and a decorator for coroutine functions. `using=None` is
     `django.db.DEFAULT_DB_ALIAS` (no router, as in Django). The bare form `@async_atomic` (a
     callable passed as `using`) works as Django's `atomic()`. Decorating anything that is not a
     coroutine function - a sync function, an async generator function - raises `TypeError` when
     the decorator is applied (D4; upstream accepts it and fails when awaited). The wrapper is an
     `async def` with `functools.wraps`, so `inspect.iscoroutinefunction(wrapper)` stays true
     (Django's handler still sees an async view), and each call enters a fresh `AsyncAtomic` with
     the same arguments (as `contextlib._GeneratorContextManager._recreate_cm` does; Django's
     `Atomic` keeps `ContextDecorator._recreate_cm`, which returns `self`).
   - `async def on_commit(func, using=None, robust=False)` must be awaited (D1): outside a
     transaction an async callback is awaited inline, and fire-and-forget tasks are banned
     (async-correctness rule 6). The shape is upstream's (a plain coroutine function); a call
     without `await` registers nothing, and the only signal is Python's "coroutine was never
     awaited" `RuntimeWarning` - documented prominently in the README (maintainer decision
     2026-11-30; registering at call time was considered and rejected because the callback would
     still run only when awaited outside a transaction).
   - Out of scope (D6): `set_rollback` / `get_rollback`, the manual savepoint API
     (`savepoint()`, `savepoint_commit()`, `savepoint_rollback()`, `clean_savepoints()`) and
     `mark_for_rollback_on_error` (#20 / #21).
     *Amended 2026-12-01 (#22, PR #90): `mark_for_rollback_on_error(using)` arrives with #22 as an
     internal (synchronous, Django's shape) context manager in `transaction/atomic.py` (listed in that
     module's `__all__` for the engine's import, not exported from `asyncopation.transaction`), served to the
     engine's `MarkForRollbackOnError` request ([ADR-0013](0013-async-collector-and-adelete.md)
     Decision 7): when an `Exception` leaves it, the current executor of `using` is pinned with a
     transaction state and the current task owns it (`check_owner()` passes), it sets
     `needs_rollback` and `rollback_exc` (Decision 8); otherwise nothing is marked (a child task's
     `ConcurrentQueryError` never marks its parent's transaction); the exception propagates either
     way. Whether it becomes public is decided by #20 / #21.*
     *Amended 2026-12-22 (#20, PR #106): it stays internal, no public API needs it ([ADR-0014](0014-async-writes.md)
     Decision 9).*

2. **Layout and port.** `transaction/core.py` holds the sans-I/O part: the state class
   `AtomicState`, the enter and exit cores ported from `Atomic.__enter__` / `Atomic.__exit__`
   (structure, names and branch order kept), the hook registration and pruning ported from
   `BaseDatabaseWrapper.on_commit` / `savepoint_rollback` / `rollback`, and private control
   requests (`_Begin`, `_Commit`, `_Rollback`, `_SavepointCreate`, `_SavepointRelease`,
   `_SavepointRollback`; not exported - ADR-0007 reserves `Savepoint` / `Atomic` for engine
   requests). `transaction/atomic.py` holds the I/O part: `AsyncAtomic`, `async_atomic()`,
   `on_commit()`, the drive loop and the async port of `run_and_clear_commit_hooks`. Both files
   carry `# Ported from django/db/transaction.py` and `# Ported from
   django/db/backends/base/base.py` headers and `ported = true` ledger rows. The port drops (D5)
   `_from_testcase`, the non-autocommit entry branch (`commit_on_exit = False`; a pinned
   connection is always in autocommit before its outermost block) and Django's `close()` of a
   connection whose ROLLBACK failed (see Decision 9). The cores contain no `await` and no I/O.
   Their only Django imports are the exception classes they catch or raise (`django.db.DatabaseError`
   and `django.db.Error`, both public; `TransactionManagementError` through
   `asyncopation._django.transaction`). They never swallow `GeneratorExit`: an
   `except BaseException` re-raises.

3. **The drive loop** (the ADR-0007 amendment). `transaction`'s own loop serves the six control
   requests against the `PinnedExecutor` passthroughs with `run_core`'s contract: an `Exception`
   raised while serving a request is thrown into the core with `generator.throw()` (Django's
   `except DatabaseError: ... rollback(); raise` keeps its shape); a `BaseException`
   (cancellation) is not thrown in - the loop calls `core.close()`, attaches an `Exception` from
   `close()` to the original as a note and re-raises the original. It opens no `compile_scope`:
   the cores run no Django code and read no connection. Before serving `_Commit`,
   `_SavepointRelease` or `_SavepointRollback` it calls `PinnedExecutor.close_streams()`, so a
   stream left open never makes the closing statement fail (the busy rule refuses a SAVEPOINT
   while a stream is open, so a stream open at an exit that sends one of these requests was opened
   inside the exiting block, possibly in a nested block without a savepoint). A failure of
   `close_streams()` counts as the failure of the request it precedes. An outermost `_Rollback`
   closes the streams itself (`PinnedExecutor.rollback()`).
   *Amended 2026-12-01, revised 2026-12-07 (#7, PR #99): on MySQL/MariaDB streaming unbuffered (`Capabilities.rollback_discards_open_streams`; streaming buffered the outermost `_Rollback` closes the streams first, ADR-0001 Decision 7)
   an outermost `_Rollback` with a stream open (or a stream close under way in another task)
   passes the ROLLBACK to the connection first, which discards itself without draining; the
   streams are closed after it (ADR-0001 Decision 7 (1)). The other requests keep closing the
   streams first; their drain has no total bound unless the task is being cancelled (ADR-0003
   Decision 5). The outermost `_Rollback` does not wait for a stream close under way in another
   task either. Before RELEASE SAVEPOINT, ROLLBACK TO SAVEPOINT or COMMIT such a close is awaited
   with a guard - at most 5 s while the task is being cancelled - and past that bound, or when a
   cancellation lands during the wait, the executor ends the transaction with the discarding
   ROLLBACK and is broken; past the bound the request fails with `TransactionManagementError`
   (ADR-0001 Decision 7 (2)).*

4. **State on the pin, not in a contextvar.** The outermost block creates one `AtomicState` per
   transaction: the stack of open blocks, `savepoint_ids`, `needs_rollback`, `rollback_exc` (the
   exception that set `needs_rollback`, Decision 8), `run_on_commit` (`(sids, func, robust)`
   tuples), the savepoint counter and a `committed` flag. It is attached to the pinned executor
   through the `PinnedExecutor.transaction` slot (the ADR-0001 Decision 10b amendment), typed by a
   `TransactionState` Protocol with two read-only properties, `needs_rollback: bool` and
   `rollback_exc: BaseException | None`, defined in `connection/executor.py` so nothing imports
   upwards, and set back to `None` before the pin exits (*revised 2026-12-07 (#7, PR #99): one
   method, `forget_rollback_exc()`, which the pin exit that closes the executor calls on the state
   still in the slot (one an exit left marked, or the state of a block still open), Decision 7*). The executor reads the state directly;
   nothing is copied. "Outermost" means `executor.transaction is None`, not `executor.depth`, so
   a raw `pin()` around a block still works. Savepoint ids are `f"s_x{n}"` with `n` from the
   state's counter (D5: Django's format without the thread id; unique within the transaction); the
   drivers quote them.

5. **Pinning and entry** (port of `__enter__`). Every level enters `pin(alias)`, which already
   implements the owner rule (a same-alias block in a non-owner task raises
   `ConcurrentQueryError`), `drivers_closed` and `depth`; another alias is independent. The durable
   check runs after the pin is entered and before any state change (so the pin exits with the
   `RuntimeError` and restores its depth), with Django's exact message; it cannot fail at the
   outermost level, so no connection is acquired only to raise. The outermost block resets the
   state and yields `_Begin`. A nested block yields `_SavepointCreate(sid)` only when
   `savepoint and not needs_rollback and not broken` and appends `None` otherwise (a broken
   executor is Django's `closed_in_transaction`: `close()` sets `needs_rollback`). A failed BEGIN
   or SAVEPOINT leaves the pin with that exception (an outermost state is detached first).
   *Amended 2026-12-22 (#7, PR #101): a state found in the slot with no open block was kept there,
   marked, inside a raw `pin()`, by an outermost exit that failed without recording the end of its
   transaction (Decision 7). A block entered then is refused with the rollback gate's
   `TransactionManagementError` (from the state's `rollback_exc`) and sends nothing. BEGIN is not a
   gated request, so the block used to reset the state, which cleared the mark, and request a second
   BEGIN: on MySQL/MariaDB that BEGIN committed the earlier block's writes; on PostgreSQL psycopg
   refused it inside the open transaction (`ProgrammingError`), and the owner's next statements,
   no longer gated, ran in that transaction. The refusal lasts until the pin exits, like the gate's,
   also when the transaction did end: an observer's `BaseException` at the COMMIT's finished event,
   or the owner's own `PinnedExecutor.rollback()` (`pin()` is internal).*
   Open blocks are recorded per task (`AsyncAtomic` keeps a mapping from a weak reference of the
   task to a LIFO list of records: the pin context manager, the pinned executor, the state, the
   block, whether it is the outermost one, the frame that entered it and the innermost async
   generator among the frames that entered it), so one instance shared by concurrent tasks (Django's
   documented `oa = atomic("other")` reuse, a module-level instance under ASGI) and nested reuse in
   one task both work. `__aexit__` pops the current task's last record *(amended 2026-11-30, PR
   #88:* each record keeps the identity and code of the frame that ran the `async with` - never the
   frame - through CPython's `sys._getframe`, as ADR-0001 Decision 3. Each record also keeps the
   innermost async generator among the frames that entered it - directly or through `AsyncExitStack`
   or a helper coroutine - up to the task's coroutine. The exit takes the current task's record its
   own frame entered, looking down from the last one only past records entered inside an async
   generator that is suspended now (its frame is not on the stack): such a record above it means a
   generator iterated by this task holds the same shared instance inside the block, and the exit
   leaves out of nesting order, Decision 6. Like the holder of ADR-0001 Decision 3, the generator is
   kept as identity and code; a finalized generator's identity could be reused by a new frame of the
   same function, a residual risk. An async generator's own exit finds its record anywhere in the
   task's list (it may be closed inside a later block of the task, also out of order). When no
   record of the current task matches, an exit whose frame entered a record of another task, or that
   runs inside an async generator in which a record of another task was entered (that task's
   generator closed inside this task's block, directly or through an `AsyncExitStack` or a helper it
   awaits; a limit: an exit of this task's own block made indirectly from inside another task's
   generator that this task resumes is refused the same way), takes the path of an exit from a task
   without records, below - a shared instance refuses it and this task's block stays intact; when no
   record matches anywhere (an exit through `contextlib.AsyncExitStack`, or `__aexit__` called from
   another frame), the exit first takes the task's last record entered inside the innermost async
   generator of the exiting side (up to the task's coroutine; it leaves that generator's block,
   never a later block of the task - out of nesting order when the generator is closed inside a
   later block, Decision 6), else the task's last record not entered inside a suspended async
   generator (else its last record; such a record above it belongs to a generator suspended inside
   this block, so the exit leaves out of nesting order, Decision 6) - but never for an exiting async
   generator, which takes the path of an exit from a task without records even when its own task is
   gone). A limit that remains: an exit of another scope's block run inside a generator that holds a
   record (a generator calling `__aexit__`, or closing an `AsyncExitStack`, of a block the task
   entered outside it) leaves the generator's record instead; that exit is out of nesting order, so
   it fails loudly (the transaction is marked and rolled back) - it never commits silently.
   *Amended 2026-11-30 (#19, PR #88): the rest of this paragraph replaces the earlier fallback
   ("exactly one record of this instance open on the running loop").* When the current task has no
   record (an async generator finalized in another task), the instance decides by how often it was
   entered in its lifetime (an entry is a successful `__aenter__`, counted when its record is
   pushed). An instance entered only once (each `async with async_atomic(...)` and each call of a
   decorated function makes a new one) uses its one record, even when the task that opened it has
   ended. An instance entered two or more times (a shared instance) always refuses such an exit with
   `RuntimeError` (naming `contextlib.aclosing` as the fix) and touches no record, however many
   records are open - even when the exit carries an exception: the `RuntimeError` replaces it
   (chained by `__context__`), the one exception to Decision 9, because a note on the
   `GeneratorExit` of a finalizer task would be lost. A shared instance also drops a task's records
   once the task is done (a done callback, registered once per task from the instance's second entry
   on; the records of tasks already done then are dropped at that entry) and before it refuses an
   exit: a done task can exit nothing, and a `rollback_exc` traceback (through `asyncio.timeout`,
   for instance) can hold the task and keep its record alive. When the instance has no record for
   the exit at all (never entered, already exited, or the owner task was collected), an exit with an
   exception does nothing and lets that exception propagate, and an exit without one raises
   `RuntimeError` (a message of its own). A refused or abandoned block's pin is released when its
   record goes: when the owner task is garbage-collected (the mapping holds tasks weakly), or, for a
   shared instance, as soon as the owner task is done; the loop's async-generator hook then
   finalizes the suspended `pin()`. Its transaction is ended by the driver reset (Decision 9). The
   README documents that an async generator holding a shared instance must be closed in its own task
   (a task that closes another task's generator holding the same shared instance gets the refusal;
   its own block stays open).

   *Amended 2026-11-30 (#19, PR #88) - an outermost block held by a suspended async generator:* a
   block whose body yields inside an async generator leaves its pin in the context of the task that
   iterates the generator, so after `async for ... break` that task's later statements, blocks and
   `on_commit` calls would run in the generator's transaction, which the generator's finalizer then
   rolls back. The pin refuses them instead (ADR-0001 Decision 3 amendment): while the generator
   that opened it is suspended - in the `async for` body as well as after `break` - any use of it
   raises `ConcurrentQueryError` naming `contextlib.aclosing`, before anything is sent. Sync Django
   runs such a loop body in the generator's transaction; here the loop body must not use that alias
   (a divergence). Code that must use the alias in the loop body wraps the loop in an enclosing
   `async_atomic()` block: the generator's block then becomes a savepoint of that transaction, whose
   pin the loop body may use; the generator is still closed with `contextlib.aclosing`. A generator
   driven by `contextlib.asynccontextmanager` is exempt (its `async with` body is meant to run
   inside the block). Once the generator's own exit has ended the block, the task borrows again, as
   in Django after reference counting closed the generator.
   *Amended 2026-12-22 (#98, PR #108):* the block belongs to the task that ran the step which opened it. A later
   step that another task runs inside the block raises `ConcurrentQueryError` on that alias
   (ADR-0001 Decision 3), whoever drives the generator, `asynccontextmanager` included, also once the
   owner task is gone and the loop rolled the transaction back. For that an instance keeps the pin of
   a block entered inside an async generator until that generator leaves the block (the record still
   goes with the owner task, so the finalization above is unchanged; the kept pin is closed by then
   and holds no connection). An exit inside a generator whose record went with its owner task is refused
   too; it never leaves a block of the current task.

6. **Exit** (port of `__exit__`). `__aexit__` (*amended 2026-11-30, PR #88:* not the drive
   loop; `__aenter__` likewise for the entry core) passes a snapshot of `executor.broken` into the
   exit core.
   - **Broken** (a cancelled statement or a lost connection, ADR-0001 6c): Django's
     `closed_in_transaction` branch - no request at any level, not even the outermost ROLLBACK;
     the connection is already closed by the driver and the pool drops it when the pin exits.
     *Amended 2026-12-01 (#9, PR #79): by analogy only. Django sets `closed_in_transaction` when
     `close()` runs inside a block; after a call lost the connection it still tries the ROLLBACK
     (after a normal exit of a block not marked for rollback, the COMMIT and then the ROLLBACK),
     closes the connection when that fails and reconnects in the outermost exit's `finally`.
     `async_atomic` treats every broken executor like `closed_in_transaction` on purpose (the driver
     has already closed the connection, ADR-0003); the resulting query counts are in ADR-0005
     Decision 7.*
   - **Normal exit, not marked for rollback**: nested with a sid -> `_SavepointRelease`; on a
     `DatabaseError`, `_SavepointRollback` + `_SavepointRelease` (an `Error` there sets
     `needs_rollback`) and re-raise. Nested without a sid -> nothing. Outermost -> `_Commit`, and
     `committed` is set when it returns; on a `DatabaseError`, `_Rollback` (an `Error` there is
     swallowed, see Decision 9) and re-raise.
   - **Exception, or marked for rollback**: `needs_rollback = False` first (as T:286; the
     savepoint statements are gated, Decision 8), then nested without a sid -> `needs_rollback =
     True`; nested with a sid -> `_SavepointRollback` + `_SavepointRelease` (an `Error` sets
     `needs_rollback` and is swallowed; hooks are dropped as below); outermost -> `_Rollback`
     (an `Error` is swallowed) and all hooks are dropped.
   - Whenever a `_SavepointRollback` returns, in either branch, the hooks registered under that
     sid are dropped (Django does this in `savepoint_rollback`, B:416-420, after the statement
     succeeded). A failed `_SavepointRollback` drops nothing.
   - The outermost block detaches the state, then exits the pin (the connection goes back to the
     pool, ADR-0001 Decision 5), then runs the hooks (Decision 10). *Amended 2026-11-30 (#19, PR
     #88):* it detaches the state only when the exit ended the transaction (committed, rolled back
     or broken); an exit whose request was refused (in another task) leaves the state attached and
     marked with that error: until the pin has exited, the owner's statements hit the gate (defence
     in depth).
   - *Amended 2026-11-30 (#19, PR #88):* blocks of one transaction exit in the reverse order of
     entry: before anything else the exit core checks that its block is `atomic_blocks[-1]`. A
     block that is not (a generator holding an inner block left suspended by `async for ...
     break`) sends no other request. The outermost one sends `_Rollback` (not when broken; an
     `Error` is swallowed), clears the hooks, the mark and both lists, detaches the state and exits
     its pin. A nested one removes itself from `atomic_blocks` and `savepoint_ids`, sets the sids
     of the blocks above it to `None` (a later ROLLBACK TO one of them would clear the mark while
     the misordered block's writes lie below it) and marks the transaction for rollback with the
     `RuntimeError` below as `rollback_exc`; until the generator is closed, every enclosing block
     fails the same check in turn. Both raise a `RuntimeError` naming `contextlib.aclosing` (a note
     when the block raised, Decision 9). An inner block that is no longer in `atomic_blocks` raises
     the same error on its later exit, without any request.

7. **A marked or broken block that exits without an exception raises** (D3). When a block exits
   without an exception but its transaction is marked for rollback or broken, it first does exactly
   what Django does at that level (rolls back to its savepoint, re-marks the outer block, rolls
   back the transaction, or nothing when broken) and then raises Django's
   `TransactionManagementError("The atomic block ended without an exception, but an earlier error
   marked its transaction for rollback; its changes were not committed.")` from `rollback_exc` (or
   from nothing when broken; *amended 2026-12-01 (#7, PR #99): when broken, the failure that
   broke the transaction (`PinnedExecutor.broken_by`, ADR-0001 Decision 7 (5)) is named in a note of
   that error, "the transaction was broken by ...", by an exit that runs while the pin is open (a
   block left after the pin exit that closed the executor gets none when the executor broke before
   that exit ended: the exit forgot `broken_by`),
   and the cause stays empty; the error is built outside the exit's frame, so no frame of the block
   keeps it - and with it the block's locals - alive through a reference cycle; revised 2026-12-06,
   2026-12-07 and 2026-12-08: neither do the errors of the other exit shapes the Validation item
   lists (narrowed 2026-12-07, maintainer decision 2026-12-07, from "no error the exit raises": the
   guarantee is that of the listed shapes, which the unit test runs, not of every possible exit; the
   list closed, maintainer decision 2026-12-08; and it is the guarantee of the transaction and
   connection layers, which that test checks on a fake driver raising finished errors (nothing goes
   through the driver's translation): an error a real driver raises in a listed shape (such as a
   failed COMMIT, ROLLBACK or savepoint request, or a lost connection) passes through the driver's
   error translation (`raise_mapped` in `drivers/errors.py` and its callers, built as Django's
   `DatabaseErrorWrapper`), whose frames keep it alive, and through its traceback and context the
   block's frame, until the cyclic GC runs - #7b PR 2b fixes that, maintainer decision 2026-12-08;
   *amended 2026-12-22 (#7, PR #101): fixed, the driver's translation keeps no error alive, ADR-0003
   Decision 4*);
   in them the drive loop forgets the error it last threw into the core on every way out, and a
   finished transaction's state forgets `rollback_exc`.
   A state kept marked in the executor's `transaction` slot for the owner's next statement (an
   exit whose request failed without ending the transaction or breaking it: refused by the owner
   check, cancelled while it waited for another task's stream close before its ROLLBACK or COMMIT
   on a driver without `rollback_discards_open_streams` (ADR-0001 Decision 7), or an error that
   is not the database's) keeps `rollback_exc` while the pin is open -
   inside an enclosing raw `pin()`, whose next statement the gate refuses with it, until that
   pin's exit - and the pin exit that closes the executor (`PinnedExecutor._invalidate`, the
   block's own or the enclosing raw `pin()`'s, also when it raises) clears the slot and drops the
   error through the Protocol's `forget_rollback_exc()` (revised 2026-12-07: until then only the
   block's own pin exit did, so a state left inside a raw `pin()` kept its error, and the block's
   frames, after that pin ended); a block left after its enclosing raw `pin()` ended, or a nested
   block left after the outermost block's exit (out of nesting order, or refused in another task)
   closed the pin, finds its state already out of the slot. An outermost one leaves no error on it.
   On an executor that is not broken it marks it: the closed pin refuses its request, so the blocks
   it encloses stay open and a nested block left after it can still be left in nesting order
   (Decision 6), as after an outermost exit the owner check refused in another task (an outermost
   exit out of nesting order that closed the pin after its ROLLBACK request returned, or failed with
   a database error, left none open); on a broken executor it sends no request and does not mark it:
   left out of nesting order it clears the state
   as Decision 6 says, and the blocks it encloses then raise that decision's `RuntimeError` (a note
   on a body's exception, Decision 9). A nested one keeps no error on the state but the exception of
   its own body (the exception propagating out of it, also one an inner block raised), which a block
   without a savepoint (also one whose savepoint an exit out of nesting order took away, Decision 6)
   left in nesting order on an executor that is not broken marks it with; it drops any other error:
   the error its own exit marked the state with, if any - the closed pin's `ConcurrentQueryError` of
   its RELEASE or ROLLBACK TO SAVEPOINT (Decision 9) or, for a nested block left out of nesting
   order, which sends no request, the `RuntimeError` of Decision 6 - which still propagates, without
   a cause, or is a note on the body's exception (Decision 9), and the exception an inner block's
   body left there, also once its own marked-exit error was raised from it. A marked-exit error is
   raised, as above, from the error on the state when its exit begins, so that after the pin closed
   it has a cause only when an inner block kept its body's exception there and no block left since
   dropped it, and at most one marked-exit error is raised from that exception each time a block
   keeps it (an exception raised again in an enclosing block's body is kept again; until PR #99
   every later marked-exit error was raised from it, and the errors dropped here were causes too);
   on a broken executor it has none (above) (revised 2026-12-07: the outermost one had dropped the
   error and left the state unmarked, so that a nested `savepoint=False` block left after it raised
   nothing, and a nested one kept its error, and with it its frames, until the cyclic GC ran; fixed
   under the maintainer decision of 2026-12-07; revised 2026-12-08: the nested one dropped the
   body's exception too, so that no marked-exit error had it as its cause; revised 2026-12-22,
   wording only, behaviour unchanged: how many marked-exit errors one kept exception can cause, what
   an outermost exit does on a broken executor once the pin is closed, which outermost exit out of
   nesting order leaves no block open, and which exits add the broken-by note)*). This holds at
   **every** level (*amended 2026-11-30, PR #88:* a block exited out of nesting order raises the
   `RuntimeError` of Decision 6 instead): a nested block that silently loses its writes is the same
   bug as an outermost one, and an outer block can catch the error. At the outermost level the error
   is raised after the pin has exited. A realistic broken case is an `asyncio.timeout` inside the
   block whose `TimeoutError` the block catches. Django passes silently here (*amended 2026-12-01,
   #9, PR #79:* except after a lost connection in a block not marked for rollback: Django's COMMIT
   fails and the block ends with its `OperationalError`); upstream keeps Django's behaviour. D3
   applies to a rollback mark that an error left (the exception of an inner block without a
   savepoint, a failed ROLLBACK TO SAVEPOINT or RELEASE SAVEPOINT, the exception of Decision 9, or
   the `RuntimeError` of an exit out of nesting order; Decision 6; *amended 2026-12-01 (#22, PR
   #90):* or the exception that left `mark_for_rollback_on_error`, ADR-0013 Decision 7) and to a
   broken executor; how a
   block exits after a deliberate `set_rollback(True)` (D6, #20 / #21) is decided when that API is
   introduced.

8. **The rollback gate** (Django's `validate_no_broken_transaction`, the ADR-0001 Decision 10b
   amendment). While `executor.transaction.needs_rollback` is true, every statement (`fetch_all`,
   `execute`, `execute_many`), every stream (`stream()` and entering it) and every savepoint call
   raises `TransactionManagementError` with Django's message, raised `from rollback_exc`, before
   `_run` (so no ADR-0005 event is emitted). The check sits after the owner, closed and busy checks
   and next to the broken check, so a child task still gets `ConcurrentQueryError`. *Amended
   2026-12-01 (#7, PR #99): the broken check now runs before the busy check (closed, owner,
   suspended holder, broken, busy, then this gate; ADR-0001 Decision 10b amendment of the same date), so the gate is
   no longer next to it; a child task still gets `ConcurrentQueryError` first.* BEGIN /
   COMMIT / ROLLBACK are not gated (Django's PEP 249 methods are not either). Reads through
   `aq()` / `aobjects`, `aiterator` and raw SQL on the executor all hit it. Django 6.1 sets
   `rollback_exc` only in `mark_for_rollback_on_error` and never clears it. The port sets it with
   every `needs_rollback = True`: to the exception of a nested block without a
   savepoint, to the `Error` of a failed ROLLBACK TO SAVEPOINT or RELEASE SAVEPOINT, to the
   exception of Decision 9, or (*amended 2026-11-30, PR #88*) to the `RuntimeError` of a nested
   exit out of nesting order (Decision 6), or (*amended 2026-12-01, #22, PR #90*) to the
   exception that left `mark_for_rollback_on_error` in the owner task (ADR-0013 Decision 7). A block that exits without an exception while
   marked keeps the earlier value. It is cleared when the transaction is healthy again (a savepoint
   rollback returned) or has ended. The reset at T:286 holds the value until the branch re-marks or
   clears it. Only `__cause__` differs from Django.

9. **Errors on the exit path never replace the block's exception** (async-correctness rule 4).
   (*Amended 2026-11-30, PR #88:* the one exception is a shared instance refusing an exit from
   another task, Decision 5.) When the block raised, an `Exception` raised by an exit request - including
   `ConcurrentQueryError` from an exit in another task (finalizer) or after `close()` gave up on the
   pin - is attached to the block's exception as a note and the block's exception propagates;
   Django's own `except Error` clauses swallow what they swallow. A `BaseException` (a nested
   cancellation) propagates. On a normal exit, a failing COMMIT or RELEASE raises, as in Django.
   A nested exit that ends with an exception the ported clauses do not handle (an `Exception` that
   is not a `django.db.Error`, or a `BaseException`) first sets `needs_rollback = True` and
   `rollback_exc` to that exception, before the exception propagates or becomes a note. So no
   enclosing block can COMMIT the writes of a block whose savepoint was neither rolled back nor
   released. (In the core this is an `except BaseException` that re-raises, which ADR-0007 allows. For a
   `BaseException` the drive loop ends the core with `close()`, so the core sees only
   `GeneratorExit`; *amended 2026-11-30, PR #88:* `__aexit__`, not the drive loop, then sets
   `rollback_exc` to the original exception.)
   Django closes a connection whose ROLLBACK failed; the port has no such request: an outermost
   exit that did not end its transaction relies on the driver's reset when the pin returns the
   connection (the psycopg driver's `PostgresConnection.reset()` rolls back an open transaction or
   discards the connection). This change makes it a contract item of every driver, the asyncmy
   driver of #7 included (ADR-0003 Decision 7 amendment).

10. **Commit hooks** (D2). `on_commit` checks `callable(func)` first (Django's `TypeError`), then
    the alias: an unknown `using` raises the same `ImproperlyConfigured` as `async_atomic`,
    checked without opening the alias. Then it looks at `current_executor(using)`: a pinned
    executor is checked with `PinnedExecutor.check_owner()` (the closed, owner and - *amended
    2026-11-30, PR #88* - suspended-generator checks, not the busy check: as in Django, a hook may be registered while a stream is open; made public by the
    ADR-0001 amendment), so a call from a child task, or on a pin whose block has exited, raises
    `ConcurrentQueryError` (it is a use of the pinned executor, ADR-0001 Decisions 3 and 5); with
    a `transaction` slot it appends `(set(savepoint_ids), func, robust)`; otherwise (a borrowed
    executor, or a raw pin without a transaction) it runs the callback now: `result = func()`,
    awaited when `inspect.isawaitable(result)`; robust wraps both the call and the await in
    `except Exception` (logged, never a `CancelledError`). After the outermost block has exited its
    pin, and only if `committed` is set (the COMMIT returned normally - not "the list is
    non-empty"), the hooks run sequentially in registration order on the event loop of the block,
    with no connection held by the block: the list is swapped out first, each result is awaited
    when awaitable, a robust failure is logged and the next hook runs, a non-robust failure or a
    cancellation propagates out of `__aexit__` and drops the remaining hooks (as Django). An
    `on_commit` inside a hook runs at once (no pin remains); a hook that queries borrows a
    connection. Logging uses `logger.exception` on `django.db.backends.base`, with
    `getattr(func, "__qualname__", func)` as the name and Django's two messages, so existing
    logging configuration applies. Hooks are at-most-once: a cancellation during the pin exit or
    during a hook drops the remaining hooks although the data is committed, and a cancelled COMMIT
    (outcome unknown, ADR-0001 6c) runs none. Hooks run after the pin's in-flight unit ended, so
    `close(timeout)` does not wait for them (each borrowed query of a hook counts for itself,
    ADR-0001 D10a).

11. **Cancellation.** A `CancelledError` is never thrown into a core and never swallowed.
    (i) A statement cancelled in the body marks the executor broken (ADR-0001 6c); the exit sends
    nothing (Decision 6), the pin exits and the pool drops the closed connection. (ii) A
    cancellation between statements reaches `__aexit__` as the block's exception: the exit core
    sends ROLLBACK (or ROLLBACK TO + RELEASE for a nested block) and `CancelledError` propagates.
    *Amended 2026-12-01 (#7, PR #99): with an unbuffered MySQL/MariaDB stream open, the
    outermost ROLLBACK closes the connection instead of sending it (the server rolls back), so the
    exit does not wait for a drain; a nested exit drains before its ROLLBACK TO for at most 5 s
    while the task is being cancelled, and past that the connection is discarded, the executor is
    broken, the error is the failure of the ROLLBACK TO request, which the ported clause of Decision 6
    (`except Error`: mark for rollback) catches, so `rollback_exc` is that error and `CancelledError`
    keeps propagating; the enclosing blocks send nothing (Decision 6, broken branch). When the stream is being closed
    by another task (a finalizer) and that close does not finish within 5 s (or a cancellation lands
    during the wait), the executor ends the transaction with the discarding ROLLBACK passthrough
    instead (ADR-0001 Decision 7 (2); the outermost ROLLBACK passes it at once, without waiting);
    past the bound, before a nested request it raises `TransactionManagementError`, which the
    ported clause catches in the same way; a cancellation landing during the wait keeps
    propagating as `CancelledError`; the executor is broken either way. In a task that is cancelling with no
    `CancelledError` in flight (a swallowed cancellation, cleanup code), a nested block that exits
    normally raises that error: RELEASE SAVEPOINT fails with it, the ported clause tries ROLLBACK
    TO SAVEPOINT, which the broken executor refuses (that refusal becomes `rollback_exc`), and the
    RELEASE error propagates; before COMMIT the block raises it and no COMMIT is sent.*
    (iii) A second cancellation during that ROLLBACK is handled by the driver (it discards the
    connection, ADR-0003), marks the executor broken, ends the drive loop with `close()` and
    propagates; the pin exits. A cancellation during BEGIN or SAVEPOINT on entry leaves the pin
    with that exception. In every case the pool statistics return to their value before the block
    and no hook runs.

12. **Events and backends.** No new ADR-0005 event kind: BEGIN / COMMIT / ROLLBACK stay
    `transaction` events and SAVEPOINT / RELEASE SAVEPOINT / ROLLBACK TO SAVEPOINT `query` events,
    emitted by the executor passthroughs. The semantics are backend-neutral; MySQL and MariaDB
    are validated once the asyncmy driver (#7) is on `develop` (until then the integration
    tests follow the `XFAIL_UNTIL_ASYNCMY` pattern).
    *Amended 2026-12-01, revised 2026-12-05 and 2026-12-06 (#7, PR #99): an outermost ROLLBACK that the MySQL/MariaDB driver ends by
    discarding a connection with an unbuffered stream open (ADR-0003 Decision 5 (d)) is still one
    `transaction` event, finished without error: it means "the transaction was ended by closing the
    connection without sending ROLLBACK" (the server rolls back), and so does the ROLLBACK the executor passes when its guarded wait
    for another task's stream close, before a savepoint request or the COMMIT, runs out or is
    cancelled (afterwards the transaction is broken), so query counts stay those of
    Django and PostgreSQL. A stream close the driver abandons past its bound while the task is being
    cancelled, and a quiet close inside a `begin()` transaction, whatever the cursor, that loses the connection or fails with
    an error the server did not report, or that the server ends with an error other than the
    statement time limit or `KILL QUERY` (ADR-0003 Decision 5 (d)), is a stream call that
    lost the connection: the transaction is broken and nothing
    follows, so the counts are those of a broken transaction (ADR-0005 Decisions 1 and 7, amended in
    the same PR).*
    *Amended 2026-11-30 (#7, PR #70): PR #70 brings the asyncmy driver and removes
    `XFAIL_UNTIL_ASYNCMY` from `tests/support/backends.py` (the MySQL/MariaDB read differential is
    enforced in PR #70), so the #19 integration tests, when they land, run on MySQL and MariaDB
    without a marker.*

### Divergences from Django's `Atomic` (all deliberate)

| Topic | Django 6.1 / upstream async | `async_atomic` |
|---|---|---|
| `on_commit` | sync; upstream: awaitable connection method | awaitable module function, sync or async callables |
| When hooks run | inside the outermost exit, connection held | after the pin returned the connection (D2) |
| Marked/broken block exits without an exception | silent rollback (*amended 2026-12-01, #9, PR #79:* not after a lost connection in a block not marked for rollback, see the next row) | rollback, then `TransactionManagementError` (D3) |
| Connection lost inside the block (broken; *added 2026-12-01, #9, PR #79*) | ROLLBACK tried (after a normal exit of a block not marked for rollback: COMMIT, then ROLLBACK), then `close()` and a reconnect at the outermost exit; a caught error (block not marked for rollback) ends with the COMMIT's `OperationalError` | after the call that found the loss nothing more is sent at any level (an outermost COMMIT or ROLLBACK that finds it is sent once, with no ROLLBACK after a failed COMMIT) and later calls are refused; a normal exit after a statement, stream or savepoint call found it raises `TransactionManagementError` (Decisions 6, 7; counts in ADR-0005 Decision 7) |
| Decorator on a non-coroutine function | Django: a sync wrapper; upstream: fails when awaited | `TypeError` at decoration (D4) |
| Savepoint id | thread id + per-connection counter | per-transaction counter (D5) |
| Non-autocommit entry, `_from_testcase` | supported | dropped (D5) |
| Failed outermost ROLLBACK | `connection.close()` | the driver's reset on return (Decision 9) |
| Use from another task | Django: connections are per thread; django-async-backend: `RuntimeError` from `validate_task_sharing` | `ConcurrentQueryError` (ADR-0001) |
| `rollback_exc` | set by `mark_for_rollback_on_error` only, never cleared | set with every `needs_rollback = True`, cleared when healthy again |
| Stream open at a nested block's normal exit | server-side cursor survives RELEASE SAVEPOINT | closed before RELEASE; a later read raises |
| Nested exit failing with an exception the ported clauses do not handle | not handled (the savepoint stays) | marks the transaction for rollback (Decision 9) |
| Use of the alias by the iterating code while a generator holding a block is suspended (loop body, after `break`) | runs in the generator's transaction | `ConcurrentQueryError` (Decision 5) |
| A generator's step run by another task inside the generator's block (*#98, PR #108*) | connections are per thread: the same transaction when the steps share a thread | `ConcurrentQueryError` (Decision 5) |
| Blocks exited out of nesting order (a generator left suspended) | reference counting closes a sync generator at once, in nesting order | rollback or rollback mark, then `RuntimeError` (Decision 6) |

## Consequences
+ Django's nesting, `durable`, `needs_rollback` and `on_commit` semantics on the pinned executor,
  with the ported logic unit-testable without a database.
+ Hooks never hold the block's pooled connection, so a slow hook does not pin a connection.
+ A silent loss of writes becomes an error (D3).
- `await on_commit(fn)` is required; a missing `await` registers nothing (only a `RuntimeWarning`).
- Hooks are at-most-once around cancellations after COMMIT; a hook that must run reliably belongs
  in an outbox, as with Django.
- A third drive loop must keep the engine runners' contract; all three are tested against one table
  of cases.
- The pinned `_check` reads one more attribute (`transaction`), on every pinned statement.
- Work inside a block stays in its task (ADR-0001): `gather` children that query, nest a block or
  call `on_commit` raise `ConcurrentQueryError`.
- An async generator that holds a shared `AsyncAtomic` (one entered more than once) and is
  finalized in another task cannot be exited there; its pin is released once the owner task is
  done (Decision 5, amended 2026-11-30, PR #88).
- A block opened inside an async generator serves only that generator's body: while the generator
  is suspended (in the `async for` body as well as after `break`), the iterating task's use of that
  alias raises `ConcurrentQueryError` until the generator runs or is closed (Decision 5, amended
  2026-11-30, PR #88). Sync Django runs such a loop body in the generator's transaction.
- A task that has its own open block on a shared instance and closes (`aclose()`) another task's
  generator holding the same instance gets the shared-instance refusal (`RuntimeError`); its own
  block stays open (the exit is matched by its frame). An exit from a frame that entered no block of
  the instance (`AsyncExitStack`, a helper calling `__aexit__`) leaves the block its own generator
  entered, else the task's last block not entered inside a suspended async generator; an exit of
  another scope's block run inside a generator that holds a record leaves the generator's block
  instead, which fails loudly (out of nesting order). A generator holding a shared instance must be
  closed in its own task.
- An async generator left suspended inside a block (`async for ... break`) makes the enclosing
  block raise `RuntimeError` instead of committing (Decision 6, amended 2026-11-30, PR #88).

## Validation
- unit (`tests/unit/transaction/`): request sequences of the enter and exit cores for every branch
  - normal and exception exit x outermost and nested x sid and `None` x broken; RELEASE failure ->
  ROLLBACK TO + RELEASE then raise, the sid's hooks dropped and the outer block commits without
  them; ROLLBACK TO failure -> `needs_rollback`, original raised; RELEASE failure after a successful
  ROLLBACK TO -> `needs_rollback`, the sid's hooks dropped; COMMIT `DatabaseError` ->
  ROLLBACK then raise; ROLLBACK failure -> original raised; entry with `needs_rollback` or broken
  sends no SAVEPOINT; durable nested -> the exact `RuntimeError` and no request; hook pruning on
  savepoint rollback and clearing on rollback; D3 at nested and outermost levels; a nested exit
  failing with a non-`Error` exception marks the transaction; `rollback_exc` set, kept and cleared
  as Decision 8 says.
- unit: `TypeError` for a non-callable `on_commit` callback and for `@async_atomic` on a sync
  function and an async generator function; bare `@async_atomic`;
  `inspect.iscoroutinefunction(wrapper)`; `on_commit` with an unknown alias raises
  `ImproperlyConfigured`.
- unit: the drive loop, `run_core` and `run_scopeless_core` pass the same throw / close / note
  contract cases (one shared table in `tests/support/`): no `CancelledError` thrown into a core, an `Exception` from `close()`
  noted, an exit-path `Exception` a note on the block's exception.
- unit (drift): a source drift test pins Django's durable and `on_commit` messages, the
  broken-transaction message and the logger name.
- differential: the same cores over the sync runner (`tests/support/sync_runner.py`, which gains
  the six control requests) against Django's `transaction.atomic` on Django's connection -
  `savepoint_ids` compared by shape (a sid or `None`), `needs_rollback` and the hook list after
  each step, cases taken from Django's `tests/transactions` and `tests/transaction_hooks`.
- integration (PostgreSQL; MySQL / MariaDB after #7): the same scenarios through sync `atomic` and
  `async_atomic` on a scratch table with raw SQL on the executor (no write API before #20) give the
  same final rows, the same hook order and the same BEGIN / SAVEPOINT / RELEASE / ROLLBACK TO /
  COMMIT event sequence.
- integration: the gate - after a caught `savepoint=False` failure an `aobjects` read, an
  `aiterator` and raw SQL raise `TransactionManagementError` whose `__cause__` is `rollback_exc`
  and emit no event (a `gather` child gets `ConcurrentQueryError` instead); `rollback_exc` is
  cleared after a successful savepoint rollback; BEGIN / COMMIT / ROLLBACK are not gated; D3 with
  `needs_rollback` and with a broken executor (`asyncio.timeout` caught inside the block).
- integration: a stream left open at a nested and at the outermost exit is closed first and the
  block commits; reading it afterwards raises; `on_commit` works while a stream is open.
- integration: cancellation (i)-(iii), during BEGIN, during SAVEPOINT on entry, during COMMIT
  (no hook runs) and during a hook (the rest dropped, rows committed); pool statistics at their
  baseline after each.
- integration: an async generator finalized in another task exits the block - no COMMIT, the
  original exception preserved, the pin released, the next borrower in autocommit, pool
  statistics at baseline; one holding a nested block and finalized before the outer block exits
  leaves the outer block marked, so it cannot
  COMMIT; *(amended 2026-11-30, PR #88)* a shared instance refuses an exit from another task with
  `RuntimeError` and touches no record - also while it has a single open record and while another
  task runs a block on it - and the pool statistics return to baseline once the owner task is
  collected, also when `rollback_exc` holds the owner through `asyncio.timeout`; an instance with
  no record ignores an exit with an exception and raises `RuntimeError` on one without; an
  instance entered once whose owner task is done but still referenced (by the test, and through
  `rollback_exc` via `asyncio.timeout`) is exited by its generator's finalizer: a ROLLBACK attempt,
  the original exception kept, the pool back at baseline; a `ConcurrentQueryError` at COMMIT leaves no open transaction
  on the pooled connection; `close(timeout)` with an open block.
- unit and integration *(amended 2026-11-30, PR #88)*: blocks exited out of nesting order - an outer
  block around `async for ... break` over a generator that holds a nested block rolls back and
  raises `RuntimeError` (no COMMIT, no hook, the pin returned); a nested block exited before an
  inner one marks the transaction, nulls the sids above it and raises, and every enclosing block
  then fails the same check until the generator is closed; the inner block's later exit sends no
  request; with one shared instance, an outer `async with S:` around `async for ... break` over a
  generator that enters `S` in the same task leaves the outer record (matched by its frame), rolls
  back and raises `RuntimeError`; task B inside its own `async with S:` closing task A's generator
  that holds `S` gets `RuntimeError`, B's block stays open and B's later write commits with it (no
  autocommit) - also when A's generator entered `S` through an `AsyncExitStack`, when the closer is
  itself a generator with its own block on `S` (it keeps its pin), when task A has already ended,
  and when the closed generator holds a separate fresh instance; a kept refusal error does not keep
  the closing task's pin; a generator closed inside a later block of its own task leaves its own
  record (the transaction is marked, no COMMIT); an exit whose `__aexit__` is called from a helper
  frame (`AsyncExitStack`, a helper coroutine) leaves the task's last record, also live, and, around
  `async for ... break` over a generator holding the same shared instance - entered directly or
  through an `AsyncExitStack` inside the generator - skips the generator's record: rolls back and
  raises `RuntimeError` (unit and live); a generator of the task entering through an
  `AsyncExitStack` or a helper and closed inside a later block of the task leaves its own record
  (the transaction is marked, the later block's write is refused, nothing commits; unit and live);
  the remaining limit - another scope's block left inside a generator that holds a record - fails
  loudly (RuntimeError, rollback; unit); a generator entering through an `AsyncExitStack` and
  consumed inside the block leaves its own record.
- unit and integration *(amended 2026-11-30, PR #88)*: an outermost block held by a suspended
  async generator - in the `async for` body and after `break`, a statement, a new block and
  `on_commit` raise `ConcurrentQueryError` and send nothing, no row is committed; nested generators
  (the outer one's body while the inner one holding the block is suspended raises); after a shared
  instance refused the generator's exit, the open pin refuses the owner for good; an `asynccontextmanager` generator's
  block serves its `async with` body; the task borrows again once the generator is closed; a
  shared instance's records go when the owner task is done.
- integration: inside a block, a `gather` child's query, nested block and `on_commit` raise
  `ConcurrentQueryError`; a child's `on_commit` after the block exited raises; another alias nests
  independently, `on_commit(using=other)` included; an `aobjects` read inside the block sees the
  block's uncommitted writes.
- integration: hooks - robust failures logged (logger name and messages through `caplog`), a
  non-robust failure propagates from `__aexit__` with the rows committed, `on_commit` inside a hook
  runs at once, a hook that queries uses a borrowed connection; one shared instance used by N
  concurrent tasks and nested in one task; N concurrent calls of one decorated function use N
  connections.
- e2e: an async view decorated with `@async_atomic` writes and registers a hook; concurrent
  requests through one module-level instance (with `acreate`, #20; until then the scenario stays a
  strict xfail that needs only #20). *(amended 2026-12-22 (#20, PR #106): it passes.)*
- bench-micro: `transaction.empty_block`, `transaction.nested_savepoint`,
  `transaction.on_commit_x10`; pinned `asyncopation.list20` inside a block within noise of
  `develop` (the gate's cost).
- *Added 2026-12-01 (#22, PR #90):* `mark_for_rollback_on_error` (marking only in the owner task, and
  the gate it arms) is validated with ADR-0013's engine tests ([ADR-0013](0013-async-collector-and-adelete.md)
  Validation).
- *Added 2026-12-01 (#7, PR #99):* integration (PostgreSQL, MySQL, MariaDB): an outermost block left
  by an exception or a cancellation while a slow stream is open ends within a bound and captures
  `["BEGIN", "ROLLBACK"]` on every backend; a nested block cancelled once with a drain longer
  than the bound ends within it, `CancelledError` leaves both blocks, the outer block sends no
  ROLLBACK (broken) and its writes are rolled back (MySQL/MariaDB; PostgreSQL closes the stream at
  once and sends ROLLBACK TO and the outer ROLLBACK, so past the bound the counts differ from
  PostgreSQL's as for a broken transaction); the outer block that catches the `TimeoutError` and
  exits with no statement raises the marked-exit `TransactionManagementError` with no cause and a note naming the failure that broke the transaction (`broken_by`); an outer block that catches the `TimeoutError` and goes
  on gets `TransactionManagementError` from its next statement on MySQL/MariaDB.
- *Added 2026-12-01 (#7, PR #99):* integration (PostgreSQL, MySQL, MariaDB; the backend
  differences are separate tests marked `DRAINS_STREAMS_ONLY` / `CLOSES_CURSORS_ONLY`): a
  cancelled block whose stream another task is closing with a slow drain ends without waiting at
  the outermost exit (every backend), and at a nested exit and before COMMIT as soon as the
  cancellation lands (MySQL/MariaDB; PostgreSQL closes its cursor at once and has no such wait);
  a normal nested exit of a cancelling task raises the `TransactionManagementError` with `BEGIN,
  SAVEPOINT, ROLLBACK` captured (MySQL/MariaDB only); a cancelled `savepoint=False` nested block
  drains nothing at its exit (every backend); an outermost block marked for rollback that exits
  normally with a stream open raises the marked-exit error (every backend) and drops the stream's
  connection (MySQL/MariaDB; PostgreSQL closes the cursor and keeps it).
- *Added 2026-12-06, revised 2026-12-07, 2026-12-08 and 2026-12-22 (#7, PR #99):* unit: with the
  cyclic GC off, the error of none of these exit shapes (`EXIT_SHAPES` in
  `tests/support/transaction/unit_atomic.py`; the guarantee of Decision 7 is theirs, and the list is
  closed, maintainer decision 2026-12-08: a further shape is added only by a later amendment under
  its own maintainer decision, and the guarantee stays that of the listed shapes, never of every
  exit; the test runs a fake driver that raises finished errors, none going through the driver's
  error translation, so the item covers the transaction and connection layers: an error a real
  driver raises keeps the block's frame alive through the driver's error translation until
  #7b PR 2b, maintainer decision 2026-12-08; *amended 2026-12-22 (#7, PR #101): no longer, ADR-0003
  Decision 4 and its live test*)
  keeps the block's frame alive: the marked-exit error (marked with and without a cause,
  broken); a COMMIT that gave up waiting for another task's stream close while its task was being
  cancelled, on a driver with `rollback_discards_open_streams` (its wait-bound
  `TransactionManagementError`); an exit out of nesting order (also with a failing ROLLBACK); a
  COMMIT that lost the connection, or failed with an error that is not the database's, or with a
  database error (then rolled back); a ROLLBACK or ROLLBACK TO SAVEPOINT failing after a body error;
  a failed RELEASE SAVEPOINT; a nested exit cancelled during its RELEASE (also with an observer
  subscribed); an exit another task ran that the owner check refused; a state left marked inside a
  raw `pin()` (dropped at that pin's exit); on a driver without `rollback_discards_open_streams`, a
  stream close that fails before COMMIT, RELEASE SAVEPOINT or ROLLBACK, that loses the connection
  before COMMIT, or that is cancelled before COMMIT or ROLLBACK; a wait for another task's stream
  close cancelled before COMMIT, ROLLBACK, RELEASE SAVEPOINT or ROLLBACK TO SAVEPOINT, on a driver
  with and on one without `rollback_discards_open_streams` (without it, a cancelled COMMIT wait
  leaves the state marked until the pin exit; with it, a cancelled wait before COMMIT or a savepoint
  request ends the transaction with the discarding ROLLBACK, and the outermost ROLLBACK does not
  wait, so the pin exit's wait is the one cancelled); a discarding ROLLBACK (a driver with
  `rollback_discards_open_streams`) that fails or is interrupted; on a driver without
  `rollback_discards_open_streams`, with an observer subscribed, a lost connection at COMMIT, a
  failed ROLLBACK after a body error, a failed RELEASE SAVEPOINT, a failed stream close before
  COMMIT and a failed chunk read of a stream (leaving the block, or caught in it); an observer that
  raises a `BaseException` at a COMMIT's finished event, at a failed COMMIT's (then a note on the
  database error), or at the started event of the ROLLBACK after a body error; inside a block, on a
  driver without `rollback_discards_open_streams`, the body of `async with` on a stream that raises
  and whose close then fails (also with the body's exception caught in the block) or loses the
  connection, and a chunk read that fails and whose close then fails (a stream used outside an
  `async_atomic` block, in a raw `pin()`, is not a listed shape); a statement whose driver failure
  an interceptor swallowed or retried; a block left after its enclosing raw `pin()` exited (by its
  own exit, after a nested block with a savepoint left there first, normally or with a body error,
  after a nested block without a savepoint left there with a body error, or by closing an async
  generator stopped inside it); and a nested block left after both that pin and its outermost block,
  with a savepoint or out of nesting order - on Python 3.12, 3.13 and 3.14 (the `check` job runs the
  unit tests on 3.13, the integration job's PostgreSQL legs on 3.12 and 3.14) - and each raises the
  error and reaches the path listed for it, no two shapes alike in both (the path: the driver calls,
  the transaction-control calls that reached the driver, failed ones included, the faults the fake
  driver raised (a queued stream close or chunk read, a failed transaction-control call), the
  observer events with their errors' types, what the scenario's other exits raised or it counted,
  the notes on the raised error and its cause and context chain, whether the scenario reached the
  call it fails or holds, a close under way in another task, and the kind of driver)
  (`test_the_exit_error_does_not_keep_the_block_s_frame_alive`,
  `test_each_exit_shape_raises_its_own_error`, `test_each_exit_shape_reaches_its_own_path`,
  `tests/unit/transaction/test_atomic_exit_errors.py`); the probe itself sees a frame that a local
  keeps alive and turns the cyclic GC back on after its check, every shape names its path, no two
  shapes share both path and error, an `observed-` shape runs the shape it names with an observer
  subscribed, and the scenario of the blocks left after the pin closed closes it by a raw `pin()`
  exit or by a refused outermost exit in another task, as it is told
  (`tests/unit/support/test_unit_atomic_support.py`). On an executor that is not broken, as in
  every case that follows (on a broken one no exit sends a request, so neither the owner check
  nor the closed pin refuses one; Decisions 6 and 7 say what that changes): inside a raw
  `pin()` such a refused exit keeps the state marked, so the owner's next statement raises
  `TransactionManagementError` from the refused exit's error, and that pin's exit, also when it
  raises, leaves the slot empty and the state's error dropped, its mark kept; an outermost block
  left after that pin exited leaves its state marked without an error, so a nested `savepoint=False`
  block left then in nesting order, with no body error before it, raises the marked-exit error
  without a cause, and a nested block that has a savepoint, left so, the closed pin's
  `ConcurrentQueryError`, which it does not keep on the state; a block without a savepoint left in
  nesting order after that pin (also after the outermost block's exit, refused by the closed pin or
  by the owner check in another task, which leaves the blocks open) with a body error keeps that
  exception on the state, the cause of the marked-exit error the `savepoint=False` block enclosing
  it, left then in nesting order without an exception, raises, and that block's exit drops it, so
  that a `savepoint=False` block further out raises that error without a cause (four levels); a
  block with a savepoint left there with a body error has its refused ROLLBACK TO SAVEPOINT noted on
  the body's exception and that error dropped; a nested block left there out of nesting order raises
  its `RuntimeError` (a note on its body's exception when it has one) and keeps neither on the
  state, so that the next block's marked-exit error has no cause; an exception that also left the
  enclosing block's body stays on the state for the next block out, and a block with a savepoint
  between them, whose ROLLBACK TO SAVEPOINT is refused, drops it
  (`tests/unit/transaction/test_atomic_foreign_exit.py`).
- *Added 2026-12-22 (#7, PR #101):* unit: inside a raw `pin()`, after a block whose COMMIT failed with
  an error that is not the database's, a second block is refused with `TransactionManagementError`
  from that error, sends neither BEGIN nor COMMIT, restores the pin's depth and leaves the state
  marked (`tests/unit/transaction/test_atomic_entry.py`).
