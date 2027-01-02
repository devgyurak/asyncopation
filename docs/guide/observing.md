# Observing queries

## Observers

`asyncopation.observe(fn)` calls a synchronous function for every query the block runs:

```python
import asyncopation

slow = []


def record_slow(event):
    if event.name == "query_finished" and event.total_time > 0.1:
        slow.append((event.sql, event.total_time, event.error))


with asyncopation.observe(record_slow):
    books = await Book.aobjects.filter(published=True).alist()
```

The block covers the current task and the tasks it starts, such as the children of `gather`; a task that outlives the
block stops reporting. For the whole process use `asyncopation.connection.add_observer(fn)` and
`remove_observer(fn)`.

Each statement, stream, and BEGIN / COMMIT / ROLLBACK gives two events: `query_started` right before the driver call,
and `query_finished` when it returned, failed or was cancelled (a stream: when it closed).

| Field | |
|---|---|
| `name` | `query_started` or `query_finished` |
| `alias` | the database |
| `kind` | `query`, or `transaction` for transaction control |
| `sql`, `many` | the statement with its placeholders; `many` for an `execute_many` |
| `params` | only with `observe(fn, params=True)`, or for all observers while `settings.DEBUG` is true |
| `rowcount`, `error` | the result; an `execute_many` reports the sum |
| `queue_time`, `query_time`, `total_time` | seconds: waiting for a connection, the query, both |

- **An observer must not block**: it runs on the event loop for every query. To write to a file or the network, register an
  `asyncopation.connection.QueueObserver(maxsize=1000)`, created inside the running loop, and read it in a task of
  its own with `await queue.get()` or `async for`. When it is full, new events are dropped and counted in `dropped`.
- An `Exception` an observer raises is logged and never fails the query. A `BaseException` (a cancellation,
  `KeyboardInterrupt`, `pytest.fail`) propagates once the other observers got the event.
- Statements a driver sends for itself are not reported (on MySQL and MariaDB the `DO 0` status refresh, the
  `SET autocommit` switch, and the parts of one `execute_many`).

[ADR-0005](../adr/0005-instrumentation-hooks.md) has the reasons.

## Interceptors

`asyncopation.intercept(fn)` wraps every statement of the block in an async function shaped like Django's
`execute_wrapper`. Call `execute` to go on, or return a result without calling it to replace the query:

```python
import asyncopation
from asyncopation.testing import ExecResult


async def no_writes(execute, sql, params, many, context):
    if context["method"] == "fetch_all" or sql.lstrip().upper().startswith("SELECT"):
        return await execute(sql, params, many, context)
    return ExecResult(rowcount=0)  # pretend every write touched nothing


with asyncopation.intercept(no_writes):
    books = await Book.aobjects.filter(published=True).alist()
```

`context` is `{"alias", "method", "pinned"}`. A replaced query returns a list of rows for `fetch_all`, and an `ExecResult`
for `execute` and `execute_many`. A [`raw()`](reading.md#raw-sql-raw) query runs as `execute`; to replace one, set the `rows` and `columns` of the result. For the whole process use `asyncopation.connection.add_interceptor(fn)` and
`remove_interceptor(fn)`.

- Streams and transaction control are not intercepted. Observers still see a replaced query, with the original
  SQL.
- The connection is taken before the interceptor runs, so one that awaits holds it.
- An interceptor's own error goes to the caller. Inside a transaction it does not break the transaction, unless the
  driver call itself failed.
- An interceptor that runs a query is called for that one too: guard against recursion. Outside a transaction it
  takes a second connection while it holds the first.

## Pool numbers

`asyncopation.connection.pool_stats(alias="default")` tells how busy a pool is at this moment. It is not a coroutine: it reads
counters, opens nothing and sends nothing to the database.

**The numbers are those of one process and one event loop**, not of your whole deployment: every worker process has a pool of its
own. Add up the numbers of all workers where you collect them.

| Field | |
|---|---|
| `in_use` | connections that are lent, or are being opened, checked or replaced |
| `idle` | open connections that nobody has |
| `waiting` | tasks that asked for a connection and do not have it yet |

With your [own lifespan handler](setup.md#configure), a task can write them to a log or to your metrics:

```python
import asyncio
import logging
from contextlib import asynccontextmanager

import asyncopation
from asyncopation.connection import pool_stats

logger = logging.getLogger("myproject.pool")


async def log_pool(every=10):
    while True:
        stats = pool_stats()
        logger.info("in_use=%s idle=%s waiting=%s", stats.in_use, stats.idle, stats.waiting)
        await asyncio.sleep(every)


@asynccontextmanager
async def lifespan(app):
    await asyncopation.setup()
    task = asyncio.create_task(log_pool())
    try:
        yield
    finally:
        task.cancel()
        await asyncopation.close()
```

`waiting` that stays above 0 while `in_use` is at `max_size` means that queries wait for a connection: see how to
[choose `max_size`](setup.md#connection-pools). A short `waiting` is normal, for example while the pool opens a connection.

- All three are 0 while the pool is not open, and once `close()` closes it.
- Call it in the event loop that runs the queries. Another event loop has a pool and numbers of its own, or zeros without one, and a thread
  without an event loop gets a `RuntimeError`. If your metrics library collects in a thread of its own, let a task like the one above store the numbers for it.
- With `CONN_HEALTH_CHECKS` on PostgreSQL, a task is not in `waiting` while its connection is checked, nor in the pause before the next
  try when checks fail. So after a failover the pool can look idle for some seconds while queries wait.
- A connection that the server closed stays in `idle` until a query is about to get it. On MySQL, MariaDB and Oracle so does one that was idle for longer than `max_idle`.
- An alias that is not in `DATABASES`, or whose database Asyncopation cannot use, raises `ImproperlyConfigured`.
- Inside [`rolled_back()`](testing.md) you see the real pool: the test holds one connection, and a task of the test that waits for its turn on
  that connection does not count in `waiting`.
- Read the fields by name. Later versions may add more.
