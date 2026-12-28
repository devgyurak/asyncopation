# Setup

## Install

```bash
pip install "django-asyncopation[postgresql]"   # psycopg 3 and psycopg_pool
pip install "django-asyncopation[mysql]"        # asyncmy, for MySQL and MariaDB
pip install "django-asyncopation[oracle]"       # python-oracledb 26.2
```

psycopg needs the PostgreSQL client library (libpq) on the machine; `pip install "psycopg[binary]"` brings its own.
On MySQL and MariaDB Django needs `mysqlclient` as before, see [MySQL and MariaDB](mysql.md). [Oracle](oracle.md) has a page of its own too.

Requirements: Python 3.12+, Django 6.1 (6.1.4 or later), asgiref 3.13+, an ASGI server that sends lifespan events (uvicorn,
hypercorn, granian) or [django-bolt](api-frameworks.md#django-bolt). The `ENGINE` in `DATABASES` stays Django's own.

Use such a server in development too: `uvicorn mysite.asgi:application --reload`. Django's `manage.py runserver` is WSGI: each
request runs in an event loop of its own, opens a new pool and leaves it behind. Daphne sends no lifespan events: the pools
open on first use, with a warning, and are not closed at shutdown.

## Configure

Add the app, so that `AppConfig.ready()` configures the async drivers from `DATABASES`, and wrap
the ASGI application so that the pools are opened at startup and closed at shutdown
(`LifespanApp` consumes the `lifespan` scope and does not pass it on; Django's ASGI handler cannot
handle it):

```python
# settings.py
INSTALLED_APPS = ["asyncopation", ...]

# asgi.py
from asyncopation.asgi import get_asgi_application
from asyncopation.connection.asgi import LifespanApp

application = LifespanApp(get_asgi_application())
```

`asyncopation.asgi.get_asgi_application()` takes the place of `django.core.asgi.get_asgi_application()`, which works too. Django's
handler starts a thread for every request, to close the connections of the synchronous ORM. This one does so only for a request
that ran synchronous code ([ADR-0018](../adr/0018-asgi-handler.md)), and runs Django's own security, common, CSRF, X-Frame-Options, CSP, session,
authentication and message middlewares on the event loop. `MIDDLEWARE` stays as it is. The thread comes back for a request with

- a synchronous view, a streaming or file response, an uploaded file, or a body larger than `FILE_UPLOAD_MAX_MEMORY_SIZE`;
- a query of Django's ORM, a session that is saved (every one with `SESSION_SAVE_EVERY_REQUEST`) unless it is one of [`asyncopation.sessions.db`](sessions.md) without [parts of your own](sessions.md#when-the-session-is-saved-in-a-thread), a user or a permission that Django's [authentication backend](authentication.md) reads, a login, an outdated hash of a password, a message, or a CSRF check
  (POST, PUT, PATCH, DELETE; every request with `CSRF_USE_SESSIONS`);
- a cache backend with a `close()` of its own, such as Memcached and Redis, once the cache was used; a session engine or message
  storage of your own;
- another middleware that is synchronous or a plain `MiddlewareMixin`, or a receiver of `request_started` or `request_finished`
  of your own or of a package.

With an `asgiref` other than 3.13 and 3.14 every request gets its thread, as under Django, until a release of Asyncopation supports it.

A package that hooks the loading of middlewares, such as a tracing one, sees `asyncopation._django.middleware.…` instead of
Django's paths. Whoever reads `settings.MIDDLEWARE` gets what you wrote there.

Scripts and tests call `await asyncopation.setup()` and `await asyncopation.close(timeout=10)`
themselves. Using a database before `setup()` (the query path, e.g. `alist()`) opens its pool once, lazily, with a logged
warning that recommends the lifespan wrapper. `setup()` opens every database whose engine is
supported (`django.db.backends.postgresql`, `django.db.backends.mysql`, which covers MySQL and MariaDB, and `django.db.backends.oracle`) and skips the others.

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

## Connection pools

Asyncopation keeps one pool per database and event loop, so one per worker process (django-bolt: per worker thread). Every statement outside a
transaction borrows a connection for its own duration; an `async_atomic` block holds one until it ends.

On PostgreSQL the pool is configured where Django has it, `OPTIONS["pool"]`, with the options of
[`psycopg_pool.AsyncConnectionPool`](https://www.psycopg.org/psycopg3/docs/api/pool.html):

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST ... as before
        "OPTIONS": {"pool": {"min_size": 2, "max_size": 20, "timeout": 10}},
    }
}
```

Without it Asyncopation uses `min_size=1` and `max_size=10`. MySQL, MariaDB and Oracle have
a setting of their own ([MySQL](mysql.md), [Oracle](oracle.md)).

**Count both sides.** Synchronous code (the admin, sync views, `sync_to_async`, Django's own `a*` methods) uses
Django's connections next to Asyncopation's pool. With `OPTIONS["pool"]` set, Django pools its connections too, with the same numbers
(and requires `CONN_MAX_AGE` to be 0). The server must accept, per worker process and database, `max_size` for Asyncopation and what Django opens: again `max_size` with
a pool, or a connection per thread without one.

**Choose `max_size`** from the queries that run at the same time in one process: requests in progress,
times the queries each runs with `gather()`. A query that finds no free connection waits for `timeout`
seconds, then raises `OperationalError`. An `aiterator()` loop and an `async_atomic` block keep their
connection for their whole duration.

**`CONN_HEALTH_CHECKS`** checks a connection each time the pool lends it, on every database. That is one more round trip for every query outside a
transaction; Django checks once per request.

Behind PgBouncer, ProxySQL or another pooler, see [connection proxies](proxies.md).
