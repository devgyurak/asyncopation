# Changelog

All notable changes are documented here. Format: [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

## [0.1.0] - 2026-12-26

**The first release of Asyncopation: truly asynchronous execution for the Django ORM.** Django still builds the SQL;
Asyncopation runs it on native async drivers (psycopg 3, asyncmy) instead of a thread with `sync_to_async`.

```python
books = await Book.aobjects.filter(published=True).alist()  # native async I/O
await books[0].afetch("author")  # loads the authors of all these books in one query
```

```bash
pip install "django-asyncopation[postgresql]==0.1.0"  # or [mysql], for MySQL and MariaDB
```

It needs Python 3.12+, Django 6.1, asgiref 3.13+ and an ASGI server, and works with PostgreSQL, MySQL and MariaDB:
[Setup](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/guide/setup.md).

> [!WARNING]
> **Pre-alpha.** The results are tested against Django's own ORM on all three databases, but the API may still change in any 0.x release. Read the
> [known limitations](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/guide/migration.md#known-limitations) first.

### Highlights
- **Queries that run at the same time.** Outside a transaction, every query in an `asyncio.gather()` gets its own connection from the pool. A connection
  goes back to the pool after the query, not at the end of the request.
- **The ORM you know.** `aobjects` stands next to `objects`, and `aq()` wraps any QuerySet, manager or related manager, also of models you cannot edit.
- **No hidden queries.** A relation that was not loaded raises. `afetch()` loads it for all objects of the result in one query.
- **Async transactions.** `async_atomic` has savepoints and `on_commit`. A write with Django's own async methods, which would escape the block, raises.

### What is in it
- **Reading:** `alist()`, `aget()`, `afirst()`, `alast()`, `acount()`, `aexists()`, `aaggregate()`, `ain_bulk()`, `aiterator()`, `async for` and more; `select_related()`,
  `prefetch_related()`, `aprefetch_related_objects()` and `raw()`.
- **Writing:** `asave()`, `acreate()`, `abulk_create()`, `aupdate()`, `abulk_update()`, `aget_or_create()`, `aupdate_or_create()`, `adelete()` with Django's `on_delete` rules, and `aadd()`,
  `aremove()`, `aclear()` and `aset()` on relations, with Django's signals. `@async_override` declares the async version of your own `save()` or `delete()`.
- **Django's spelling:** with `class Book(AsyncModel, models.Model)`, `book.asave()`, `book.adelete()` and `book.arefresh_from_db()` run on Asyncopation.
- **Less work per request:** `declare()` compiles a query once and runs it with other values, and `asyncopation.asgi.get_asgi_application()` serves an async
  view that stays off Django's synchronous ORM without starting a thread.
- **Operations:** connection pools, PgBouncer and ProxySQL, observers and interceptors for logging and metrics.
- **Testing:** `capture_queries()`, `assert_num_queries()` and a recording driver for tests without a database.
- **API frameworks:** examples and adapters for django-modern-rest, django-ninja, django-bolt and adrf.

The [guide](https://github.com/devgyurak/asyncopation/tree/v0.1.0/docs/guide) covers each of them, in English and Korean.

### Good to know
- **Write `await asave(book)`, not `await book.asave()`,** unless the model uses `AsyncModel`: the second one is Django's and saves on another connection.
- **Django's `TestCase` does not work with Asyncopation** for the same reason: [Testing](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/guide/testing.md).
- **Django 6.1 only.** Asyncopation uses internals of the ORM, so each Django minor needs its own release. SQLite and Oracle are not supported.
- **It refuses rather than skips your code:** an override of `save()`, `delete()` or a QuerySet method without a declared async version raises `NotImplementedError`.

### Performance
On one machine with PostgreSQL and 50 concurrent clients, Asyncopation answered 1.8-2.6 times the requests per second of Django's async ORM with Django's
pool. The ORM gives 1.2-1.4 times, the ASGI handler the rest, and only on a site without synchronous middlewares. It is made for applications that need ASGI, and no
reason to leave WSGI. The method, the MySQL and MariaDB results and the limits are in the [benchmarks](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/benchmarks.md).

### History
The changes made on the way to this release are in the [development log](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/development-log-0.1.0.md).
