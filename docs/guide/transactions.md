# Concurrency and transactions

Outside a transaction every statement borrows its own pooled connection, so statements run under
`asyncio.gather` execute in parallel. `async_atomic` is the async `transaction.atomic`
([ADR-0011](../adr/0011-async-atomic.md)): nested blocks use savepoints, `savepoint=False` and
`durable=True` behave as in Django, and an exception rolls the block back.

```python
from asyncopation import async_atomic, on_commit


async def transfer(request):
    async with async_atomic():  # BEGIN ... COMMIT, one pinned connection
        ...  # aq() / aobjects reads see the block's own writes
        async with async_atomic():  # SAVEPOINT ... RELEASE SAVEPOINT
            ...
        await on_commit(notify)  # sync or async callable; must be awaited


@async_atomic  # or @async_atomic(using="other", durable=True)
async def create_order(payload): ...
```

A block groups the reads of `aq()` / `aobjects`, the writes (`asave(obj)`, `acreate()`, `aupdate()`, ...), the
deletes and the commit hooks. Each database has its own, independent block. `@async_atomic` decorates
coroutine functions only (`TypeError` otherwise), and each call is a block of its own.

## Django's own methods are not part of the block

`obj.asave()`, `obj.adelete()` and the `a*` methods of `objects` and of related managers (`book.tags.aadd()`, `aset()`,
`aremove()`, `aclear()`) are Django's (the first two not on an [`AsyncModel`](writing.md#asyncmodel-djangos-spelling)). They run in a thread on Django's own connection and commit on their own. A rollback
of the block would leave what they wrote, and they would wait for ever for a row the block has locked. So
inside an open block Asyncopation checks Django's connection to the same database
([ADR-0016](../adr/0016-django-connection-guard.md)):

| Inside the block | |
|---|---|
| `await asave(obj)`, `await Tag.aobjects.acreate(...)`, `await adelete(obj)` | part of the block |
| `await obj.asave()`, `await Tag.objects.acreate(...)`, `await obj.adelete()`, `await book.tags.aadd(tag)` | raises `TransactionEscapeError`, nothing is written |
| `Book.objects.select_for_update()` run by Django | raises `TransactionEscapeError` |
| `await Tag.objects.aget(...)`, `await request.auser()` | runs with a `TransactionEscapeWarning`: it does not see what the block wrote |

- **`sync_to_async` helpers, synchronous signal receivers and third-party code** are checked as well, in child tasks of the
  block too, and no longer once the block has ended.
- **Not checked**, so still able to leave the block silently: code that does not carry the context (`loop.run_in_executor()`, a
  `threading.Thread` you start), `cursor.callproc()` and the driver's own cursor, a connection Django opened before
  `asyncopation`'s app was ready, and another alias of the same database.
- **Some calls write only at times.** `request.auser()` renews a session after a change of `SECRET_KEY`, a read of the
  database cache deletes expired entries, `ContentType.objects.get_for_model()` inserts a missing row. Call them
  before the block, or allow them.
- **The transactions of Asyncopation's own methods count**: `adelete()`, `aget_or_create()` and `aupdate_or_create()` open one, so a
  synchronous receiver that writes makes them fail and roll back.
- **Many-to-many writes** have no replacement yet. Inside a block create and delete the rows of the `through` model:
  `await aq(Book.tags.through.objects).acreate(book=book, tag=tag)` and
  `await aq(Book.tags.through.objects.filter(book=book, tag=tag)).adelete()`. Unlike `aadd()` this sends no `m2m_changed`, and a
  pair that exists already raises `IntegrityError` (with the automatic `through` model).

### Leaving the block on purpose

What must stay when the block rolls back, such as an audit row, says so:

```python
from asyncopation import allow_django_connection, asave, async_atomic


async def pay(order):
    async with async_atomic():
        with allow_django_connection():
            await AuditEntry.objects.acreate(text="payment started")  # committed at once
        order.paid = True
        await asave(order)
```

It is a context manager, not a decorator. It covers the code in its `with` block, the tasks created there and the threads of
`sync_to_async` and `asyncio.to_thread`, until it ends. For a receiver you
cannot edit, wrap the call that sends the signal: `with allow_django_connection(): await adelete(obj)`. It
lifts the check and nothing else: the call still does not see the block's writes, and still waits for ever
when it touches a row the block has locked (MySQL and MariaDB give up after 50 seconds).

### Finding them before they run

A test that runs the code finds a write. To find the reads as well, turn the warning into an error in your tests; it is then
raised at the `await` that caused it, which the warning itself cannot point at:

```python
import warnings

import asyncopation

warnings.filterwarnings("error", category=asyncopation.TransactionEscapeWarning)
```

`asave(obj)` and `obj.asave()` are easy to mix up. In code you move to Asyncopation, search for them:

```bash
grep -rnE "\.a(save|delete|create[a-z_]*|update[a-z_]*|bulk_[a-z]+|get_or_create|add|set|remove|clear)\(" --include="*.py" .
```

A result is Asyncopation's when it is called on `aq(...)`, on `aobjects` or on the module (`asyncopation.asave(obj)`), or when it is
the `asave()` of a model decorated with `@asave_override`, or a method of an `AsyncModel`. Every other call on a model, manager or QuerySet is Django's.

## One task at a time

A block pins one connection to the task that opened it. `asyncopation.ConcurrentQueryError` is raised when

- another task uses it: a child of `gather` or a `TaskGroup`, or any task created inside the block;
- the same task uses it while a statement or stream is still in flight;
- it is used after the block ended.

Run concurrent work outside the transaction. The error is a `RuntimeError`, not a `DatabaseError`, so retry loops do not
swallow it.

## After the commit: `on_commit`

`await on_commit(fn, using=None, robust=False)` runs `fn` once the outermost block has committed, or now when there is no
block.

- **It must be awaited.** Without `await` nothing is registered; Python only warns that the coroutine was never
  awaited.
- Hooks run one at a time, in the order they were registered, after the connection went back to the pool. An
  awaitable result is awaited. Hooks of a savepoint that rolled back are dropped.
- A failing hook propagates out of the block, whose data is already committed, and the rest do not run. With `robust=True`
  its `Exception` is logged on `django.db.backends.base` and the next hook runs.
- A hook runs at most once: a cancellation after the COMMIT drops those that have not run yet.

## Errors and cancellation

- **A hidden failure raises.** Suppose an inner `async_atomic(savepoint=False)` fails and you catch its exception, or a
  statement is cancelled and you go on. The transaction is then marked for rollback, and queries raise
  `TransactionManagementError`, as in Django. When such a block ends without an exception it is rolled back and
  raises `TransactionManagementError`. **Django rolls back silently here.** (After a lost connection in a block that is not
  marked, Django's COMMIT fails instead and the block ends with its `OperationalError`.)
- **A cancellation** rolls the block back and returns or discards the connection. It is never swallowed.

## Async generators that hold a block

Close such a generator in the task that iterates it, and iterate it in one task:

```python
async with contextlib.aclosing(rows_in_a_transaction()) as rows:
    async for row in rows:
        ...
```

- **`break` does not close a generator.** One left suspended inside its block makes the enclosing block roll back and raise
  `RuntimeError`. One that the event loop finalizes in another task leaves its block without committing.
- **The generator's block is for its own body.** While it is suspended, in the body of the `async for` too, your queries, blocks
  and `on_commit` calls on that database raise `ConcurrentQueryError` (unlike sync Django). To use the
  database there, wrap the loop in an `async_atomic()` block of its own: the generator's block becomes a savepoint of it.
- **A step run by another task** (`create_task(anext(gen))`, a fixture torn down in another task) raises
  `ConcurrentQueryError`.
- **An `@asynccontextmanager`** may hold a block: the body of the `async with` can use it. Only the code after
  its `yield` must run in the task that entered it.
- **A shared instance** (a module-level `async_atomic()` that several requests use) cannot be left from another task, also not by
  closing that task's generator: that raises `RuntimeError`, and the connection comes back once the task that opened the
  block has ended.

## Coroutines that share a context

This concerns the async receivers of one signal (`Signal.asend`) and tasks you create with `context=`.

- Each keeps its own block. A second block on the same database in that context raises `ConcurrentQueryError`.
- Code that copies the context and writes it back - a nested signal, `sync_to_async`, Django's own `acreate()` or `aget()` -
  has two effects. A task created between such an await and the next query does not inherit the block. And a block
  that already ended can come back: the next query on that database then raises `ConcurrentQueryError`; it never
  runs outside a transaction.
- `aq(qs).adelete()` and `asave()` clean up after the signals they send. A `Signal.asend` you await, or Django's own, is not
  cleaned up. The ASGI handler awaits `request_started.asend` before the request, so a block one of its receivers left
  behind makes that request's queries raise until the request opens a block itself.

So avoid `async_atomic` in receivers of signals that Asyncopation does not send.
