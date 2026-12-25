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
