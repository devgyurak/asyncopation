# Changelog

All notable changes are documented here. Format: [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

### Added
- Database passwords from an async function: `DATABASES[alias]["ASYNCOPATION"]["password"]`, called with the alias for every connection Asyncopation opens (pool, first connection and `kill_on_cancel`), for changing credentials such as AWS IAM tokens for RDS and Aurora ([guide](docs/guide/setup.md#passwords-from-a-function), ADR-0027, #160). The function wins over `PASSWORD` and over a password in `OPTIONS`; errors of the function arrive as their own object on the first connection of every database and on MySQL/MariaDB/Oracle borrows (on a PostgreSQL later pool startup or borrow, as the cause of the pool timeout), and such an error, including an independently cancelled future or provider `CancelledError` wrapped in an `OperationalError` as described below, is not a lost connection. Only a real async function is accepted (a marked synchronous one, a callable proxy exposing an async `__code__`, or a synchronous `functools.partial` subclass is refused); on MySQL/MariaDB the result must fit in `latin1`, a failed or cancelled pool warm-up closes the sessions it opened (shielded cleanup: waits up to 5 s, cancels the drain, awaits its cancellation, then closes what remains), and a hanging later warm-up is `OperationalError` with the named cause. PostgreSQL startup timeouts use the startup deadline for the active call with any stored failure as its cause, ordinary borrows keep the last stored error, failed startup cleanup closes detached sessions despite cancellation, and errors starting during close are forgotten. An independently cancelled future or a provider-raised `CancelledError` in the function becomes an `OperationalError` with its `CancelledError` as cause directly for the first connection and on MySQL, MariaDB and Oracle opens and borrows (on a PostgreSQL pool startup or borrow, as the cause of the `PoolTimeout`). Valid Oracle URL addresses (`tcp://`, `tcps://` or a leading `//`) with `@` in a query value are accepted, while ambiguous credential-like addresses and URLs of other schemes (`config-file://`, `ldap://`) are refused. Password-function messages are kept out of Asyncopation's logs, robust `on_commit()` hooks, the session store, and Django's request/security/dispatch/task loggers, and out of lifespan failure messages (a project's own logger that logs the exception itself is not covered); a static-password borrow does not read another alias's timeout diagnostic. A function that catches its cancellation cannot undo it, and closing a pool ends the calls under way. Oracle accepts `OPTIONS["password"]` beside the function (the function wins), requires `USER`, and validates connect strings without echoing them. A project backend in `ENGINE` can sit beside Asyncopation with `DATABASES[alias]["ASYNCOPATION"]["engine"]` naming the canonical engine; its own connections keep Django's backend, and the guard, `rolled_back()` and `RollbackTestCase` work on the alias. Configuration `repr()`s no longer show passwords, nor does Django's HTML error report for a login that a server refuses (MySQL and MariaDB over TLS, and Oracle); an invalid engine value is reported by type only, and a password error in the ASGI lifespan failure message shows only its class. `OPTIONS["access_token"]` and a credential-bearing `NAME` are refused beside the function on Oracle. The extra `postgresql` now names `psycopg-pool>=3.3`. Limits: the IAM login was not tested against a real RDS instance, a package that puts its own keys in `OPTIONS` (such as django-iam-dbauth) cannot share the alias, and on PostgreSQL a later pool startup or borrow error appears when the timeout expires.
- Oracle support, on python-oracledb, with the extra `oracle` (`django-asyncopation[oracle]`) and a [guide page](docs/guide/oracle.md). It is tested on Oracle 23 and 21; 19c should work, as with Django, but is not tested. Reads, writes, deletions and transactions give what Django gives there, except for some LOB values, and for a COMMIT that fails: Django can let an `oracledb` error out, and its next COMMIT on that connection then runs the `on_commit()` hooks of the failed block, unless a rollback or a close comes first; you get a `django.db.DatabaseError`, and the hooks are dropped (ADR-0024 Decision 10). Where no converter of Django reads the LOB, as in a column of `raw()` that belongs to no field or an expression with a `CharField` as its output field, you get `str` or `bytes` instead of an `oracledb.LOB` to read. An empty LOB that is not NULL is `None` in such a column of `raw()` and in a `JSONField`. On Oracle 21 a query with `JSONObject()` gives its values, where Django 6.1 can fail with `ORA-24826`. `setup()` now opens an Oracle alias, which it skipped before. That needs python-oracledb 26.2 in Thin mode; with another version or in Thick mode the alias is skipped as before, with a warning at startup, and a query on it raises `ImproperlyConfigured`. Call `oracledb.init_oracle_client()` in your settings if you use Thick mode: when it is called later, `setup()` fails. If your project has an Oracle database that Asyncopation should leave alone, name the others in a lifespan of your own: `await asyncopation.setup(["default"])` (#157, #164, #165, #166, #167).
- On Oracle, `prefetch_related()` and `afetch()` load the objects of a foreign key also for more than 1000 different keys, in one statement. Django 6.1 fails there from Oracle 23.4 on (#157, #165).
- Tests that roll back: `asyncopation.testing.RollbackTestCase`, a Django `TestCase` with `asyncSetUp()` and `asyncTearDown()`, and `rolled_back()`, a context manager for pytest fixtures. What Asyncopation writes in a test is rolled back at its end, so the tables need not be emptied as with `TransactionTestCase`. A statement that commits by itself, such as DDL on MySQL, MariaDB and Oracle, makes the test fail with an error that says so. `durable=True`, `on_commit()` hooks, `gather()` and requests through `AsyncClient` work inside. Create the test data with Asyncopation: factories on Django's ORM and `setUpTestData()` raise `TransactionEscapeError` there, and a query of Asyncopation in `setUp()` raises `RuntimeError` ([guide](docs/guide/testing.md#tests-that-roll-back), ADR-0025, #158, #168).
- Database sessions without a thread: `SESSION_ENGINE = "asyncopation.sessions.db"`. It is Django's database engine with async methods that run on Asyncopation's connections, so sessions that exist go on and you can go back. `await request.session.asave()` inside `async_atomic()` and in tests that roll back is part of the transaction, and `asyncopation.asgi.get_asgi_application()` saves a changed session at the end of the request without a thread, unless code of your project takes part, such as an engine, a model or a signal receiver of its own. In tests, use `self.async_client` of `RollbackTestCase` or the new `asyncopation.testing.AsyncClient` ([guide](docs/guide/sessions.md), ADR-0026, #159, #171).
- Users, permissions and logins on Asyncopation's connections: list `"asyncopation.auth.backends.ModelBackend"` in `AUTHENTICATION_BACKENDS`, before Django's, which the sessions that exist need. `await request.auser()`, `await user.ahas_perm(...)` and `aauthenticate()` then run Django's queries without a thread and without a second connection. `asyncopation.auth.alogin()` also writes `last_login` there, so a login works inside `async_atomic()` and in tests that roll back; `self.async_client.alogin()` and `aforce_login()` of `RollbackTestCase` do too. Passwords are still hashed in a thread, and an outdated hash is no longer made again on the event loop, unless the user model has an `acheck_password()` of its own that calls Django's. New system check: `asyncopation.W003` ([guide](docs/guide/authentication.md), ADR-0026, #159, #173).
- `discard()` on the connection of a driver (`AsyncDbConnection`) closes it, also under a statement of another task. A driver of your own, or a fake of one, needs it for `rolled_back()` (#158).

### Fixed
- A declared query compared with `""` does what `filter()` does when Oracle is the project's `default` database, where an empty string is NULL: `IS NULL`, with the same rows. A negated filter in a query with annotations raises `ValueError` for `""`, and so does a filter on a relation that may be missing in a query with annotations, expressions, an XOR and the like. Nothing changes for other projects (#157, #163).
- `SELECT ... FROM DUAL` on Django's own connection inside an open `async_atomic` block no longer gives a `TransactionEscapeWarning`: DUAL is no table. That holds on MySQL and MariaDB too. A table below DUAL, or beside it in the usual forms (`FROM DUAL, t`, `FROM DUAL JOIN t`), still gives the warning (#157, #165).
- `ALTER SESSION` on Django's own connection inside an open `async_atomic` block no longer raises `TransactionEscapeError`: it changes the settings of the session, as `SET` does, which passed already (#157, #166).
- A first query or a `setup()` that is cancelled in the moment in which its pool has just opened closes that pool. It stayed open, and `close()` did not know of it (#158).

## [0.1.1] - 2026-12-26

**A security release.** Update if you use MySQL or MariaDB with one of the character sets under Security. It also needs Django 6.1.4, which fixes vulnerabilities of Django itself. Read the four changes under Breaking first.

```bash
pip install --upgrade "django-asyncopation[postgresql]==0.1.1"  # or [mysql]
```

### Security
- **MySQL and MariaDB: update if you set `OPTIONS["charset"]` to `gbk`, `gb18030`, `big5`, `sjis`, `cp932` or `ujis`.** Values were not escaped correctly in these charsets. The default `utf8mb4` and PostgreSQL are not affected. If you cannot update yet, remove `charset` from `OPTIONS`, so that the connection uses `utf8mb4`. In every charset but UTF-8 and `latin1`, a binary value now takes twice its size on the wire, which counts against `max_allowed_packet`. The `mysql` extra now needs asyncmy 0.3, which has [more security fixes](https://github.com/long2ice/asyncmy/blob/v0.3.0/CHANGELOG.md).

### Breaking
- **A read method that a QuerySet class overrides is no longer skipped.** `aq(qs).acount()` ignored a `count()` of your own QuerySet class and ran Django's query, so the result could be wrong without an error. It now raises `NotImplementedError` until the class has an async version, `async def acount(self)` marked with `@async_override`, as the writes already do. The same holds for `get`, `first`, `last`, `earliest`, `latest`, `exists`, `contains`, `aggregate`, `in_bulk` and `explain`, and for the calls that use them inside, such as `afetch()` and `arefresh_from_db()` for `get()` ([how to write one](https://github.com/devgyurak/asyncopation/blob/v0.1.1/docs/guide/reading.md#queryset-classes-with-their-own-count-or-get)). It is in a patch release because it fixes a wrong result. An `async def aget(self)` of your own without the mark is refused where you call it (`aq(qs).aget()`), and so are `aearliest()` and `alatest()` of a class that overrides `_earliest()`. `aq_base(x).acount()` and the other reads now go on behind the class that calls them, as the writes do. Two things that cannot call your `get()` refuse a class that has one: a deferred key that a prefetch, a delete or a write has to load, and `aget()` / `afirst()` of a declared query. Nothing changes for classes that define none of these methods (#147).
- **MySQL and MariaDB: `OPTIONS["ssl"]` now verifies the server's certificate and host name**, also without a `ca`. This comes with asyncmy 0.3, which this release needs for its security fixes. A connection to a server with a self-signed certificate can fail: set `OPTIONS["ssl"] = {"verify_mode": False}` to encrypt without verifying, or give the server a certificate that Python accepts ([TLS](https://github.com/devgyurak/asyncopation/blob/v0.1.1/docs/guide/mysql.md#driver-and-options)).
- **MySQL and MariaDB: a login that sends the password as clear text now needs TLS that verifies the server.** This concerns AWS IAM authentication for RDS and Aurora and some LDAP or PAM logins. Set `OPTIONS["ssl"]` with the `ca` of the server, and leave `verify_mode` and `check_hostname` on; otherwise the login fails with error 2059. A Unix socket needs no `ssl`. Logins with other methods work as before ([TLS](https://github.com/devgyurak/asyncopation/blob/v0.1.1/docs/guide/mysql.md#driver-and-options)).
- **Django 6.1.4 is the minimum.** A project that stays on an earlier 6.1 release stays on Asyncopation 0.1.0 and gets no later fixes. Django 6.1.4 fixes [known vulnerabilities](https://docs.djangoproject.com/en/6.1/releases/6.1.4/) of the earlier 6.1 releases. With it, `afetch()` of a foreign key whose row is gone raises `RelatedObjectDoesNotExist` also on the first access when several objects load together, as Django does.

### Fixed
- The ASGI handler starts no thread for a request that needs none with asgiref 3.14 too. Until now it did so only with 3.13; with 3.14, which `pip` installs today, every request got a thread, as in Django (#105).

### Changed
- Tested with Django 6.1.4, psycopg 3.3.11 and psycopg_pool 3.3.4.
- The ports of Django's code also hold on Django's development version (the next minor), so its CI job passes again (#105). The supported version is still Django 6.1.

## [0.1.0] - 2026-12-26

**The first release of Asyncopation: truly asynchronous execution for the Django ORM.** Django still builds the SQL; Asyncopation runs it on native async drivers (psycopg 3, asyncmy) instead of a thread with `sync_to_async`.

```python
# the model has: aobjects = AsyncObjects() and afetch = AsyncFetch()
books = await Book.aobjects.filter(published=True).alist()  # native async I/O
await books[0].afetch("author")  # loads the authors of all these books in one query
```

```bash
pip install "django-asyncopation[postgresql]==0.1.0"  # needs libpq, or add "psycopg[binary]"
pip install "django-asyncopation[mysql]==0.1.0"       # MySQL and MariaDB; Django still needs mysqlclient
```

It needs Python 3.12+, Django 6.1, asgiref 3.13+ and an ASGI server, and works with PostgreSQL, MySQL and MariaDB. Start with the [quick start](https://github.com/devgyurak/asyncopation/blob/v0.1.0/README.md#quick-start) and [Setup](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/guide/setup.md).

> [!WARNING]
> **Alpha.** The results are tested against Django's own ORM on all three databases, but the API may still change in any 0.x release. Read the [known limitations](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/guide/migration.md#known-limitations) first.

### Highlights
- **Queries that run at the same time.** Outside a transaction, every query in an `asyncio.gather()` gets its own connection from the pool, and gives it back after the query, not at the end of the request. Inside `async_atomic` there is one connection, and queries at the same time raise.
- **The ORM you know.** `aobjects` stands next to `objects`, and `aq()` wraps any QuerySet, manager or related manager, also of models you cannot edit.
- **No hidden queries.** A relation that was not loaded raises. `afetch()` loads it for all objects of the result in one query.
- **Async transactions.** `async_atomic` has savepoints and `on_commit`. A write with Django's own async methods, which would escape the block, raises.

### What is in it
- **Reading:** `alist()`, `aget()`, `afirst()`, `alast()`, `acount()`, `aexists()`, `aaggregate()`, `ain_bulk()`, `aiterator()`, `async for` and more; `select_related()`, `prefetch_related()`, `aprefetch_related_objects()` and `raw()`.
- **Writing:** `asave()`, `acreate()`, `abulk_create()`, `aupdate()`, `abulk_update()`, `aget_or_create()`, `aupdate_or_create()`, `adelete()` with Django's `on_delete` rules, and `aadd()`, `aremove()`, `aclear()` and `aset()` on relations, with Django's signals. `@async_override` declares the async version of your own `save()` or `delete()`.
- **Django's spelling:** with `class Book(AsyncModel, models.Model)`, `book.asave()`, `book.adelete()` and `book.arefresh_from_db()` run on Asyncopation.
- **Compiled queries:** `declare()` compiles a query once and runs it with other values.
- **An ASGI handler:** `asyncopation.asgi.get_asgi_application()` starts a thread only for a request that needs one, such as one with a synchronous view or middleware, a query of Django's own ORM, a CSRF check or a saved session ([the whole list](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/guide/setup.md)). This needs asgiref 3.13; with a later one every request gets a thread, as in Django.
- **Operations:** connection pools, observers and interceptors for logging and metrics, and tested settings for [PgBouncer and ProxySQL](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/guide/proxies.md).
- **Testing:** `capture_queries()` and `assert_num_queries()`.
- **API frameworks:** [tested examples](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/guide/api-frameworks.md) for django-modern-rest, django-ninja, django-bolt and adrf, with small adapters to copy.

The [guide](https://github.com/devgyurak/asyncopation/blob/v0.1.0/README.md#guide) covers each of them, in English and Korean.

### Good to know
- **Write `await asave(book)`, not `await book.asave()`,** unless the model uses `AsyncModel`: the second one is Django's and saves on another connection.
- **Your own write methods are refused, not skipped.** A write that would skip your override of `save()`, `delete()` or a write method of a QuerySet or manager class raises `NotImplementedError` until you declare its async version.
- **Your own read methods are not called.** `acount()` does not run a `count()` that your QuerySet class overrides, and so on for `get()`, `exists()` and the others. Filters in `get_queryset()` and in chaining methods apply as usual.
- **Django's `TestCase` does not work with Asyncopation**, because it wraps the test in a transaction on Django's connection: [Testing](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/guide/testing.md).
- **Use an ASGI server in development too** (`uvicorn mysite.asgi:application --reload`). `manage.py runserver` is WSGI and opens a new pool for every request.
- **Django 6.1 only.** Asyncopation uses internals of the ORM, so each Django minor needs its own release. SQLite and Oracle are not supported.

### Performance
With PostgreSQL on the same machine and 50 concurrent clients, Asyncopation answered 1.8-2.6 times the requests per second of Django's async ORM with Django's pool. The ORM gives 1.2-1.4 times, the ASGI handler the rest, and only on a site without synchronous middlewares. Asyncopation is made for applications that need ASGI and is no reason to leave WSGI. The method, the MySQL and MariaDB results and the limits are in the [benchmarks](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/benchmarks.md).

### History
The changes made on the way to this release are in the [development log](https://github.com/devgyurak/asyncopation/blob/v0.1.0/docs/development-log-0.1.0.md).
