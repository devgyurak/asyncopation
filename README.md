# Asyncopation

> **Status: pre-alpha.** The PostgreSQL lifecycle (`INSTALLED_APPS`, `setup()` / `close()`, `LifespanApp`, the driver registry) and `asyncopation.testing` are usable, and `aq(qs)` (`alist` / `aget` / `afirst` / `acount` / `aexists` / `async for`) and the manager-level `aobjects` (the same evaluators except `async for`, plus async manager methods) read data on PostgreSQL, including `aq()` of related managers (generic relations after `asyncopation.aprime_content_types()`), `asyncopation.observe()` reports every query to synchronous observers and `asyncopation.intercept()` wraps statements in an async chain; the rest of the query API is the design target, not yet implemented. See the [plan](docs/design/plan.md).

Truly asynchronous execution for the Django ORM. Django still builds the SQL; Asyncopation
executes it on native async drivers (psycopg3 for PostgreSQL, asyncmy for MySQL/MariaDB)
instead of hopping to a thread with `sync_to_async`.

| | |
|---|---|
| PyPI | `django-asyncopation` |
| import | `asyncopation` |
| Requires | Python 3.12+, Django 6.1, asgiref 3.13+, ASGI |
| Name | *syncopation* (an off-beat rhythm) + *async*; a nod to Django Reinhardt |

```python
books = await Book.aobjects.filter(published=True).alist()  # native async I/O
await books[0].afetch("author")  # loads authors for all peers in one query
```

Translations: [Korean](README-KO.md)

## Setup (PostgreSQL)

Add the app, so that `AppConfig.ready()` configures the async drivers from `DATABASES`, and wrap
the ASGI application so that the pools are opened at startup and closed at shutdown
(`LifespanApp` consumes the `lifespan` scope and does not pass it on; Django's ASGI handler cannot
handle it):

```python
# settings.py
INSTALLED_APPS = ["asyncopation", ...]

# asgi.py
from asyncopation.connection.asgi import LifespanApp
from django.core.asgi import get_asgi_application

application = LifespanApp(get_asgi_application())
```

Scripts and tests call `await asyncopation.setup()` and `await asyncopation.close(timeout=10)`
themselves. Using a database before `setup()` (the query path, e.g. `alist()`) opens its pool once, lazily, with a logged
warning that recommends the lifespan wrapper. `setup()` opens every database whose engine is
supported and skips the others. MySQL/MariaDB are not supported yet.

To combine the pools with other startup/shutdown work, call `setup()` / `close()` from your own
lifespan handler instead of wrapping the app:

```python
from contextlib import asynccontextmanager

import asyncopation


@asynccontextmanager
async def lifespan(app):  # e.g. Starlette(lifespan=lifespan)
    await asyncopation.setup()
    try:
        yield
    finally:
        await asyncopation.close()
```

**In tests**, a test runner creates the test databases after `ready()` and renames `NAME`. Call
`asyncopation.configure()` once they exist (for example in a session fixture right after
`setup_databases`); until then opening a driver fails with `ImproperlyConfigured` instead of
connecting to the original database.

## Reading data (PostgreSQL)

`aq()` wraps any QuerySet or Manager; chain it as usual and await the evaluation. Evaluation is
asynchronous end to end: Django builds the SQL, a native async driver runs it.

```python
from asyncopation import aq

books = await aq(Book.objects.filter(published=True).order_by("title")).alist()
book = await Book.aobjects.aget(pk=1)  # with `aobjects = AsyncObjects()` on the model
how_many = await Book.aobjects.filter(published=True).acount()
titles = await aq(Book.objects.values_list("title", flat=True)).alist()
```

`aq()` wraps a clone of the QuerySet you pass (the one exception is a QuerySet whose result cache is
already filled, which `alist()` only reads: a prefetched related manager, or a stored one that a user-defined method returns), so `alist()` fills the wrapper's own cache and never
yours: a QuerySet kept in a class attribute does not return stale rows to later requests. This holds for combinations too (`aq(Book.objects.none()) | qs`, `.union(qs)`, where Django returns `qs` itself): the result is a clone, and a user-defined chaining method must return a new QuerySet. A wrapper nested inside an argument (`Prefetch(queryset=aq(...))`, a list, a `Q`) is not unwrapped and is unsupported: pass its `.queryset`. Keep the wrapper on the left of `|`, `&` and `^`: `QuerySet | aq(...)` runs Django's operator, which never defers to the wrapper, and returns a plain QuerySet that does not get `FETCH_RAISE` from `aq()`. Wrapping a QuerySet whose cache is already filled (a prefetched related manager, a QuerySet evaluated synchronously) keeps that cache's instances in their original fetch mode, which is not `FETCH_RAISE`. A
Manager's own fresh QuerySet is used directly (`Manager.get_queryset()` is assumed to return a
fresh QuerySet, as Django's and related managers do). `aq()` and `aobjects` apply `FETCH_RAISE`: touching an
unloaded relation or a deferred field raises
`FieldFetchBlocked` instead of querying synchronously. Synchronous evaluators (`list(aq(qs))`,
`aq(qs).get()`, `len(...)`, `aq(qs).iterator()`, a slice with a step such as `aq(qs)[::2]`) raise
`asyncopation.SyncEvaluationError`, and `a*` methods that are not implemented yet (`acreate`,
`aiterator`, ...) raise `NotImplementedError`, as does `raw()` (it would return an unwrapped
`RawQuerySet`). A `QuerySet` that cannot match (`.none()`, `pk__in=[]`) runs no statement, but the
read API still opens the alias's pool first (ADR-0004).
The read API on PostgreSQL is `alist()`, `aget()`, `afirst()`, `acount()`, `aexists()` and `async for`
(no `prefetch_related` yet; MySQL/MariaDB follow). Related managers: see below.

### `aobjects`: the manager level

A model that declares `aobjects = AsyncObjects()` (a third-party one gets it with
`AsyncObjects.attach(Model)`) has a manager-level object next to `objects` (ADR-0009). It is not a
Django `Manager` and never replaces `objects`. It is bound to the model's default manager and
behaves like it:

- QuerySet methods return an `AsyncQuerySet` (`Book.aobjects.filter(...)`, a custom QuerySet's
  methods), and so do methods defined only on the manager (`Book.aobjects.published()`).
  `Book.aobjects.all()` follows the manager's `all()` override, as `Book.objects.all()` does.
- The evaluators are there: `await Book.aobjects.aget(pk=1)`, `alist()`, `afirst()`, `acount()`,
  `aexists()`. Each call runs its own query, as on a manager.
- What a manager cannot do needs `.all()` first: slicing (`Book.aobjects.all()[:20]`), `|` / `&` /
  `^`, `.queryset` and `async for`.
- `Book.aobjects.db_manager("replica")` keeps your subclass, and `aq(Book.aobjects)` is a fresh
  `AsyncQuerySet`.
- Coroutines and async generators that a Django manager defines (`UserManager.acreate_user`,
  `aget_by_natural_key`) raise `NotImplementedError`, because they run on `sync_to_async` (a
  thread). So does a manager method that returns a coroutine or an async generator.
- Manager or QuerySet methods that query synchronously (`create_user`, `get_by_natural_key`,
  `return self.first().title`) still raise `SynchronousOnlyOperation`.

Write async manager logic on a subclass. It reaches the QuerySet API through `self` and does its
I/O with the evaluators, so there is no thread hop:

```python
from asyncopation import AsyncObjects


class BookAsyncObjects(AsyncObjects):
    async def apublished_by(self, author):
        return await self.filter(author=author, published=True).alist()

    async def aget(self, *args, **kwargs):  # evaluators can be overridden
        return await super().aget(*args, **kwargs)


class Book(models.Model):
    aobjects = BookAsyncObjects()  # third-party model: BookAsyncObjects.attach(Book)
```

Things to know about subclasses:

- `self.model` is the class the object was read from (a child or a proxy model binds its own), and
  `model` and `name` cannot be redefined (`TypeError`).
- Names starting with `_asyncopation_` are reserved for the binding machinery. This is not
  checked, so do not define such names on a subclass.
- `super()` reaches only what `AsyncObjects` defines (the evaluators). It does not reach proxied
  names. Call the manager's own method with `super().__getattr__("published")(...)`, or a QuerySet
  method with `aq(self).filter(...)`. `super().acreate()` raises `AttributeError` until the write
  API exists.
- An evaluator override applies to the manager-level call only. `Book.aobjects.filter(...).aget()`
  and `aq(Book.aobjects).aget()` go to the `AsyncQuerySet` and bypass it, just as overriding
  `Manager.get` does not change `Book.objects.filter().get()`. An override used for access control
  must cover the chaining methods too.

An async `create_user` becomes possible with the write API (#20), as a subclass method such as
`return await self.acreate(username=username, password=make_password(password))`. `make_password`
hashes on the event loop, blocking it for the hash's CPU time.

`aobjects` does not refuse a swapped-out model; attach it to the model in use.

### Related managers and generic relations

`aq()` takes a related manager as it takes a QuerySet: reverse foreign keys, many-to-many in both
directions, composite-pk reverse foreign keys and generic relations, with every evaluator and any
chaining. A prefetched manager is read from its prefetch cache, with no statement, as the sync
manager reads it.

```python
books = await aq(author.books.filter(published=True)).alist()
tags = await aq(book.tags).acount()
has_editions = await aq(book.editions).aexists()  # composite-pk reverse foreign key
```

A generic relation (`GenericRelation`, such as `author.comments`) needs its ContentType before
`aq()` runs: Django's descriptor looks it up when `author.comments` is read, and on a cold
ContentType cache that lookup is a synchronous query, so in a coroutine it raises
`SynchronousOnlyOperation`. Fill Django's cache first with `aprime_content_types()`, which runs the
lookup on Asyncopation's own driver (ADR-0012):

```python
import asyncopation

# once, at startup (for example after `await asyncopation.setup()` in your lifespan handler):
# every ContentType row of the default database, one query
await asyncopation.aprime_content_types()

# or per model; a model already cached costs no query
await asyncopation.aprime_content_types(Author, Book)

# per database: the cache is per alias, and the descriptor reads the alias the instance came from
await asyncopation.aprime_content_types(Author, using="replica")
comments = await aq(author.comments).alist()  # author read from "replica"
```

- With no argument (also an empty unpacked list, `aprime_content_types(*[])`) it loads the alias's
  rows but **cannot report a missing row**: a model without a
  ContentType row still queries (and raises `SynchronousOnlyOperation`) when its generic relation
  is read. Pass the models to have that reported: a model without a row raises
  `ContentType.DoesNotExist` after the rows found are cached. The helper never creates rows
  (Django's own lookup would); run `migrate`.
- Passing an instance does not prime the alias it came from: pass `using=instance._state.db`.
- `using=None` primes the alias the router picks for ContentType, which is also the alias a join
  through a generic relation (`Book.objects.filter(comments__body=...)`) reads while Django builds
  the SQL; on a cold cache that join raises `CompileOnlyConnectionError`.
- The cache is process-global and Django empties it in `ContentType.objects.clear_cache()`
  (`flush`, `TransactionTestCase`, `remove_stale_contenttypes`): prime again after that.
- It needs `django.contrib.contenttypes` in `INSTALLED_APPS` (`ImproperlyConfigured` otherwise);
  `import asyncopation` never imports it.

## Concurrency and transactions

`async_atomic` (#19) is not available yet: what follows is the ownership
model it will build on (ADR-0001). Outside a transaction every statement will borrow its own
pooled connection, so statements run under `asyncio.gather` execute in parallel. Inside an
`async_atomic` block one connection will be pinned to the task that opened it: using it from
another task (a `gather` or `TaskGroup` child, a task created inside the block), re-entrantly
while a statement or stream is in flight, or after the block ended raises
`asyncopation.ConcurrentQueryError` (a `RuntimeError`, not a `DatabaseError`, so retry loops do
not swallow it). Run concurrent work outside the transaction.

## Observing queries

`asyncopation.observe(fn)` calls a synchronous `fn(event)` for every statement, stream and
transaction-control call the current task (and the tasks it starts, such as `gather` children)
runs until the block exits (ADR-0005; a task that outlives the block stops reporting to it then). Each call gives a `query_started` event right before the
driver call (before the interceptor chain, when there is one) and a `query_finished` event when it returns, fails or is cancelled (a stream: when it
closes), with `alias`, `kind` (`query`, or `transaction` for BEGIN/COMMIT/ROLLBACK), `sql`,
`params`, `many`, `rowcount`, `error`, `queue_time`, `query_time` and `total_time` (seconds).
Parameters are only included for an observer registered with `params=True`, or for all while
`settings.DEBUG` is true. An observer that raises an `Exception` is logged and never fails the
query; a `BaseException` (a cancellation, `KeyboardInterrupt`, `pytest.fail`) propagates once the
other observers got the event. Observers
run inline on the event loop for every query, so they must not block (no file or network I/O);
an async consumer registers an `asyncopation.connection.QueueObserver(maxsize=1000)` (created
inside the running loop) and drains it with `await queue.get()` or `async for`; when it is full,
new events are dropped and counted in `dropped`. Process-wide observers use
`asyncopation.connection.add_observer(fn)` / `remove_observer(fn)`.

```python
import asyncopation

slow = []


def record_slow(event):
    if event.name == "query_finished" and event.total_time > 0.1:
        slow.append((event.sql, event.total_time, event.error))


with asyncopation.observe(record_slow):
    books = await Book.aobjects.filter(published=True).alist()
```

`asyncopation.intercept(fn)` wraps every `fetch_all` / `execute` / `execute_many` the current task
tree runs in an async chain shaped like Django's `execute_wrapper`: `await fn(execute, sql,
params, many, context)`, where `context` is `{"alias", "method", "pinned"}`. Call
`await execute(sql, params, many, context)` to go on, or return a list of rows (`fetch_all`) or an
`ExecResult` without calling it to replace the query (test doubles). Streams and transaction
control are not interceptable. Observers still see a replaced query, with the original SQL. The
connection is acquired before the chain runs, so an interceptor that awaits holds it. An
interceptor's own error propagates to the caller; inside a transaction it does not break the
transaction unless the driver call itself failed. An interceptor that runs a query itself is
intercepted again (guard against recursion) and, outside a transaction, borrows a second pooled
connection while holding the first. Process-wide interceptors use
`asyncopation.connection.add_interceptor(fn)` / `remove_interceptor(fn)`.

```python
import asyncopation
from asyncopation.testing import ExecResult


async def no_writes(execute, sql, params, many, context):
    if context["method"] == "fetch_all":
        return await execute(sql, params, many, context)
    return ExecResult(rowcount=0)  # pretend every write touched nothing


with asyncopation.intercept(no_writes):
    books = await Book.aobjects.filter(published=True).alist()
```

## Testing upper layers without a database

`asyncopation.testing.RecordingDriver` implements the `AsyncDriver` protocol in memory: queue the
results a test needs, run the code under test, then inspect the statement log. `Capabilities` and
`ExecResult` are re-exported from `asyncopation.testing`.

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

## Development

Requirements: [uv](https://docs.astral.sh/uv/), Docker. MySQL differential tests also need the
`mysqlclient` build dependencies (`brew install mysql-client pkg-config` or
`apt install libmysqlclient-dev`) and `uv sync --group mysql-sync`. With mysqlclient installed also
run `ASYNCOPATION_REQUIRE_MYSQLDB=1 uv run pytest tests/unit/django_drift tests/unit/compile`: the
MySQL wrapper drift suite and the "no `MySQLdb` is loaded" checks only mean something there (CI runs
them in the integration and Django-main jobs).

```bash
uv sync                     # install dev + e2e dependency groups
make db-up                  # PostgreSQL, MySQL, MariaDB via docker compose (tmpfs)
make check                  # ruff + ty + import-linter + guards + agent config sync + unit tests
make test-int               # integration tests (ASYNCOPATION_DB=postgresql|mysql|mariadb)
make test-e2e               # boots uvicorn on the harness site
make bench-micro            # in-process micro-benchmarks
make bench                  # k6 load test: WSGI vs ASGI core vs Asyncopation
make help                   # everything else
```

Tooling: uv, pytest (+ pytest-asyncio, pytest-django, pytest-timeout, Hypothesis), ruff (format + lint),
ty (types), import-linter (layers), project guards in `tools/guards`, k6 (load).

## Working with coding agents

The repository is set up for Claude Code, Codex and Pi as first-class citizens. Start with
[docs/workflow.md](docs/workflow.md); agents read [AGENTS.md](AGENTS.md) (Claude Code via
[CLAUDE.md](CLAUDE.md)).

## Documentation

- [docs/design/plan.md](docs/design/plan.md) - background, design, roadmap
- [docs/architecture.md](docs/architecture.md) - layers and invariants
- [docs/adr/](docs/adr/) - architecture decision records
- [docs/workflow.md](docs/workflow.md) - the agentic development workflow
- English is the source language; translated documents use a `-<LANG>` suffix (`README-KO.md`),
  see [docs/i18n.toml](docs/i18n.toml).
