# Testing

## Tests that roll back

Asyncopation has its own connections, so Django's `TestCase` does not work with it: rows that a test creates on Django's connection are
not committed, and Asyncopation does not see them; rows that Asyncopation writes are committed and stay. Use `RollbackTestCase`:

```python
from asyncopation.testing import RollbackTestCase


class RenameTests(RollbackTestCase):
    async def asyncSetUp(self):
        self.book = await Book.aobjects.acreate(title="old")

    async def test_the_new_title_is_saved(self):
        await rename(self.book.pk, "new")
        self.assertEqual((await Book.aobjects.aget()).title, "new")
```

`asyncSetUp()`, the test and `asyncTearDown()` run in one transaction, which is rolled back at the end. It works with Django's test runner, also
with `--parallel`, and with pytest-django.

> [!IMPORTANT]
> **Create the test data with Asyncopation, in `asyncSetUp()`.** Django's connection is another session, so a factory built on Django's ORM (factory_boy),
> `setUpTestData()`, `fixtures` and `Book.objects.create()` raise `TransactionEscapeError`: the test would not see their rows. Tests that need them
> stay with [`TransactionTestCase`](#with-transactiontestcase). A query of Asyncopation in `setUp()` or `tearDown()`, through `async_to_sync()`,
> raises `RuntimeError`: the transaction is only open from `asyncSetUp()` to `asyncTearDown()`.

The code under test behaves as in production: `async_atomic(durable=True)` works, `on_commit()` hooks run when the outermost block ends (without
`captureOnCommitCallbacks()`), and a request through `AsyncClient` sees the rows of the test. For [sessions](sessions.md#in-tests) use `self.async_client` or
`asyncopation.testing.AsyncClient`. A few things differ:

- **All tasks share one connection.** The queries of a `gather()` run one after the other, so a test shows no race or deadlock between two connections. A task
  that waits inside a block for another task that needs the connection gets a `RuntimeError` after 5 seconds (`rollback_timeout` of the class, or `rolled_back(timeout=...)`).
- **A cancelled statement ends the test** with an error, because its connection is lost. This concerns `asyncio.timeout()` around a query, for example.
- **What commits by itself ends it too:** `CREATE TABLE`, `TRUNCATE` and the like on MySQL, MariaDB and Oracle, and a `COMMIT` in raw SQL.
  If rows may have stayed in the database, the error says so.
- **A stream is read in full when it opens.**
- **Background tasks end with the test.** `RollbackTestCase` cancels those that are still running. With `rolled_back()`, a task that still runs a query when
  the test ends is an error: await or cancel it in the test.
- Every test method is `async`. Put synchronous code in a `TestCase` of Django.
- A test uses the databases in `databases`, by default only `"default"`. A query on another one raises.

[ADR-0025](../adr/0025-test-rollback.md) has the details.

### With pytest fixtures

`rolled_back()` does the same as a context manager. It may be entered and left in different tasks, so a fixture can hold it:

```python
# conftest.py
import asyncopation
import pytest
import pytest_asyncio
from asyncopation.testing import rolled_back


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup):  # after pytest-django has created the test databases
    asyncopation.configure()


@pytest_asyncio.fixture
async def rollback(db):
    async with rolled_back():
        yield


@pytest_asyncio.fixture
async def book(rollback):
    return await Book.aobjects.acreate(title="old")
```

With anyio, use `@pytest.fixture` instead of `@pytest_asyncio.fixture`, mark the tests with `@pytest.mark.anyio`, and select asyncio, the only backend that
Asyncopation runs on:

```python
@pytest.fixture
def anyio_backend():
    return "asyncio"
```

With more than one database, name them twice: `rolled_back("default", "reports")` in the fixture, and `@pytest.mark.django_db(databases=["default", "reports"])` on
the tests. The `db` fixture alone creates the test database of `default` only, and the others would be your real ones.

## Test databases

- **The test runner renames the database** after `AppConfig.ready()` has read `DATABASES`. `RollbackTestCase` takes care of it. Elsewhere call
  `asyncopation.configure()` once the test databases exist, for example in a session fixture as above. Until then opening
  a driver fails with `ImproperlyConfigured` instead of connecting to your real database.
- **A pool belongs to the event loop that opened it.** When each test has a loop of its own, close the pools at the end of the
  test with `await asyncopation.close()`; the next query opens them again. `RollbackTestCase` does this too.

### With `TransactionTestCase`

For tests with factories on Django's ORM, or with two real sessions (row locks, deadlocks). Django empties the tables after each test, which is slower.

```python
import contextlib

import asyncopation
from django.test import TransactionTestCase


@contextlib.asynccontextmanager
async def pools():
    await asyncopation.setup()
    try:
        yield
    finally:
        await asyncopation.close()  # each async test has an event loop of its own


class RenameTests(TransactionTestCase):
    def setUp(self):  # there is no setUpTestData() here
        asyncopation.configure()  # the test database has its name now
        self.book = Book.objects.create(title="old")

    async def test_the_new_title_is_saved(self):
        async with pools():
            await rename(self.book.pk, "new")
            self.assertEqual((await Book.aobjects.aget()).title, "new")
```

With pytest-django, the same is a fixture:

```python
# conftest.py
import asyncopation
import pytest_asyncio


@pytest_asyncio.fixture
async def pools(transactional_db):  # the tables are emptied after the test
    await asyncopation.setup()
    yield
    await asyncopation.close()
```

## Counting queries

`asyncopation.testing.capture_queries()` and `assert_num_queries(n)` are the async counterparts of
Django's `CaptureQueriesContext` and `assertNumQueries`, built on the observers. Both work with
`with` and with `async with`. They count what Django 6.1 counts: every statement and stream, every
SAVEPOINT / RELEASE SAVEPOINT / ROLLBACK TO SAVEPOINT and every BEGIN / COMMIT / ROLLBACK,
including a failed query and one an interceptor answered. `assert_num_queries` raises
`AssertionError` with the text Django's `assertNumQueries` raises (`"2 != 1 : 2 queries executed,
1 expected\nCaptured queries were:\n1. ..."`) unless the block raised, in which case its own
exception propagates. In a coroutine that shares its context with others (an async signal receiver), a task
started right after one of them wrote its context back is counted only once the block's own coroutine has
run a query.

```python
from asyncopation.testing import assert_num_queries, capture_queries


async def test_book_list_runs_one_query():
    async with assert_num_queries(1):
        books = await Book.aobjects.filter(published=True).alist()

    with capture_queries(params=True) as captured:  # using="default"
        await Book.aobjects.aget(pk=books[0].pk)
    assert len(captured) == 1
    assert captured[0].params is not None
```

Each entry is a frozen `CapturedQuery` (`sql`, `params`, `many`, `rowcount`, `error`, `time`).
Differences from Django:

- The scope is the task tree of the block, not a connection: queries of `gather` children are
  captured, and a capture inside a child sees only that child. In a context that coroutines share
  (the async receivers of one signal) a capture also sees the queries of the others.
- Only queries asyncopation runs are captured. The sync ORM and Django core async (`aget()` on a
  plain QuerySet runs the sync ORM in a thread) are not.
- `sql` is the statement with its placeholders, and transaction control has a descriptive text
  (`SAVEPOINT s1`). Compare counts, not SQL text, with Django.
- `params` is `None` unless you pass `params=True` (or `settings.DEBUG` is true).
- A statement (or stream / savepoint call) `async_atomic` refuses because the transaction needs
  a rollback (for example, the `TransactionManagementError` after an error in a nested block
  without a savepoint) is not counted: it is refused before it runs. Django logs such a
  statement, so `assertNumQueries` counts it.
- When a statement, stream or savepoint call inside `async_atomic` loses the connection or is
  cancelled while it runs, the transaction is broken and the server rolls it back by itself: no
  COMMIT, ROLLBACK or savepoint call follows or is counted, and a later call in the block is refused
  and not counted. When the outermost COMMIT or ROLLBACK is the first call to find the connection
  lost, that call is counted once (it failed). Django counts the ROLLBACK it still tries after a
  lost connection, or the COMMIT and then the ROLLBACK when the block exits without an exception and
  is not marked for rollback (and, on MySQL / MariaDB, the later calls in the block and the setup
  statement of the reconnection it makes as the block exits). For a block that ran one query before
  the connection was lost: 4 queries in Django on PostgreSQL (5 on MySQL / MariaDB) and 3 here when
  a statement or stream finds the loss, 5 (6) and 3 when the block caught its error, 5 (7) and 4
  when a nested block's RELEASE SAVEPOINT finds it, 4 (5) and 3 when the COMMIT does, 3 (4) and 3
  when the ROLLBACK does.
- On MySQL / MariaDB a ROLLBACK that ends the transaction by closing the connection (a stream was
  still open, see [MySQL / MariaDB](mysql.md)) is still counted once, like Django's.
- Inside Django's `TestCase`, the sync `atomic()` is a savepoint of the test's transaction, while
  `async_atomic` runs its own transaction on its own connection, outside the test's transaction: a
  block that rolls back counts 4 queries in Django (SAVEPOINT, the query, ROLLBACK TO SAVEPOINT,
  RELEASE SAVEPOINT) and 3 here (BEGIN, the query, ROLLBACK). A block that commits counts the same.
- The capture is frozen when the block exits, also when it raised. A stream still open at exit
  counts once, with `time` and `rowcount` left `None`.
- A capture is single use (entering it again raises `RuntimeError`). An alias missing from
  `DATABASES` raises `ConnectionDoesNotExist`. `using` is keyword-only in `assert_num_queries`,
  and the callable form `assertNumQueries(n, func)` is not provided.

## Testing upper layers without a database

`asyncopation.testing.RecordingDriver` implements the `AsyncDriver` protocol in memory: queue the
results a test needs, run the code under test, then inspect the statement log. `Capabilities` and
`ExecResult` are re-exported from `asyncopation.testing`. `Capabilities.rollback_discards_open_streams`
(default `False`) tells the pinned executor that the driver's `rollback()` ends a transaction with
streams still open without reading them.

```python
import asyncio

from asyncopation.testing import ExecResult, RecordingDriver


async def main() -> None:
    driver = RecordingDriver()
    await driver.open()
    driver.queue([(1, "a"), (2, "b")], ExecResult(rowcount=1))  # FIFO, one per statement
    async with driver.connection() as conn:
        rows = await conn.fetch_all("SELECT id, name FROM t WHERE id > %s", [0])
        await conn.execute("DELETE FROM t WHERE id = %s", [1])
    assert rows == [(1, "a"), (2, "b")]
    assert [s.kind for s in driver.statements] == ["fetch_all", "execute"]
    await driver.close()


asyncio.run(main())
```

The answer of a `raw()` query needs the names of its columns: `ExecResult(rowcount=1, rows=[(1, "a")], columns=("id", "name"))`.
