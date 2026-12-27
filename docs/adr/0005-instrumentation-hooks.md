# ADR-0005: Instrumentation hooks - observers and interceptors

- Status: Accepted
- Date: 2026-11-24
- Deciders: maintainer (@devgyurak)
- Architect review: APPROVE WITH CHANGES (2026-11-24); required changes incorporated
- Amended: 2026-11-26, bench-micro bound revised 2026-11-30 (#4, PR #74) - Decision preamble (subscribers live in `connection.hooks`, not the `(alias, loop)` registry), Decision 1 (event type `QueryEvent`; `query_started` fires after the connection is acquired, right before the driver call, a call that never reaches the driver emits nothing, pinned `queue_time` is 0; subscribers snapshotted at call start and `query_finished` delivered to that snapshot; rowcount per call; descriptive SQL of transaction control; `many` only for `execute_many`; failing observers logged with the event name while a `BaseException` from an observer propagates after the other observers got the event (one from `query_started` stops the call and still delivers `query_finished`; it never breaks a pinned transaction (except a cancellation leaving the block of an open pinned stream, which reaches the driver), which learns what the driver itself did from a per-call `Outcome`, and a control call it stopped before the driver changes no transaction state; on a failed call it becomes a note on the original, and further `BaseException`s of the same event become notes on the first); an observer returning an awaitable is logged and never awaited; `query_time` excludes the time of `query_started` observers), Decision 2 (SAVEPOINT event text is descriptive), Decision 3 (what a stream `error` is; `GeneratorExit` and consumer errors are a normal close; stream `query_time` runs from open to close), Decision 5 (parameters per observer opt-in `observe(fn, params=True)` or `settings.DEBUG`, unconfigured settings counting as off; never to observers that did not opt in), Decision 6 (`observe()` is a single-use context manager - re-entry raises `RuntimeError`, a coroutine function `TypeError` (also from `add_observer`) - whose exit removes its registration by identity and marks it exited instead of a token reset, so a task started inside the block reports to it only until the block exits; global `add_observer` / `remove_observer` in `asyncopation.connection`, a startup-time call); Validation (scope of "a failing observer": raising an `Exception`; an exception an observer raises never breaks a transaction) and new Validation items (snapshot, params opt-in, pool timeout, scope isolation, bench-micro `hooks.*` cases with 0 observers: at most 0.1 µs per call added in total against the hook-free `src/` of PR #74's base `0b8c93a`, `asyncopation.list20` within noise); approved by: maintainer (@devgyurak), 2026-11-26 (the three clarifications of Decisions 1 and 5: start timing, snapshot, params opt-in), and maintainer (@devgyurak), 2026-11-30 in the PR #74 review (all other items - rowcount and the other details from the architect design check, the preamble relocation, the `BaseException` semantics (including a `query_started` observer stopping the call), `query_time` excluding observer time, the awaitable-returning observer, `DEBUG` off for unconfigured settings, the Decision 6 exit semantics (no token reset; a task started inside the block stops reporting when it exits) and the per-call `Outcome` semantics (an observer's exception never breaks a pinned transaction; a BEGIN / COMMIT / ROLLBACK an observer stopped before the driver changes no transaction state; later `BaseException`s of the same event, and those raised on a failed call, become notes) and the bench-micro bound (at most 0.1 µs per call added by the zero-observer `hooks.*` cases, replacing "within noise" for them)); architect verdict: APPROVE (architect review 2026-11-30, final PR #74 text d0f7235: zero-observer bench bound as a total against 0b8c93a, replacing the earlier 2026-11-30 verdicts)
- Amended: 2026-11-26 (#4, PR #76) - Decision 1 (with interceptors `query_started` fires before the chain, so a suppressed query emits both events without reaching the driver; the bounded-queue observer is `QueueObserver(maxsize=1000)`: drops the incoming event when full and counts it, bound to the loop it was created in), Decision 4 (dispatch on `context["method"]`, context keys `alias` / `method` / `pinned`; order: global outside scoped, first registered outermost; streams and transaction control including savepoints not interceptable; observers wrap the chain - original SQL, `query_time` / `total_time` include the interceptors (`queue_time` does not), rowcount from the returned result; an interceptor running its own query is intercepted again and holds its connection while borrowing another; the connection is acquired before the chain runs; `TypeError` for a `many` / method mismatch, a `context` that is not a mapping, a non-awaitable interceptor result or a wrong result type; `ConcurrentQueryError` for an `execute` call from another task, `RuntimeError` for one after the query, a sequential retry allowed; a `context["method"]` change only between `execute` and `execute_many`, refused before the driver; an interceptor's exception or cancellation never breaks a pinned transaction, while a driver failure an interceptor swallowed, on any attempt, still does), Decision 6 (`intercept()` and `add_interceptor` / `remove_interceptor` follow `observe()` / `add_observer`; observers and interceptors share the tuples, so the fast path stays two checks) and a new Validation item (interceptor cancellation before / after `execute` inside a transaction, a swallowed driver cancellation still breaking it, `execute` from another task, a refused `context["method"]` change never reaching the driver); approved by: maintainer (@devgyurak), 2026-11-26 (scope: interceptors and the bounded-queue observer in this second PR of #4), and maintainer (@devgyurak), 2026-11-30 in the PR #76 review (the details listed here); architect verdict: APPROVE (architect review 2026-11-26, final PR #76 text, replacing the earlier verdict whose changes were applied)
- Amended: 2026-11-30, revised 2026-12-01 after the rebase onto `async_atomic` and the asyncmy driver (#9, PR #79) - Context (Django 6.1's `CaptureQueriesContext` also counts connection-level BEGIN / COMMIT / ROLLBACK, which it logs through `debug_transaction`), Decision 2 (the capture counts both event kinds - every call that passes the executors' `_run` - so its counts match Django 6.1, except a statement, stream or savepoint call the rollback gate refuses and, in a broken transaction (a statement, stream or savepoint call of the block lost the connection or was cancelled), the ROLLBACK (after a block that exits without an exception and is not marked for rollback, the COMMIT and the ROLLBACK) Django still tries, while an outermost COMMIT or ROLLBACK that is the first call to find the connection lost is counted once, failed (added 2026-12-01); `kind` still tells them apart), Decision 7 (the capture itself built only on the observer APIs, the error class of an unknown alias being Django's; the `asyncopation.testing` API: `capture_queries(using="default", *, params=False)` and `assert_num_queries(n, *, using="default")` returning a single-use `QueryCapture` for `with` and `async with`, frozen `CapturedQuery` entries; an entry is recorded on `query_started` and completed from the `query_finished` that carries the same `sql`, `params` and `queue_time` objects; the capture is frozen when the block exits, also on an exception, and a stream still open then counts once, unfinished; the scope is the task tree of the block and only asyncopation's queries; a statement, stream or savepoint call the `async_atomic` rollback gate refuses (ADR-0011 Decision 8) is not counted, and in a broken transaction (a statement, stream or savepoint call of the block lost the connection or was cancelled while it ran) no COMMIT, ROLLBACK or savepoint call follows or is counted and later calls are refused uncounted, an outermost COMMIT or ROLLBACK that is the first call to find the connection lost being sent and counted once, failed, while Django counts the ROLLBACK it tries, or the COMMIT and the ROLLBACK when the block exits without an exception and is not marked for rollback (on MySQL / MariaDB also the later calls in the block and its reconnection's setup statement as the block exits), both sides pinned by integration tests; inside a `TestCase` a rolled-back sync `atomic()` is a savepoint, 4 against 3 (added 2026-12-01); `assert_num_queries` raises the text of Django's `assertNumQueries` failure (`assertEqual` with `longMessage`) and does not assert when the block raised; `n` must be an `int` >= 0; an alias missing from `settings.DATABASES` raises `ConnectionDoesNotExist`), the integration Validation item (marked: checked in this PR with `async_atomic`, #19, and with the same calls on a pinned executor) and new Validation items (the unit capture rules; the integration item on PostgreSQL, MySQL and MariaDB with `async_atomic` and with `pin()` and explicit control calls; a read, a stream and the three savepoint calls the rollback gate refuses counted by Django only; a sync `atomic()` in an outer transaction counted 4 against 3 when it rolls back; a transaction whose connection a second session ended, counted on both sides (with the statement types and the error leaving the block) when a statement, a stream, a nested block's RELEASE SAVEPOINT, the COMMIT or the ROLLBACK finds the loss; unit: finished events matched to their own entries, SAVEPOINT entries and those of two transactions completed, the observer registration gone at exit (also after a failed assertion) and the `async with` exit covered, a statement cancelled inside `async_atomic` captured without a ROLLBACK, a call after a lost connection refused uncounted, the alias unchecked and `DATABASES` unread while settings are not configured; a cancelled `thread_counted` block of the harness leaves no capture open; every differential compares query counts, including the live sync `atomic` / `async_atomic` comparison of ADR-0011's integration Validation item, the `afetch()` and three-way core differentials of ADR-0010's Validation, the step-by-step trace of the `async_atomic` cores on the sync runner, the `alist()` peers comparison, the prefetched-manager, combination-cache and filled-result-cache reads, the driver-level and compile-only comparisons excepted); the integration items were revised at the maintainer's direction after the rebase onto `async_atomic` (#19, PR #88) and the asyncmy driver (#7, PR #70), which replaced the `pin()` stand-in that waited for #19, and the refused-call, broken-transaction and `TestCase` differences and the count comparison of the `afetch()`, core, peers and cache-read comparisons were added in the 2026-12-01 reviews; approved by: maintainer (@devgyurak), 2026-11-30 (`with` and `async with`; the API shape recorded as this in-place amendment of Decision 7; every differential test compares query counts; BEGIN / COMMIT / ROLLBACK counted as Django 6.1 counts them, with the Context and Decision 2 corrected), maintainer (@devgyurak), 2026-12-01 in the PR #79 review (the `afetch()` and fetch-core differentials compare query counts), maintainer (@devgyurak), 2026-12-01 in the PR #79 review (all other details listed here); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-01, final PR #79 text: the Context, Decision 2, Decision 7 and Validation marks checked against `capture.py`, the executor's `_check` / `_control` / `_statement_failed` / `broken` and `exit_core` (refused calls stopped before `_run`, nothing sent once broken, an outermost COMMIT or ROLLBACK that first finds the loss counted once, failed) and against the per-backend broken-transaction counts, statement types and errors, the refused-call counts and the `TestCase` savepoint counts pinned in `tests/integration/test_query_capture.py`, and the count comparison of every differential with the driver-level and compile-only exceptions; 3 required changes applied (the MySQL / MariaDB wording of a nested block's RELEASE SAVEPOINT, the `thread_counted` Validation item added to the Validation section, the COMMIT-then-ROLLBACK statements limited to a block not marked for rollback); replacing the earlier verdicts of 2026-11-30 and 2026-12-01)
- Amended: 2026-12-01 (#22, PR #90) - Decisions 6 and 7 (a pointer and inline limit marks, no behaviour change: the scoped registrations are exposed to stale Context write-backs in Contexts that coroutines share, e.g. the async receivers of one `Signal.asend` - a sibling's registration can be dropped, one put back after its block exited is skipped by `active()`; the "per task tree" sentences of both Decisions are marked as not holding there; not addressed by #22, tracked in #97); approved by: maintainer (@devgyurak), 2026-12-01 in the PR #90 review; architect verdict: APPROVE (architect review 2026-12-01 of the final PR #90 text after the fourth independent review (a2, a3): a pointer and inline limit marks, no behaviour change - the "per task tree" sentences of Decisions 6 and 7 are marked as not holding in a Context coroutines share; only a dropped registration is an exposure, one put back after its block exited being skipped by `active()` (checked against `connection/hooks.py`); Validation items unchanged and not contradicted; tracked in #97, whose decision will amend Decision 6 or record a limit; async-correctness rule 2 names this exception (PR #93); replacing the earlier verdicts of 2026-12-01)
- Amended: 2026-12-01, revised 2026-12-05 and 2026-12-06 (#7, PR #99) - Decision 1 (a `transaction` ROLLBACK event can finish without error although no ROLLBACK was sent: the MySQL/MariaDB driver ended the transaction by closing the connection with a stream open), Decision 7 (a stream close the driver abandons past its bound while the task is being cancelled, and a quiet close in a `begin()` transaction (whatever the cursor) that loses the connection or ends with a server error other than the statement time limit or `KILL QUERY`, is a stream call that lost the connection: the transaction is broken and nothing follows; a COMMIT preceded by such a failed close is neither sent nor counted; a guarded wait for another task's stream close that runs out or is cancelled ends the transaction with one ROLLBACK event, then broken), Validation (new item: the ROLLBACK event's meaning and order with a stream open); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE (architect reviews, oldest first: 2026-12-01 to 2026-12-05, before the PR opened, the drafts and their re-reviews, their changes applied, the last of them (2026-12-05) APPROVE WITH CHANGES, 1 change applied: Decisions 1 and 7 checked against the executor passthroughs and the narrowed quiet-drain rule of ADR-0003 Decision 5 (d); 2026-12-06, first: APPROVE, no change, after the maintainer decision of 2026-12-06: the statement-time-limit wording; 2026-12-06, second: APPROVE, no change: Decision 7's "whatever the cursor"; 2026-12-07, first, second and third: APPROVE, no text changed (the third: emptying `Outcome.failures` on both paths and the observed stream's chunk error after its finished event change no event or breaking rule, and are recorded under ADR-0011 Decision 7's listed shapes); 2026-12-08: APPROVE, 1 NIT applied (the pre-PR entry's wording aligned with ADR-0001, 0003 and 0011), no Decision text changed: an observer's `BaseException` at a COMMIT or ROLLBACK event, no longer referenced by `_emit` once raised, changes no event or propagation rule and is recorded under ADR-0011 Decision 7's listed shapes (maintainer decision 2026-12-08), checked against _emit and the observer-aborts shapes)
- Amended: 2026-12-22 (#97, PR #108) - Decisions 6 and 7 (scoped registrations are also kept per Context, so a Context write-back between coroutines that share one no longer drops them; this resolves the open limit of the #22 pointer) and Validation; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: REJECT of the first draft (Context identity, wording), then APPROVE after the fixes
- Amended: 2026-12-25 (#130, PR #136) - Decision 4 (`execute` also carries the reads of `raw()`); decided by [ADR-0022](0022-raw-queries.md); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0022, 2026-12-25, required changes applied)
- Amended: 2026-12-27 (#157, PR #166) - Decision 7 (what Django and asyncopation count on Oracle after a lost connection and a refused COMMIT); approved by: maintainer (@devgyurak), 2026-12-27 (confirmed in the session that wrote PR #166: the ROLLBACK after a failed COMMIT, with ADR-0024 Decision 10); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-27, required changes applied)

## Context
`asyncopation.testing` (top layer) needs to capture executed SQL (`assert_num_queries`, issue
#9), and users need logging/telemetry. Lower layers must not know about `testing`, and
monkeypatching executors from the top would be fragile. Django's sync path offers
`connection.execute_wrapper()` (`wrapper(execute, sql, params, many, context)`,
`django/db/backends/utils.py`) and `CaptureQueriesContext`, which counts SAVEPOINT statements but
not connection-level BEGIN/COMMIT. *Amended 2026-11-30 (#9, PR #79): it counts them too - Django
6.1 logs connection-level BEGIN / COMMIT / ROLLBACK in `connection.queries` through
`debug_transaction` (defined in `django/db/backends/utils.py`, called from
`django/db/backends/base/base.py`), so `assertNumQueries` counts them.*

Prior art:
- EF Core separates diagnostics (observe only) from interceptors (`IDbCommandInterceptor`, can
  suppress with `InterceptionResult.SuppressWithResult`). Prisma ADR 271 does the same split.
- Ecto telemetry: one `[:repo, :query]` event with timings and metadata.
- SQLAlchemy events are sync-only under asyncio (registered on `sync_engine`).
- django-async-backend keeps Django's `execute_wrappers` and `queries_log`.

## Options
### A - Monkeypatch-based capture in `testing`
+ no core API. - breaks on refactors, invisible to users, no telemetry story.

### B - Single interceptor chain (Django `execute_wrapper` shape)
+ familiar. - every observer can accidentally alter execution.

### C - Synchronous observers + async interceptors
+ observing is safe, cheap and cannot add await points; interception is explicit.
- two mechanisms to document.

## Decision
**C**, registered on the registry (`asyncopation.connection`, ADR-0004) and fired by the executors
(*Amended 2026-11-26 (#4, PR #74):* the subscribers are held by `asyncopation.connection.hooks` -
a process-wide immutable tuple and a contextvar - not by the `(alias, loop)` registry of ADR-0004,
since an observer is not tied to an alias or a loop):

1. **Observers** are synchronous callables only (awaiting them would add latency and cancellation
   points; not awaiting them would be fire-and-forget, forbidden by async-correctness rule 6).
   Events: `query_started` / `query_finished` with `alias, kind (query | transaction), sql, params,
   many, rowcount, error, queue_time, query_time, total_time`. Exceptions in observers are logged,
   never propagated. Async consumers use a provided bounded-queue observer they drain themselves.
   *Amended 2026-11-26 (#4, PR #76):* `asyncopation.connection.QueueObserver(maxsize=1000)`,
   registered like any observer; when its queue is full the incoming event is dropped and counted
   in `dropped` (it never blocks and never creates a task; it may wake a waiting consumer); it is bound to the event loop it was created in
   (created inside the running loop), and an event delivered from another loop is dropped and
   counted. It has `get()`, `get_nowait()` and `async for` (which never ends by itself: break out
   or cancel the consumer).
   *Amended 2026-11-26 (#4, PR #74):* both events are one frozen `QueryEvent` (field `name` is
   `query_started` or `query_finished`; times in seconds from `time.perf_counter`; a started event
   has `rowcount`, `error`, `query_time` and `total_time` set to `None`). `query_started` fires
   after the connection is acquired, right before the driver call: a call whose connection is
   never acquired (a pool timeout) emits no event, and `queue_time` (the wait for a pooled
   connection) is 0
   on a pinned connection; `total_time = queue_time + query_time`. The executor snapshots the
   subscribers (global, then scoped) when the call starts, and `query_finished` goes to that same
   snapshot, also when a stream is closed by a finalizer in another task or context.
   *Amended 2026-11-26 (#4, PR #76):* with interceptors, `query_started` fires before the
   interceptor chain (still after the connection is acquired), so a query an interceptor
   suppresses never reaches the driver yet emits both events. `rowcount`:
   `fetch_all` the number of rows returned, `execute` / `execute_many` `ExecResult.rowcount` as is
   (`-1` = unknown), a stream the rows read until it closed (also when left early), transaction
   control and any failed call `None`; `many` is true only for `execute_many` (`params` is the
   batch). Transaction-control events carry a descriptive, backend-neutral `sql` (`BEGIN`,
   `COMMIT`, `ROLLBACK`, `SAVEPOINT <sid>`, `RELEASE SAVEPOINT <sid>`, `ROLLBACK TO SAVEPOINT
   <sid>`; the driver API takes no SQL for them) and no `params`. An observer that raises an
   `Exception` is logged on `asyncopation.connection` with the event name, the other observers
   still run and the query goes on; a `BaseException` is never swallowed: it is raised once the
   other observers got the event (further ones of the same event become notes on it), and when
   it comes from a `query_started` observer the call does
   not reach the driver and `query_finished` is still delivered, with it as `error`. An exception
   an observer raises never marks a pinned transaction broken (the connection never saw it: the
   pinned executor learns what the driver itself raised, and whether the call reached it, from a
   per-call `Outcome`; a BEGIN / COMMIT / ROLLBACK an observer stopped before the driver changes no
   transaction state; the one exception is a cancellation that leaves the block of an open pinned
   stream, which is thrown into the driver's stream and discards the connection), and
   one a `query_finished` observer raises while the call already failed is attached to the
   original exception as a note instead of replacing it. An observer that returns
   an awaitable is logged (a coroutine is closed, never awaited). `query_time` starts after the
   `query_started` observers returned, so their own time is in neither `queue_time` nor
   `query_time`.
   *Amended 2026-12-01 (#7, PR #99): a `transaction` event for ROLLBACK means the executor passed
   the ROLLBACK to the driver and the transaction ended; it finishes without error also when the
   MySQL/MariaDB driver ended it by closing the connection without sending ROLLBACK, because an
   unbuffered stream was still open at the outermost ROLLBACK (the server rolls back; ADR-0003
   Decision 5 (d), ADR-0011 Decision 12). Counts therefore stay those of Django and PostgreSQL.
   The same holds for the ROLLBACK the executor passes when its guarded wait for a stream close
   under way in another task runs out or is cancelled, before a savepoint request or the COMMIT
   (ADR-0001 Decision 7 (2)):
   one `transaction` event, finished without error, after which the transaction is broken. On MySQL / MariaDB the ROLLBACK event of the outermost
   exit starts and finishes while the still-open stream's own event is unfinished (the stream is
   closed after the ROLLBACK, ADR-0001 Decision 7 (1)); on PostgreSQL the stream's event finishes
   first.*
2. **Counting semantics** match `CaptureQueriesContext`: SAVEPOINT statements have `kind=query`;
   connection-level BEGIN/COMMIT/ROLLBACK have `kind=transaction`. *Amended 2026-11-26 (#4, PR
   #74):* the `sql` of a SAVEPOINT event is the descriptive text of Decision 1, not the quoted
   statement the backend ran. *Amended 2026-11-30 (#9, PR #79):* the counts of
   `asyncopation.testing` (Decision 7) cover both kinds - every call that passes the executors'
   `_run`: statements, streams, savepoints and BEGIN / COMMIT / ROLLBACK - because that is what
   Django 6.1's `CaptureQueriesContext` counts (see Context); `kind` still separates them for an
   observer that wants statements only. The server-info probe does not pass `_run` and is not
   counted (Django's capture opens its connection before it starts counting). *Amended 2026-12-01
   (#9, PR #79):* two exceptions, detailed in Decision 7 with the `TestCase` difference and
   per-backend counts: a statement, stream or savepoint call the `async_atomic` rollback gate
   refuses (ADR-0011 Decision 8) is refused before `_run`, while Django counts it; and in a broken
   transaction (a call of an `async_atomic` block other than its outermost COMMIT / ROLLBACK - a
   statement, stream or savepoint call - lost the connection or was cancelled while it ran) no
   COMMIT, ROLLBACK or savepoint call follows, since the server rolls back by itself (ADR-0011
   Decision 6), while Django counts the ROLLBACK it tries (after the COMMIT it also tries and counts
   when the block exits without an exception and is not marked for rollback; on MySQL / MariaDB
   more), and later calls are refused before `_run`. An outermost COMMIT or ROLLBACK that is the
   first call to find the connection lost is sent and counted once, failed.
3. **Streams:** `query_started` fires when the stream opens; `query_finished` when it closes, with
   the total number of rows read as `rowcount`. *Amended 2026-11-26 (#4, PR #74):* a stream's
   `error` is a failure of the driver (opening, reading a chunk, closing) or a cancellation; an
   exception raised by the consuming code inside the block, and `GeneratorExit` (an async generator
   closed early), are a normal close (`error` is `None`). Its `query_time` runs from open to close,
   so it includes the consumer's time between chunks.
4. **Interceptors** are an async chain with Django's signature `wrapper(execute, sql, params, many,
   context)`; `execute` returns the driver result (`list[tuple]` or `ExecResult`). Returning without
   calling `execute` suppresses the query with a supplied result (test doubles). Streams are not
   interceptable in v1. *Amended 2026-11-26 (#4, PR #76):* they wrap `fetch_all`, `execute` and
   `execute_many`; streams and transaction control, savepoints included (the driver API takes no SQL
   for them), are not interceptable in v1. `context` is `{"alias", "method", "pinned"}` and the
   innermost `execute(sql, params, many, context)` runs the driver method named in
   `context["method"]`: a `many` that does not match it, a method that is not interceptable, an
   interceptor that returns a non-awaitable, a `context` that is not a mapping, and a chain
   result that is not a `list` (`fetch_all`) / `ExecResult` raise `TypeError`. The innermost `execute` must be awaited in the task running
   the query: a call from another task (which is also the only way two calls could overlap) raises
   `ConcurrentQueryError` (ADR-0001 owner rule; the connection never outlives the chain), and a
   call after the query is over raises `RuntimeError`; a sequential retry is allowed (a driver
   failure of an earlier attempt still breaks a pinned transaction). An interceptor may change
   `context["method"]` only to a method with the caller's result type (`execute` <->
   `execute_many`); any other change raises `TypeError` before the driver is called. Global
   interceptors run outside scoped ones; within each, the first
   registered is the outermost (Django's `execute_wrappers` order). The connection is acquired
   before the chain runs (as in Django), so an interceptor that awaits holds it, and test doubles
   still need a driver (`RecordingDriver`). Observers wrap the whole chain: a suppressed or
   rewritten query still emits both events with the caller's SQL, `query_time` and `total_time`
   include the interceptors' time (`queue_time` stays the wait for a pooled connection) and
   `rowcount` follows the result the chain returned. An interceptor that runs a query itself is
   intercepted again (guard against recursion), and on a borrowed connection it borrows a second
   one while holding the first (it can exhaust the pool); inside a pinned block it gets
   `ConcurrentQueryError`. An
   exception or cancellation raised by an interceptor while the driver is not running never marks
   a pinned transaction broken (the per-call `Outcome` of Decision 1 records every failure the driver itself raised,
   on every attempt); a driver failure an interceptor catches and replaces with a result still does.
   *Amended 2026-12-25 (#130, PR #136): a `raw()` query, a read, runs as `execute`; an interceptor that answers one sets the
   `rows` and `columns` of its `ExecResult` ([ADR-0022](0022-raw-queries.md)).*
5. **Parameters** are included in events only when `settings.DEBUG` is true or capture explicitly
   requests them (secrets in logs). *Amended 2026-11-26 (#4, PR #74):* the request is per observer,
   `observe(fn, params=True)` (or `add_observer(fn, params=True)`); an observer that did not opt in
   gets `params=None` even when another observer of the same query opted in, unless
   `settings.DEBUG` is true; settings that are not configured or not loaded yet count as `DEBUG`
   off.
6. **Scoped registration:** `with asyncopation.observe(fn):` / `intercept(fn)` store an immutable
   tuple in a contextvar (set/reset with a token), so capture is per task tree (*amended 2026-12-01
   (#22, PR #90): not in a Context coroutines share, see below*); global registration
   is also available. *Amended 2026-11-26 (#4, PR #74):* `observe()` returns a single-use
   synchronous context manager (entering it twice raises `RuntimeError`; a coroutine function is
   rejected with `TypeError`, by `add_observer` too). Entering sets the contextvar to a new
   tuple; exiting does not reset
   the token (that would bring back a block exited out of order, and fails when the block exits in
   another Context, as an async generator finalized by another task does) but removes its own
   registration by identity from the current tuple and marks it exited, so a Context that still
   holds it stops reporting to it: a task started inside the block (which copied the context)
   reports to it only until the block exits; calls already started keep their snapshot. Global
   registration is `add_observer(fn, *, params=False)` / `remove_observer(fn)` in
   `asyncopation.connection`: a startup-time call, like `configure`, that replaces an immutable
   module-level tuple without a lock (`remove_observer` matches the function by equality, most
   recent registration first). Only `observe` (and `intercept`) are re-exported at the package
   root. *Amended 2026-11-26 (#4, PR #76):* `intercept(fn)` is the same single-use context manager
   and `add_interceptor(fn)` / `remove_interceptor(fn)` the same global registration (in
   `asyncopation.connection`); observers and interceptors share the two tuples, so the
   zero-subscriber path stays two empty-tuple checks (*#97, PR #108:* and an empty-dict check,
   Decision 6).
   *Amended 2026-12-01 (#22, PR #90) - open limit, a pointer only:* coroutines can share one
   Context (Django's `Signal.asend` runs every async receiver of one send in one shared Context),
   and code that copies a Context and writes it back later (a nested `asend`, asgiref's
   `sync_to_async`) can overwrite the scoped tuple of a coroutine sharing it with a stale value: a
   sibling's `observe()` / `intercept()` block dropped (one put back after it exited is harmless:
   it is marked exited and `active()` skips it). "Per task tree" does not hold there. Not addressed by #22; tracked in #97 (the decision - fix, as #22 did for
   pins in ADR-0001 Decision 3, or a documented limit - will amend this Decision).
   *Amended 2026-12-22 (#97, PR #108) - resolved:* entering a scoped block also records its
   registration in a module table keyed by the `id()` of the entering task's Context, as weak
   references (the open block holds the registration; a reused id is told apart by the
   registration's weak Context reference). `active()` adds the open registrations of the current
   task's Context that the tuple lacks, in the order their blocks were entered, and puts them back
   into the tuple, so tasks started afterwards inherit them; the exit removes the record in
   whichever Context it runs. The signal sends of the engine do the same before `asend` copies the
   Context. Within a shared Context a registration is visible to every coroutine sharing it, as
   before. A block entered outside a task, or in a Context entered with `Context.run`, is held
   by the contextvar alone. Limit: a task created after its parent's registration was dropped and
   before the parent's next query or engine send does not inherit it. Limit: a block inside an async
   generator follows the task that entered it; what a step run by another task does is observed only
   when that task inherited the registration (the pins' counterpart is refused, ADR-0001 Decision 3,
   #98). Cost: one empty-dict check per call while no scoped block is open; while one is open anywhere in
   the process, one lookup of the task and its Context per call in every task (measured: about 0.1 µs).
7. `asyncopation.testing` is built only on these APIs. Materialization (`decode`) timing is not part
   of v1 events. *Amended 2026-11-30, revised 2026-12-01 (#9, PR #79):* the capture itself is
   built only on these APIs (the `ConnectionDoesNotExist` it raises for an unknown alias is
   Django's class, imported through `_django.query`); the API is
   `capture_queries(using="default", *, params=False)` and `assert_num_queries(n, *,
   using="default")` (keyword-only `using`, as in Django's `assertNumQueries`; the callable form
   `assertNumQueries(n, func, *args)` is not in v1). Both return a `QueryCapture`, a single-use
   context manager for `with` and `async with` (`__aenter__` / `__aexit__` delegate to the
   synchronous methods: entering and exiting do no I/O; entering twice raises `RuntimeError`, as
   `observe()` does) that registers `observe(fn, params=params)` and records the events of its
   alias. `len()`, iteration, indexing and `captured_queries` give frozen `CapturedQuery` entries
   (`sql`, `params`, `many`, `rowcount`, `error`, `time` = `query_time`), in start order. An entry
   is recorded on `query_started` and completed from the `query_finished` that carries the same
   `sql`, `params` and `queue_time` objects as its start (the finished event copies them; calls on
   pinned connections of sibling tasks share the `queue_time` object `0.0`, so two such calls with
   the same SQL object that overlap may swap their details, never the count). The capture is frozen
   when the block exits, also when it raised (Django's view of a block that raised keeps growing): a
   stream still open then counts once with `time` and `rowcount` `None`, and a later
   `query_finished` is ignored. The scope is the task tree of the block (Decision 6; *amended
   2026-12-01 (#22, PR #90): not in a Context coroutines share, see below*), not a
   connection: queries of `gather` children are captured, a capture inside a child sees only that
   child, and queries the sync ORM or Django core async run are not captured. `sql` is the statement
   as passed (placeholders unsubstituted) and transaction control has the descriptive text of
   Decision 1, so only counts compare with Django. A statement, stream or savepoint call the
   `async_atomic` rollback gate refuses (ADR-0011 Decision 8) is refused before `_run` and is not
   counted; Django counts it (its `debug_sql` logs the refused call in a `finally`). In a broken
   transaction (a call of an `async_atomic` block other than its outermost COMMIT / ROLLBACK - a
   statement, stream or savepoint call - lost the connection or was cancelled while it ran, ADR-0001
   6c) no COMMIT, ROLLBACK or savepoint call follows or is counted at any level and later calls in
   the block are refused before `_run`; when the outermost COMMIT or ROLLBACK is the first call to
   find the connection lost (the session ended while the block was idle), that call is sent and
   counted once, failed. Django counts the ROLLBACK it still tries after a lost connection, or the
   COMMIT and then the ROLLBACK when the block exits without an exception and is not marked for
   rollback (`debug_transaction` logs
   each in a `finally`), and on MySQL / MariaDB also the later calls in the block, the ROLLBACK TO
   SAVEPOINT a nested block tries after its failed RELEASE SAVEPOINT included (mysqlclient creates
   the cursor without the server; on PostgreSQL psycopg refuses it before Django logs the call) and,
   as the block exits, the setup statement of its reconnection (the exit's `set_autocommit(True)`
   reconnects after the failed ROLLBACK closed the connection, and `init_connection_state` runs it
   through `self.cursor()`). Integration tests pin both sides on the three backends for a block that
   ran one statement before a second session ended its connection (Django against asyncopation,
   MySQL / MariaDB in brackets): a statement or stream that finds the loss 4 (5) against 3; a
   statement with its error caught 5 (6) against 3, and with one later statement 5 (7) against 3; a
   nested block's RELEASE SAVEPOINT that finds it 5 (7) against 4; a COMMIT 4 (5) against 3; a
   ROLLBACK 3 (4) against 3. Inside Django's `TestCase` the sync `atomic()` is a savepoint of the
   test's transaction while `async_atomic` runs its own transaction on its own connection, so a
   block that rolls back counts 4 in Django (SAVEPOINT, the query, ROLLBACK TO SAVEPOINT, RELEASE
   SAVEPOINT) and 3 here (BEGIN, the query, ROLLBACK); a block that commits counts the same.
   `assert_num_queries` raises `AssertionError` with the text Django's `assertNumQueries` raises
   (its `assertEqual` with `longMessage`: `"%d != %d : %d queries executed, %d expected\nCaptured
   queries were:\n"` and one `"%d. %s"` line per query) and asserts nothing when the block raised
   (its exception propagates). `n` must be an `int` >= 0 (`TypeError` / `ValueError`); an alias that
   is not a `str` raises `TypeError`, one missing from `settings.DATABASES` (read only once settings
   are configured) `ConnectionDoesNotExist`, the error of `connections[alias]`.
   *Amended 2026-12-01 (#22, PR #90) - open limit, a pointer only:* the capture is an `observe()`
   block, so in a Context shared by coroutines it inherits Decision 6's exposure to stale
   write-backs (a `capture_queries` / `assert_num_queries` block inside one receiver of a send can
   lose its registration, and so miss queries); tracked in #97.
   *Amended 2026-12-22 (#97, PR #108): resolved with Decision 6; the capture keeps its registration.*
   *Amended 2026-12-01, revised 2026-12-05 and 2026-12-06 (#7, PR #99): on MySQL/MariaDB a stream close that the driver abandons
   past its 5 s bound while the task is being cancelled (ADR-0003 Decision 5 (c)), and a quiet close
   (the stream's body failed) inside a `begin()` transaction, whatever the cursor, that loses the connection or fails with an
   error the server did not report, or that the server ends with an error other than the statement
   time limit or `KILL QUERY` (ADR-0003 Decision 5 (d), maintainer decisions
   2026-12-05 and, for a buffered cursor, 2026-12-06), count as a stream call that lost the connection: the transaction is broken and no COMMIT, ROLLBACK or savepoint
   call follows or is counted. Where that close precedes the block's COMMIT (a task that swallowed
   a cancellation without `uncancel()`), the close's failure is the COMMIT request's failure
   (ADR-0011 Decision 3): the COMMIT is neither sent nor counted, unlike the outermost COMMIT above
   that is the first call to find the connection lost. When the guarded wait for a stream close
   under way in another task, before a savepoint request or the COMMIT, runs out or is cancelled,
   the executor ends the transaction with the ROLLBACK passthrough (ADR-0001 Decision 7 (2)): one
   ROLLBACK `transaction` event, finished without error, after which the transaction is broken and
   nothing else is counted.*
   *Amended 2026-12-27 (#157, PR #166), Oracle: Django against asyncopation, for a connection that a second session ended: a statement or stream
   that finds the loss 4 against 3; a statement with its error caught 4 against 3, and with one later statement 5 against 3; a COMMIT 3 against 3;
   a ROLLBACK 3 against 3. The release of a savepoint sends nothing (ADR-0024 Decision 9), so after a nested block the next call finds the loss: the
   COMMIT, 5 against 5, or a statement, 6 against 5. Django counts no ROLLBACK after a COMMIT that failed with an error of the driver's own class
   (ADR-0024 Decision 10), because `atomic()` does not catch it. For the same reason a COMMIT refused with `ORA-02292` counts one more here: we send
   the ROLLBACK.*

## Consequences
+ Unblocks #9 without layer violations. + OpenTelemetry integration is an observer, not core code.
- Hooks are on the hot path: with no subscribers the cost must be two empty-tuple checks (global
and scoped; *#97, PR #108:* and an empty-dict check), benchmarked.

## Validation
- unit: observer sees every statement of an `alist` with correct SQL; a failing observer does not
  fail the query. *Amended 2026-11-26 (#4, PR #74):* "failing" means raising an `Exception`; a
  `BaseException` is raised after the other observers got the event (Decision 1), and an
  exception an observer raises never marks a pinned transaction broken (the connection never saw
  it; `rollback()` still sends ROLLBACK), except a cancellation that leaves the block of an open
  pinned stream (thrown into the driver's stream, which discards the connection).
- unit: interceptor suppression returns the supplied rows and the driver is never called.
- integration: `assert_num_queries` counts equal Django's `assertNumQueries` for an atomic block
  with savepoints. *Amended 2026-11-30, revised 2026-12-01 (#9, PR #79): checked with
  `async_atomic` (#19) and with the same calls on a pinned executor (see the #9 item below).*
- bench-micro: `alist` overhead with zero subscribers within noise of the hook-free baseline.
- *Amended 2026-11-26 (#4, PR #74; bench-micro bound revised 2026-11-30), added:* unit: a borrowed
  call whose connection is never acquired (pool timeout) emits no event; a stream opened inside
  `observe()` and closed after the block exited, or from another task, delivers `query_finished` to
  the observers snapshotted at its start; parameters reach only observers that opted in (all of them
  under `settings.DEBUG`); scoped observers reach `gather` children, and an `observe()` inside a
  child reaches neither the parent nor a sibling. bench-micro: each `hooks.*.s0` executor case on a
  `RecordingDriver` adds at most 0.1 µs per call (p50, paired alternating runs on a quiet machine)
  over the same case on the hook-free `src/` of PR #74's base (`0b8c93a`). The bound is the total
  for the zero-observer path, not an allowance per later change. `asyncopation.list20` (the `alist`
  case above) stays within noise.
- *Amended 2026-11-26 (#4, PR #76), added:* unit: inside `pin` + `begin()`, an interceptor that
  raises or is cancelled before calling `execute`, and one cancelled after `execute` returned, leave
  the transaction unbroken and `rollback()` sends ROLLBACK; a driver cancellation inside the chain
  still breaks it, also when an interceptor swallows it; an interceptor that runs `execute` in
  another task gets `ConcurrentQueryError` and the connection is not used after the chain
  returned; a refused `context["method"]` change never reaches the driver.
- *Amended 2026-11-30, revised 2026-12-01 (#9, PR #79), added:* unit
  (`RecordingDriver`): every statement, stream, savepoint and BEGIN / COMMIT / ROLLBACK is captured,
  also a failed call, a query an interceptor answered and a call an observer stopped before the
  driver; only the captured alias; parameters only with `params=True`; a stream closed inside the
  block is complete, one still open at exit counts once unfinished and stays so; overlapping calls
  with the same SQL object keep their own rowcount; a parent capture sees its `gather` children, a
  capture in a child sees neither its parent nor a sibling; the capture is frozen at exit, also when
  the block raised; a second entry raises `RuntimeError` (`with` and `async with`);
  `assert_num_queries` raises Django's `assertNumQueries` text and skips the assertion when the
  block raised; argument checks; a finished event carries the same `sql`, `params` and `queue_time`
  objects as its start, and each entry is completed from its own finished event (pinned calls of
  sibling tasks finishing in reverse order: different SQL objects, the same SQL object with other
  `params` objects, an `execute` and an `execute_many`), with `time` its `query_time`; SAVEPOINT /
  RELEASE / ROLLBACK TO entries are completed, and so is every entry of two pinned transactions in
  one capture; the capture's observer registration is gone once its block exits, also when the block
  raised or `assert_num_queries` failed, and a statement run or a stream closed after the block is
  not captured (each with `with` and `async with`); a statement cancelled inside `async_atomic` is
  captured with its cancellation and no ROLLBACK follows, and after a statement that lost the
  connection a later call in the block is refused and not captured (broken transaction); an alias is
  not checked, and `settings.DATABASES` not read, while settings are not configured.
  integration (PostgreSQL, MySQL, MariaDB): the integration item on an atomic
  block with savepoints runs with nested `async_atomic` blocks and, for the executor's own control
  calls, with `pin()` and the calls Django's nested `atomic()` blocks make (`begin()`; `savepoint()`
  / `release_savepoint()`; `rollback_to_savepoint()` then `release_savepoint()` for a block that
  raised; `commit()` or `rollback()`), each against the same script under Django's
  `CaptureQueriesContext` in autocommit: equal counts and the same statement types in order; a
  read, a stream and the three savepoint calls the rollback gate refuses (all but the read on the
  block's pinned executor: no public API reaches the gate with them) are counted by Django only (3
  against 2, and 4 against 3 for a RELEASE or ROLLBACK TO of a savepoint made before the
  transaction was marked); a sync `atomic()` inside an outer transaction (as in a `TestCase`)
  counts 4 against 3 when it rolls back and 3 against 3 when it commits; a transaction whose
  connection a second session ended after its first statement (only the session id the block read is
  ended) counts as Decision 7 records, on each side, when a statement finds the loss (uncaught,
  caught, with a later statement), when a stream, a nested block's RELEASE SAVEPOINT, the COMMIT or
  the ROLLBACK does, with the statement types each side captured and the error that leaves the
  block. A `thread_counted` block of the harness cancelled while it enters, or in its body and again
  while its exit waits for the worker thread, leaves no capture open (the debug cursor is off
  afterwards, `tests/integration/test_harness_selfcheck.py`). Every differential test of the harness
  compares the query counts of both sides, on error paths too: the result differentials, the live
  sync `atomic` / `async_atomic` comparison of ADR-0011's integration Validation item
  (`tests/integration/transaction/test_atomic_differential.py`), the `afetch()` differential and the
  three-way core differentials of ADR-0010's Validation (count / exists / aggregation, fetch,
  single-level prefetch and its requests; the async runner counted by `capture_queries`, not by the
  requests the core made), the step-by-step trace of the `async_atomic` cores on Django's sync
  connection against `atomic()` (`tests/integration/transaction/test_cores_sync_runner.py`), the
  `alist()` peers comparison, the reads of prefetched managers (`alist()` and `all().alist()`
  included) and filled combination operands, the `all()` after an `alist()` of a manager wrapper,
  and the reads of a filled result cache (`acount()` / `aexists()` / `afirst()`, a second `async
  for`) against Django's same read of a filled cache. The driver-level comparisons (a driver call
  against the same call on Django's sync cursor, psycopg or mysqlclient) run below the executors,
  where these events and counts do not exist, and the compile-only differentials (ADR-0008,
  `tests/integration/test_compile_scope_differential.py`,
  `tests/integration/test_compose_sql_live.py`) run no query.
- *Added 2026-12-01 (#7, PR #99):* integration (PostgreSQL, MySQL, MariaDB,
  `tests/integration/transaction/test_stream_exits.py`; the backend differences are separate tests
  marked `DRAINS_STREAMS_ONLY` / `CLOSES_CURSORS_ONLY`): an outermost block left by an error or a
  cancellation with a stream open counts one `transaction` ROLLBACK event, finished without error,
  on every backend; on MySQL/MariaDB that event finishes before the still-open stream's event
  (`test_the_mysql_family_finishes_the_rollback_event_before_the_stream_s`), on PostgreSQL after
  it (`test_a_closing_backend_finishes_the_stream_event_before_the_rollback`).
- *Amended 2026-12-22 (#97, PR #108), added:* unit: an `observe()`, `intercept()` and
  `capture_queries()` block sees the next statement after a sibling's nested `asend` or
  `sync_to_async` wrote a stale Context back, also between two receivers of one real send;
  interceptors keep their order; a child started after the owner's next statement and a receiver of
  the engine's send are observed; a block that exited is not revived; no record outlives its block.
