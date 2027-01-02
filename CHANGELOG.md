# Changelog

All notable changes are documented here. Format: [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

### Added
- **`asyncopation.connection.pool_stats(alias="default")`** tells how many connections of a pool are in use and idle, and how many tasks wait for one, to choose `max_size` and to watch a pool in production. The numbers are those of the running event loop of one process ([observing](https://github.com/devgyurak/asyncopation/blob/develop/docs/guide/observing.md#pool-numbers), #194).
- **`manage.py check` warns about a QuerySet class that changes the rows while Django reads them** (`asyncopation.W004`): an override of `_fetch_all()`, `_prefetch_related_objects()`, `__iter__()`, `aiterator()` or `__aiter__()`, or an `aiterator()` of a manager class. Asyncopation does not call these for the rows of a query, so they can differ from Django's; what happens when you read has not changed. The guide says what to do, how to silence the warning, and what the check cannot see ([reading](https://github.com/devgyurak/asyncopation/blob/develop/docs/guide/reading.md#classes-that-change-the-rows-while-they-are-read), #195).
- The guide shows pages with Django's `AsyncPaginator`, which takes the QuerySets of `aobjects` and `aq()`, and tests hold it on every database ([reading](https://github.com/devgyurak/asyncopation/blob/develop/docs/guide/reading.md#pages-djangos-asyncpaginator), #196).
- A shared link to a page of the website shows a picture in the language of the page (#190).

## [0.2.1] - 2027-01-02

**A fix for MySQL and MariaDB, support for Python 3.15, and a website for the documentation.** Update if you use MySQL or MariaDB: a server that stopped answering could hold up the start of your application without end. If your server or your `init_command` is slow, read the entry under Changed first. Nothing changes in the library for PostgreSQL and Oracle.

```bash
pip install --upgrade "django-asyncopation[mysql]==0.2.1"  # or [postgresql], or [oracle]
```

### Added
- **A website for the documentation:** [asyncopation.devgyurak.com](https://asyncopation.devgyurak.com/), with the guide in English, Spanish, Korean and Portuguese, search, and the release notes (#182, #185).
- **Python 3.15** is supported. Nothing in the library had to change; the tests now run on it too (#179, #183).

### Fixed
- **MySQL and MariaDB: `setup()`, the start of `LifespanApp` and the first query of a process without `setup()` no longer wait forever for a server that accepts the connection and then stops answering.** `OPTIONS["connect_timeout"]`, 10 seconds by default, now limits each connection that they open, from TCP to the last query before the connection is ready. When the time is over, you get a `django.db.OperationalError`: number 2013 (`Lost connection to MySQL server ...`), or usually 2003 when no TCP connection was made. A TLS handshake that stalls can give either. The connections that were opened are closed at once, and a later `setup()` works. The time of an `ASYNCOPATION["password"]` function is not counted; the `timeout` of the pool limits it, as before ([guide](https://github.com/devgyurak/asyncopation/blob/v0.2.1/docs/guide/mysql.md#driver-and-options), #177, #181).

### Changed
- **MySQL and MariaDB: a login that takes longer than `connect_timeout` now fails** when `setup()` or the first query of a process without `setup()` opens the connection, also when the server is only slow. The limit is for the whole login: the answer of the server, your `init_command`, the query with which Asyncopation asks for the version and settings of the server, and an `OPTIONS["password_creator"]` call. Django's `connect_timeout` does not cover all of these. If your server or your `init_command` needs more than 10 seconds, raise `connect_timeout`. Later queries are not limited by it, and for a connection that the pool opens later the `timeout` of the pool counts, as before. `True` as the value is refused with a `ValueError`; it meant one second ([guide](https://github.com/devgyurak/asyncopation/blob/v0.2.1/docs/guide/mysql.md#driver-and-options), #177, #181).

## [0.2.0] - 2026-12-31

**Oracle, sessions and logins without a thread, tests that roll back, and database passwords that change.** Update also for the fix under Security. Read the entry under Breaking first if your project has an Oracle database.

```bash
pip install --upgrade "django-asyncopation[postgresql]==0.2.0"  # or [mysql], or [oracle]
```

### Security
- **A connection of Asyncopation that cannot be opened no longer puts the database password in Django's HTML error report.** When the server refused the login, could not be reached or did not answer in time, when the attempt was cancelled, or when another setting of the database, such as the sizes of the pool, was wrong, the report showed `PASSWORD` in the variables of our drivers and their libraries. That is the page with `DEBUG = True` and the mails to `ADMINS` with `include_html`; the text report did not show it. The `repr()` of a configuration no longer shows it either. Variables of your own code are still shown, except in parts that run during a login (a `connection_class` for PostgreSQL's pool, or, on PostgreSQL, MySQL and MariaDB, a password function whose login is cancelled), and Django's own connections can still show the password there. If such reports of yours went to others, change the password (#160, #174).

### Breaking
- **`asyncopation.setup()` and `LifespanApp` now open an Oracle database**, which they skipped before, so the start fails when it cannot be reached. This concerns you if one is in `DATABASES` and python-oracledb 26.2 is installed. To leave it to Django alone, give `setup()` only the aliases that Asyncopation shall open, in a lifespan of your own: `await asyncopation.setup(["default"])`. Leave out the Oracle database and every other that only Django uses, such as SQLite: `setup()` raises for one that it cannot open. With another version of python-oracledb, in Thick mode or with options that the driver refuses, `setup()` without names still skips it, with a warning, and a query on it raises `ImproperlyConfigured`; so does `setup()` when you name it. If you use Thick mode, call `oracledb.init_oracle_client()` in your settings: when it is called later, `setup()` fails ([guide](https://github.com/devgyurak/asyncopation/blob/v0.2.0/docs/guide/oracle.md#install-and-versions), #157, #164).

### Added
- **Oracle support**, on python-oracledb, with the extra `oracle` ([guide](https://github.com/devgyurak/asyncopation/blob/v0.2.0/docs/guide/oracle.md)). It is tested on Oracle 23 and 21; 19c should work, as with Django, but is not tested. Reads, writes, deletions and transactions give what Django gives there, except for some LOB values, and for a COMMIT that fails: Django can let an `oracledb` error out, and its next COMMIT on that connection then runs the `on_commit()` hooks of the failed block, unless a rollback or a close comes first; you get an error that `except django.db.Error` catches, and the hooks are dropped (ADR-0024 Decision 10). Where no converter of Django reads the LOB, as in a column of `raw()` that belongs to no field or an expression with a `CharField` as its output field, you get `str` or `bytes` instead of an `oracledb.LOB` to read. An empty LOB that is not NULL is `None` in such a column of `raw()` and in a `JSONField`. On Oracle 21 a query with `JSONObject()` gives its values, where Django 6.1 can fail with `ORA-24826`. It needs python-oracledb 26.2 in Thin mode (#157, #164, #165, #166, #167).
- **Database sessions without a thread:** `SESSION_ENGINE = "asyncopation.sessions.db"`. It is Django's database engine with async methods that run on Asyncopation's connections, so sessions that exist go on and you can go back. `await request.session.asave()` inside `async_atomic()` and in tests that roll back is part of the transaction, and `asyncopation.asgi.get_asgi_application()` saves a changed session at the end of the request without a thread, unless code of your project takes part, such as an engine, a model or a signal receiver of its own. In tests, use `self.async_client` of `RollbackTestCase` or the new `asyncopation.testing.AsyncClient` ([guide](https://github.com/devgyurak/asyncopation/blob/v0.2.0/docs/guide/sessions.md), ADR-0026, #159, #171).
- **Users, permissions and logins on Asyncopation's connections:** `"asyncopation.auth.backends.ModelBackend"` in `AUTHENTICATION_BACKENDS`, together with the session engine above. For who logs in with it, `await request.auser()`, `await user.ahas_perm(...)` and `aauthenticate()` run Django's queries without a thread and without a second connection. If you use Django's `ModelBackend` today, keep it in the list behind ours: the sessions that exist name it, and those users go on with a thread until their session is moved. A wrong password is then checked by both, the second time in a thread. `asyncopation.auth.alogin()` also writes `last_login` on Asyncopation's connection, so with both a login works inside `async_atomic()` and in tests that roll back; `self.async_client.alogin()` and `aforce_login()` of `RollbackTestCase` do too. Passwords are still hashed in a thread, and an outdated hash is no longer made again on the event loop, unless the user model has an `acheck_password()` of its own that calls Django's. Two system checks run when the backend is listed: `asyncopation.W003` for a user model with a `save()` of its own that a login cannot call, and, without a backend beside ours and Django's, `auth.E003` for a `USERNAME_FIELD` that is not unique ([guide](https://github.com/devgyurak/asyncopation/blob/v0.2.0/docs/guide/authentication.md), ADR-0026, #159, #173).
- **Tests that roll back:** `asyncopation.testing.RollbackTestCase`, a Django `TestCase` with `asyncSetUp()` and `asyncTearDown()`, and `rolled_back()`, a context manager for pytest fixtures. What Asyncopation writes in a test is rolled back at its end, so the tables need not be emptied as with `TransactionTestCase`. A statement that commits by itself, such as DDL on MySQL, MariaDB and Oracle, makes the test fail, and what was written before it can stay in the database; the error says so. `durable=True`, `on_commit()` hooks and requests through `AsyncClient` work inside. So does `gather()`, but all tasks share one connection, so such a test shows no race or deadlock between two connections. Create the test data with Asyncopation: factories on Django's ORM and `setUpTestData()` raise `TransactionEscapeError` there, and a query of Asyncopation in `setUp()` raises `RuntimeError` ([guide](https://github.com/devgyurak/asyncopation/blob/v0.2.0/docs/guide/testing.md#tests-that-roll-back), ADR-0025, #158, #168).
- **Database passwords from an async function**, for credentials that change while the process runs, such as AWS IAM tokens for RDS and Aurora: `DATABASES[alias]["ASYNCOPATION"]["password"]`. Asyncopation awaits it with the alias for every connection that it opens. It wins over `PASSWORD`, which stays Django's, and over a password in `OPTIONS`. It is an `async def` or an object whose `__call__` is one; a synchronous function is refused. A call may take as long as the `timeout` of the pool. An error of the function is raised as the same object, except where the pool of PostgreSQL opens connections in the background: there you get an `OperationalError` when the pool's time is over, with a `PoolTimeout` as its cause, which has the function's error as its own cause. The guide has the exceptions to this. Asyncopation's own loggers, `django.request`, `django.security`, `django.dispatch`, `django.tasks` and the message of a start that fails in `LifespanApp` name only the class of such an error. Any other logger that logs the exception itself, such as one of your project, is not covered. An IAM login was not tested against a real RDS instance, and packages that put keys of their own in `OPTIONS`, such as django-iam-dbauth, cannot share the alias ([guide](https://github.com/devgyurak/asyncopation/blob/v0.2.0/docs/guide/setup.md#passwords-from-a-function), ADR-0027, #160, #174).
- **A database backend of your project** in `ENGINE`, for example one that gives Django's own connections a changing password too: `DATABASES[alias]["ASYNCOPATION"]["engine"]` names the engine of Django that it extends. Asyncopation's connections do not use what your backend changes. Leave Django's own PostgreSQL pool off for such a backend: it asks for the password once. The engines of `django.contrib.gis` are refused ([guide](https://github.com/devgyurak/asyncopation/blob/v0.2.0/docs/guide/setup.md#a-backend-of-your-project), ADR-0027, #160, #174).
- On Oracle, `prefetch_related()` and `afetch()` load the objects of a foreign key also for more than 1000 different keys, in one statement. Django 6.1 fails there from Oracle 23.4 on (#157, #165).
- `discard()` on the connection of a driver (`AsyncDbConnection`) closes it, also under a statement of another task. A driver of your own, or a fake of one, needs it for `rolled_back()` (#158).

### Fixed
- When Oracle is the project's `default` database, where an empty string is NULL, a filter such as `name=""` of a declared query does what `filter()` does: `IS NULL`, with the same rows. Where the same rows cannot be guaranteed it raises `ValueError` for `""`, for example for a negated filter in a query with annotations, or for a filter on a relation that may be missing beside annotations, expressions, an XOR or `select_for_update()`. Nothing changes for other projects (#157, #163).
- `SELECT ... FROM DUAL` on Django's own connection inside an open `async_atomic` block no longer gives a `TransactionEscapeWarning`. On MySQL and MariaDB it gives none either. Only the bare word is passed over: a real table of that name still gives the warning when the statement quotes it, as Django's ORM does. On PostgreSQL, which has no DUAL, a table of that name still gives the warning. A table below DUAL, or beside it in the usual forms (`FROM DUAL, t`, `FROM DUAL JOIN t`), still gives the warning (#157, #165).
- MySQL and MariaDB: when the start of a pool with a `min_size` above 1 fails or is cancelled, the connections that it had opened are closed. They stayed open until Python collected them (#160, #174).
- A first query or a `setup()` that is cancelled in the moment in which its pool has just opened closes that pool. It stayed open, and `close()` did not know of it (#158).

### Changed
- The extra `postgresql` names `psycopg-pool>=3.3`. An installation with an earlier pool gets a newer one (#160, #174).
- `asyncopation.asgi.get_asgi_application()`: a session class that overrides `modified`, `accessed` or `is_empty()`, or how attributes are read, has its response processed in the thread of the request, because that code may block (#159, #171).
- `close()` can take a few seconds more than its `timeout` when it ends the start of a pool: it waits until the connections of that pool are closed (#160, #174).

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
