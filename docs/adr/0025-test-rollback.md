# ADR-0025: Tests that roll back, behind the driver

- Status: Accepted
- Date: 2026-12-27
- Deciders: maintainer (@devgyurak), 2026-12-27 (confirmed in the session that wrote PR #168)
- Architect review: APPROVE WITH CHANGES (2026-12-27); the required changes are in this text
- Amends: [ADR-0004](0004-lifecycle-and-registry.md) Decision 5 (`close()` keeps an entry that `rolled_back()` holds) and Decision 6 (the driver of an entry can be exchanged), and
  [ADR-0016](0016-django-connection-guard.md) Decision 3 (an open `rolled_back()` counts like an open block)
- Amended: 2026-12-28 (#159, PR #171, PR #173) - Consequences (database sessions and logins in tests that roll back); decided by [ADR-0026](0026-authentication-and-sessions.md) Decision 4; approved by: maintainer (@devgyurak), 2026-12-28 (approval of ADR-0026 in the session that wrote PR #171); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0026, 2026-12-28, required changes applied)
- Amended: 2026-12-28 (#159, PR #171) - Decision 8 (a session that synchronous code loads or deletes is refused, not only warned about); decided by [ADR-0026](0026-authentication-and-sessions.md) Decision 4; approved by: maintainer (@devgyurak), 2026-12-29 (confirmed in the session that wrote PR #171); architect verdict: APPROVE WITH CHANGES (2026-12-28, required changes applied)

## Context
Issue #158. Django's `TestCase` runs each test in a transaction of Django's connection. Asyncopation has connections of its own, so it neither sees nor
rolls back what happens there, and `docs/guide/testing.md` recommends `TransactionTestCase`, which empties the tables after each test.

An `async_atomic` around the test does not replace it:

- A block belongs to the task that opened it (ADR-0001 C2, ADR-0011 D4). Setup and test run in different tasks under `IsolatedAsyncioTestCase` and
  pytest-asyncio 1.5; only anyio 4.16 has one task for both. When the setup task ends, its block is rolled back while the test still runs, and the
  next block of the test then commits.
- A child task cannot use the block, so `gather()`, which works in production, raises `ConcurrentQueryError`. So does a request through a synchronous
  middleware. A request through asgiref's `ApplicationCommunicator` starts with an empty Context: it borrows another connection without an error, and commits.
- `durable=True` raises and `on_commit()` hooks never run, because every block of the code under test is a nested one.

Django gives each async test an event loop and a thread of its own (`SimpleTestCase._setup_and_call` with `async_to_sync`), and a pool belongs to one loop
(ADR-0004). A class that is both a Django `TestCase` and an `IsolatedAsyncioTestCase` runs `asyncSetUp()` and the test on two different loops.

Every query reaches the database in one way: `ensure_driver(alias)` gives the driver of `(alias, loop)` from the registry, and `driver.connection()` lends a
connection. The registry is no contextvar, so all tasks of the loop meet there, whatever their Context.

**Measured** with a prototype of Option C on PostgreSQL 17 and MariaDB 11.8 (2026-12-27); each line held on both:

| | |
|---|---|
| rows of a setup task, `gather()` of ten writes, a task with an empty Context | all in the one transaction |
| `async_atomic(durable=True)` with a nested block and an `on_commit()` hook | works, the hook runs when the outermost block ends |
| a unique key violated outside a block | raises, and the test goes on |
| `aiterator()` with an `UPDATE` in its body | works |
| a wrong foreign key, in a block and outside | raises where production does: on PostgreSQL at the end of the block, on MariaDB at the statement |
| a cancelled statement | the connection is lost, and the transaction with it |
| `CREATE TABLE` | on MariaDB it commits the transaction; the savepoint set at the start is then unknown, so it is noticed |
| enter, one write, one read, roll back, on a pool that is open | 1 to 2 ms |

## Options
### Option A - an `async_atomic` that can change its owner
The helper opens a block and hands it to the task of the test.
- \+ Little new code.
- \- The owner rule, which protects production, gets an exception in `connection` and `transaction`.
- \- `gather()`, `durable=True`, `on_commit()` and `ApplicationCommunicator` stay as above.

### Option B - Django's connection shares our session
Factories and `setUpTestData()` would work.
- \+ What users of Django expect.
- \- Only possible on PostgreSQL (two psycopg connections around one `PGconn`): two locks that do not know each other, clashing names of prepared
  statements, and synchronous I/O in the event loop. We found no way with mysqlclient and asyncmy; python-oracledb's Thin mode cannot adopt a session.
- \- It needs Django's connection machinery in `src/`, which non-negotiable 1 forbids.

### Option C - a driver for the time of the test
The helper puts a driver in front of the real one. It holds one connection with an open transaction and lends it to one borrower at a time; the borrower's
BEGIN, COMMIT and ROLLBACK become savepoints.
- \+ The layers above do not change: owner rule, nesting, hooks and counting are the ones of production.
- \+ Independent of tasks and Contexts, so it works with every test runner.
- \- Queries that run at the same time in production run one after the other.
- \- A new implementation of the driver contract to maintain, in `asyncopation.testing` only.

### Option D - commit, and empty only the tables a test wrote to
Our observers know the statements, so a helper could delete from those tables afterwards.
- \+ Real sessions, commits, deadlocks and parallel queries.
- \- Rows of migrations and of the whole run are lost with them; triggers, cascades and raw SQL write to tables we do not see; the order of foreign keys; slower than a rollback.

## Decision
Option C.

1. **Public API**, in `asyncopation.testing`:
   - `rolled_back(*aliases)`: an async context manager (default: `"default"`). It may be entered and left in different tasks of one loop, so a pytest fixture is
     `async with rolled_back(): yield`. We ship no pytest plugin: it would load in every project and depend on how pytest-asyncio and anyio run fixtures. The guide has the fixture for both.
     It takes pytest-django's `db`, without which no test database is created, and runs after `configure()`.
   - `RollbackTestCase`: a `django.test.TestCase`, for Django's runner and pytest-django. Not a `SimpleTestCase`: pytest-django creates no test database for one, so the tests would run
     on the real one, and both runners would put it behind the `TransactionTestCase`s, which empty the tables. `asyncSetUp()`, the async test and `asyncTearDown()` run in one coroutine,
     inside `rolled_back()` for the aliases in `databases` (default `{"default"}`). `asyncTearDown()` runs when `asyncSetUp()` succeeded, also after a failed test. Tasks that the test left
     running, and those that they start while they end, are then cancelled and awaited, the transaction is rolled back, and the pools are closed. A statement that one of them is in may end first,
     with what is added to it, such as the undo of a failed one (each time for up to `rollback_timeout`, or 5 s without one): cancelling it would lose the transaction, and fail a test that
     passed, or not, depending on the moment. From the end of the test on a cancel, also one that a `TaskGroup` sends, is raised after the call that it meets. A task that does not end within 5 s of its
     cancel fails the test, by name, which is also logged: `asyncio.run()` waits for such a task without a limit, as in any async test, so the runner may never print it. After that
     a query in the event loop of the test raises, so nothing that comes still later, such as an async generator that is finished when the loop is closed, can commit. Where the runner has the test run in its own
     event loop, which goes on, this holds for what the test left behind (a callback of a future that is done later), and not for the rest. It is known by its Context, so what an application leaves behind that `ApplicationCommunicator` runs, in an empty one, is not
     noticed there. Tasks that others of that loop start meanwhile are left alone. An error that a task raises while it is ended is logged, as `asyncio.run()` does it, and does not fail the test. When the task was in a statement that then fails, it gets the cancellation in the place of that error, so that error is not logged.
     Tasks that the driver or its pool started are not among those: who waits for them ends them. The loop is the test's own, unless the runner was itself called with `sync_to_async()`: asgiref then uses the loop of the caller, whose task waits in it. A second task when the test begins therefore means a shared loop, and there only the tasks that began in the test are ended. A cancel of the test itself, such as Ctrl-C, is raised after these steps, so no task and no pool is left behind.
     A query in a synchronous hook (`setUp()`, `tearDown()`, `setUpTestData()`, by way of `async_to_sync()`) raises: there is no transaction then, and it would commit. So does one of a task that such a hook left on the loop of the runner. `setup()` works there, since a fixture may open the pools.
     When several of these steps fail, the first error counts, usually the one of the test, and the others are its notes. A skip is no error: what fails after it is reported, and a skip in `asyncTearDown()` does not hide a failed test. In a class with `unittest.expectedFailure` only the test method may fail: the error of another step is reported as one of a cleanup. An `xfail` mark of pytest accepts it, as it
     accepts the errors of `tearDown()` in every `unittest` class. `rollback_timeout` of the class is the `timeout` of `rolled_back()`.
     It overrides `__call__()`, `debug()`, `setUpClass()` and the two helpers named below only. `setUpClass()` calls `asyncopation.configure()` when `DATABASES` has changed since the last call, and once more with the `override_settings()` of the class; when that is refused, because a pool is open, `tearDownClass()` ends the transactions of Django, which the runner would leave open. From there to the end
     of the class Decision 8 holds for Django's connection, so a factory in `setUp()`, `setUpTestData()` or `fixtures` raises instead of writing rows that the test does not see. A
     synchronous test method raises `TypeError`. `assertNumQueries()` and `captureOnCommitCallbacks()` raise and name `assert_num_queries()` and Decision 3.
   - **What it does not cover raises, instead of committing.** While it is open, a query of Asyncopation on a configured alias that was not named raises `RuntimeError`, and so does one on
     a named alias from another event loop (`asyncio.run()` in a thread), also when that loop had a pool open before. `setup()` may open the pool of an alias that was not named, as the lifespan of
     an application does; the queries on it raise. An alias with `TEST["MIRROR"]` is a session of its own and
     does not see the rows of the other.
   - Nested use for one alias raises `RuntimeError`. With several aliases, all are entered or none.
   - **Entering** raises `RuntimeError` when a statement or a block of any alias is under way in any event loop, and is not rolled back: it has its connection, so it would commit in the test. The connection is borrowed and its transaction open before
     the driver is exchanged; between the last check and the exchange there is no `await`. Because another thread does not wait for that, it is checked once more after the exchange, and a statement that such a thread starts then raises: of two that meet, at least one does. The same holds for two event loops that enter for one alias. A query on another alias whose pool was still opening then raises as well.
   - **Leaving** first refuses new borrowers. A statement under way gets `timeout` seconds, then its task is cancelled, and gets 30 s to end: nothing else is sent on its
     connection before (a second call beside a cancelled one crashed python-oracledb 26.2). After the cancel its task gets no further statement through. A connection that is not free even then is closed (`discard()`, ADR-0003) before the pool gets it back: the pool would send a `ROLLBACK` of its own beside the statement, and lend the connection to the next test. The server rolls back when it notices, so the next test may have to wait for a lock until then. Undoing the savepoint of the start has 30 s too. What takes longer, or fails, is told as a loss. The `ROLLBACK` after it has nothing
     left to undo, so when only that one fails the test has lost nothing: the connection goes back, and the pool drops it when it is broken. Then the transaction is rolled back, the connection returned and the
     real driver put back, also when leaving is cancelled. If a task still held the connection or waited for it, leaving raises and names the task. What was in flight in the test, such as a stream that was not
     read to its end, no longer counts: it cannot reach the connection, and neither `close()` nor the next test waits for it. A block that was left open is over too: a query or a block in it, and of a task that began in it, raises
     `ConcurrentQueryError`, since it would commit, also when a Context write-back dropped the block. ADR-0001 Decision 3 has a limit for every block, and it holds here too: a task created after a write-back that dropped the block, and before the next query or block of the task that owns the block (or before `rolled_back()` is left in the same Context), is not recognised. What it sends after the test commits; during the test it is in the transaction of the test, like any other task. When a generator that nobody finished holds the block, or a task that is gone, the next test may open blocks in the same task. A task that such a generator starts after its test is not recognised either. A pool that `rolled_back()` opened itself
     is closed, and so is one of a `setup()` that failed meanwhile and could not close it; one that was open stays open. A task that queries only after that uses the pool, and commits.
2. **A borrower waits for the connection**, in the order of asking. `gather()` therefore works, one query after the other. When the connection has not changed hands for 5 seconds
   (`rolled_back(timeout=...)`, `None` for no limit), a waiter raises a `RuntimeError` that names the task that holds it: usually somebody waits, inside a block, for a task that needs the
   connection too. It is no `DatabaseError`, so that a retry loop does not swallow it. The limit does not count from the start of the wait, or a long queue would fail. A task that holds the
   connection outside a block may borrow it again: an interceptor that runs a query of its own does (ADR-0005 Decision 4). A borrower that is cancelled while it waits loses nothing.
   Code that needs two real sessions (row locks between requests) stays with `TransactionTestCase`.
3. **The outermost block of the code under test is a savepoint, and behaves as in production:** `durable=True` is accepted, `on_commit()` hooks run when it ends, a failed block is undone.
   This is a deliberate difference from Django's `TestCase`, where hooks do not run without `captureOnCommitCallbacks()`: we have no such helper, and need none.
4. **Constraints are checked where production checks them.** On PostgreSQL and Oracle the driver sends `SET CONSTRAINTS ALL IMMEDIATE` at the start and before a block ends, and `DEFERRED` when one begins.
   A failure at the end of a block undoes the block and raises, as a failed COMMIT does. After a block was undone, `IMMEDIATE` is sent again: PostgreSQL restores it with the savepoint, for
   Oracle we do not rely on it.
   Two differences from production, both on PostgreSQL. Constraints that are deferrable but initially immediate are deferred inside a block (on Oracle too), so their error comes at its end and
   not at the statement. And a block that swallowed a database error without a nested block raises at its end, where production's COMMIT silently becomes a ROLLBACK and the hooks run.
5. **A statement that fails outside a block** must not spoil the test. On PostgreSQL each such statement has a savepoint of its own, and on Oracle each `execute_many()`, whose earlier rows
   would otherwise stay. Everything else undoes only the statement.
6. **Streams are read in full when they open**, inside a block too. Outside one the connection is then free, so the body of `aiterator()` can run queries. An error in a later row is raised at
   the start. `Capabilities` say `server_side_cursors=False` and `rollback_discards_open_streams=False`: with the latter true, leaving a block with an open stream on MySQL or MariaDB would
   close the connection of the test.
7. **Losing the transaction is an error, never silent.** It is lost when a statement is cancelled, when the connection is lost, or when the server does not know a savepoint of this driver. The
   last means that something has committed (DDL or `TRUNCATE` on MySQL, MariaDB and Oracle, also when it failed; a `COMMIT` in raw SQL on every database) or that InnoDB has rolled everything
   back (a deadlock, or a lock timeout with `innodb_rollback_on_timeout`). A deadlock on PostgreSQL or Oracle does not lose it.
   From then on every query, savepoint and end of a block raises a `RuntimeError` that says so and has the first error as its cause; `is_disconnect()` is true for it, so an open block counts
   as broken and no hook runs. On MySQL and MariaDB the driver asks after each failed statement whether its savepoint is still there, because the session goes on in a new transaction.
   Otherwise the savepoint set at the start tells it at the end. Returning a lost connection never replaces the error of the borrower.
   Leaving `rolled_back()` raises too, names the tasks that still used the connection, and says when rows may have stayed in the database. When the test itself failed, its error wins and gets a note about the loss.
   The savepoints are called `asyncopation_t<n>`, with one counter per connection. On MySQL and MariaDB there is one more, `asyncopation_t`, which is always the newest: after a failed statement
   it is released and set again, and an unknown one means that the transaction has ended. They cannot meet those of `async_atomic` (`s_x<n>`), whose numbers start again in each outermost block.
8. **Django's own connection** is another session. While `rolled_back()` is open the check of ADR-0016 treats the alias as if a block were open: a write raises `TransactionEscapeError`, a read warns
   (*amended 2026-12-28 (#159, PR #171): a session of `asyncopation.sessions.db` that synchronous code loads or deletes raises too, ADR-0026 Decision 4*), and
   `allow_django_connection()` lifts it. The condition is kept per alias for the whole process, not in the Context and not per loop: Django's connection is used in threads, and a fixture and
   its test do not share a Context. An alias whose loop was closed does not count. The messages name `rolled_back()` as well as the blocks. Otherwise a factory would leave rows behind that the test does not see. Test data is made with `aobjects`, `asave()` and `abulk_create()` in `asyncSetUp()` or a fixture, or committed once for the run.
   There is no `setUpTestData()`: each test has its own loop, and so its own connection.
9. **Observers see what production shows** (ADR-0005): the events come from above the driver, so `assert_num_queries()` counts the same. The savepoints of this driver are not reported.
10. **`close()` during the test** (a lifespan shutdown) waits and refuses new queries as in production, but keeps the connection, the transaction and the registry entry: what production has
    committed before a shutdown is still there after it. A later query, or a second `setup()`, goes on in the same transaction. Otherwise it would open a new pool and commit.

## Consequences
- No task, Context or owner rule changes outside tests. `connection` gets a way to put a driver in front of an entry, open or not; `close()` keeps such an entry; opening an alias in a
  second loop and the check of ADR-0016 ask whether it is rolled back.
- Tests do not show races between the queries of a `gather()`, nor deadlocks and isolation between sessions.
- Factories built on Django's ORM (factory_boy) do not work inside it. This is the most likely complaint; the guide says it first. Database sessions and `alogin()` raise until #159.
  *Amended 2026-12-28 (#159, PR #171): sessions of `asyncopation.sessions.db` are rolled back too, those of requests with `asyncopation.testing.AsyncClient`,
  the client of `RollbackTestCase` ([ADR-0026](0026-authentication-and-sessions.md)). `alogin()` still raises.*
  *Amended 2026-12-28 (#159, PR #173): `asyncopation.auth.alogin()`, and `alogin()` and `aforce_login()` of that client, are rolled back too. Django's `alogin()` raises.*
- On PostgreSQL `NOW()` and `CURRENT_TIMESTAMP` in raw SQL stand still; Django's `Now()` does not, it is `STATEMENT_TIMESTAMP()`. Numbers of sequences are not given back. Both are so in
  Django's `TestCase`.
- Each test with a loop of its own opens its own pool. The 1 to 2 ms above are without that. With it, a `RollbackTestCase` test that writes and reads one row took 14 ms on PostgreSQL and 6 ms on
  MariaDB, and the same test in a `TransactionTestCase` 35 and 28 ms, with the 11 small tables of the harness site (2026-12-27, a laptop, 30 tests each).
- A cancelled statement outside a block costs production nothing and ends the test here. Code with `asyncio.timeout()` around a query, or a `TaskGroup` that fails, needs
  `TransactionTestCase` when the cancel meets a statement.
- Django's session and ours can wait for each other without end, which our limit does not see: a unique value that a synchronous fixture wrote in the transaction of `db`, or a write under
  `allow_django_connection()` to a row of the test.
- `NOTIFY` is never delivered, and `SET TRANSACTION` in a block fails, since the transaction is already under way.
- More round trips per query outside a block on PostgreSQL (a savepoint and its release), which only tests pay.

## Validation
- Each row of the table above, and Decisions 2 to 10, as integration tests on PostgreSQL, MySQL, MariaDB and Oracle; the lines on Oracle are assumptions until then.
- The existing transaction tests that need only one session run a second time inside `rolled_back()`, with the same expectations.
- `RollbackTestCase` under Django's test runner and under pytest-django, and the fixture under pytest-asyncio and anyio, each in a process of its own: nothing is left in the database afterwards.
- One request each through `AsyncClient`, a synchronous middleware and `ApplicationCommunicator`, inside the transaction of the test.
- Unit tests with `RecordingDriver` for the order of the savepoints and for each way to lose the transaction.
- No silent commit, each checked from a second session: a query after `close()`, a second `setup()`, an alias that was not named, `asyncio.run()` in a thread, a task that outlives the test,
  entering while a block is open, a factory in `setUp()` and in `setUpTestData()`.
- A session of pytest-django with nothing but `RollbackTestCase`s uses the test database; Django's runner with `--parallel` and spawn runs them.
- Cancelled while waiting, during a statement, at the start and at the end of a block, and while leaving: the next test gets a working connection, and nothing waits longer than its limit.
- A deadlock with a second session on each database; DDL that fails; a raw `COMMIT`; an interceptor with its own query; a stream left early inside a block; on Oracle, a wrong foreign key
  outside a block after a block was undone.
- The time of a `RollbackTestCase` test with its pool, beside `TransactionTestCase`.
- `make guard`: no new exception in A101/A102, and the import contracts unchanged.
