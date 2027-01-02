# Setup

## Install

```bash
pip install "django-asyncopation[postgresql]"   # psycopg 3 and psycopg_pool 3.3+
pip install "django-asyncopation[mysql]"        # asyncmy, for MySQL and MariaDB
pip install "django-asyncopation[oracle]"       # python-oracledb 26.2
```

psycopg needs the PostgreSQL client library (libpq) on the machine; `pip install "psycopg[binary]"` brings its own.
The PostgreSQL extra needs `psycopg-pool>=3.3`, the first release that accepts an async password function.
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
Django's paths. Whoever reads `settings.MIDDLEWARE` gets what you wrote there. When other handlers load in the same moment, ten times in a row, Django's middlewares run in a thread, and a
`RuntimeWarning` says so.

Scripts and tests call `await asyncopation.setup()` and `await asyncopation.close(timeout=10)`
themselves. Using a database before `setup()` (the query path, e.g. `alist()`) opens its pool once, lazily, with a logged
warning that recommends the lifespan wrapper. `setup()` opens every database whose engine is
supported (`django.db.backends.postgresql`, `django.db.backends.mysql`, which covers MySQL and MariaDB, and `django.db.backends.oracle`, or a project backend whose canonical engine is named by `ASYNCOPATION["engine"]`) and skips the others.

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
pool settings of their own ([MySQL](mysql.md), [Oracle](oracle.md)). Every database also accepts
the password function and the engine key described below in `DATABASES[alias]["ASYNCOPATION"]`.

**Count both sides.** Synchronous code (the admin, sync views, `sync_to_async`, Django's own `a*` methods) uses
Django's connections next to Asyncopation's pool. With `OPTIONS["pool"]` set, Django pools its connections too, with the same numbers
(and requires `CONN_MAX_AGE` to be 0). The server must accept, per worker process and database, `max_size` for Asyncopation and what Django opens: again `max_size` with
a pool, or a connection per thread without one.

**Choose `max_size`** from the queries that run at the same time in one process: requests in progress,
times the queries each runs with `gather()`. A query that finds no free connection waits for `timeout`
seconds, then raises `OperationalError`. An `aiterator()` loop and an `async_atomic` block keep their
connection for their whole duration. [`pool_stats()`](observing.md#pool-numbers) shows how many connections are in use and how many queries wait for one.

**`CONN_HEALTH_CHECKS`** checks a connection each time the pool lends it, on every database. That is one more round trip for every query outside a
transaction; Django checks once per request.

Behind PgBouncer, ProxySQL or another pooler, see [connection proxies](proxies.md).

## Passwords from a function

When the password changes while the process runs, for example an AWS IAM authentication token for
RDS or Aurora, give `ASYNCOPATION["password"]` an async function:

```python
# settings.py
from myproject.passwords import password_for

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST ... as before
        "ASYNCOPATION": {
            "password": password_for,
        },
    }
}
```

```python
# myproject/passwords.py
async def password_for(alias: str) -> str: ...
```

Asyncopation awaits `password_for(alias)` for every connection it tries to open: the first
connection of `setup()`, every connection a pool opens at startup, when it grows and after a
connection was replaced, and the connection of `kill_on_cancel` on MySQL and MariaDB. The function
receives the alias, so one function can serve several databases, and returns a `str`.

`PASSWORD` in `DATABASES` stays Django's: migrations, the admin and synchronous views use it, or the
backend of your project described in [a backend of your project](#a-backend-of-your-project). For
Asyncopation's connections the function wins over `PASSWORD` and over a password in `OPTIONS`.

Only async functions are accepted: an `async def`, or an object whose `__call__` is one, which suits
a token cache. A synchronous function would block the event loop, because `boto3`'s credentials
refresh can make an HTTP request; call `boto3` with `await asyncio.to_thread(...)`. A synchronous
function only marked with `inspect.markcoroutinefunction` is refused too, since its body still runs
inline. A dotted path is not accepted: import the function in `settings.py`.
Its module must not import models, and the function must not query the database whose password it
returns (that query would open a connection and call the function again). Calls can overlap, so a
cache needs an `asyncio.Lock`; a worker calls the function on PostgreSQL's pool and on the
MySQL/MariaDB `kill_on_cancel` connection, so it must not rely on context variables.

Every call is limited by `timeout` of the pool (30 seconds by default), including the first
connection. A call that is still running when the timeout expires ends with a `TimeoutError` naming
the function, the alias and the limit. The first connection of PostgreSQL, MySQL and MariaDB raises
that `TimeoutError` directly; elsewhere it is the cause of the timeout `OperationalError` (on
PostgreSQL, as the cause of `psycopg_pool.PoolTimeout`, which is the cause of its `OperationalError`).
Oracle has one deadline for opening all its initial connections, so its first hanging connection
also raises the `OperationalError`. `setup()` raises an error the function raises at once for the
first connection; a later initial connection of `min_size` that fails does so at once on MySQL,
MariaDB and Oracle, and after the pool's 30-second startup wait on PostgreSQL. On MySQL, MariaDB and
Oracle the function's error reaches the caller when it happens, as the same error object: an
`OSError`, a `TimeoutError` or an error of the database library is not translated and is not a lost
connection. A `CancelledError` the function raises while the task itself was not cancelled is raised
as an `OperationalError` with the `CancelledError` as its cause (on a PostgreSQL pool startup or
borrow, as the cause of the `PoolTimeout`), so it does not cancel the caller. The other way round, a
function that catches a cancellation and returns a password does not undo it: the call has timed out,
or its caller is cancelled, all the same. Closing a pool cancels the calls under way.
For `kill_on_cancel` an attempt has 5 seconds, the call included; when it fails, that is only logged.
The error stored for PostgreSQL is cleared by the next success and by `close()`. On MySQL and MariaDB the
login limit `OPTIONS["connect_timeout"]` of `setup()` and of the first query does not count the function's
time ([MySQL](mysql.md#driver-and-options)); the pool `timeout` above does.

On MySQL and MariaDB the returned password must fit in `latin1`: any other text raises a `ValueError`
naming the function and `latin1`, never the value.

The password is not in any `repr()` of a configuration, and Asyncopation logs neither the result nor
the arguments of a connection. A password function's error appears in a log message only by its class
name: Asyncopation itself, a robust `on_commit()` hook, the session store and Django's request,
security, dispatch and task loggers all show only the class. So does the message of a start that fails in `LifespanApp`. A project's own logger that logs the
exception itself is not covered. The filter for these loggers is installed only when a database has a
password function. To cover `django.security.<class>` loggers created after startup,
it wraps the process-wide `logging` record factory and `makeLogRecord`; a project that
replaces either can call `configure()` again before `setup()`.

A refused setting raises `ImproperlyConfigured`: a synchronous function, a dotted path, `pool` in
`ASYNCOPATION` on PostgreSQL (the pool stays in `OPTIONS["pool"]`), `OPTIONS["password_creator"]`
beside the function on MySQL and MariaDB, `OPTIONS["access_token"]` beside it on Oracle, and on
Oracle a `NAME` connect string that contains credentials (`user/password@...`, or with `USER` empty
also `user/password` or `host:1521/service`), or an empty `USER`, beside it: put the user in `USER`
and the address in `NAME` (with `USER` set, `host/service`, `host:1521/service` and `//host/service`
are addresses; a URL with `tcp://`, `tcps://` or a leading `//` whose query value contains `@`, such as
`tcps://h/s?ssl_server_cert_dn="CN=a@b"`, is accepted, as is a valid connect descriptor). A result that is not a
`str` raises `TypeError` when the function is called, with the function's name and the result's type
in the message and never its value.

### A token cache

AWS IAM authentication tokens for RDS and Aurora are good for 15 minutes. Cache the token per alias
and renew it a minute early; the lock keeps overlapping calls to one fetch:

```python
# myproject/passwords.py
import asyncio
import time

import boto3
from django.conf import settings


class TokenPassword:
    def __init__(self, region: str, lifetime: float = 14 * 60) -> None:
        self.region = region
        self.lifetime = lifetime
        self.lock = asyncio.Lock()
        self.tokens: dict[str, tuple[str, float]] = {}

    async def __call__(self, alias: str) -> str:
        async with self.lock:
            now = time.monotonic()
            token, expires = self.tokens.get(alias, ("", 0.0))
            if not token or now >= expires:
                db = settings.DATABASES[alias]

                def generate() -> str:
                    client = boto3.client("rds", region_name=self.region)
                    return client.generate_db_auth_token(
                        DBHostname=db["HOST"],
                        Port=int(db["PORT"] or 5432),
                        DBUsername=db["USER"],
                        Region=self.region,
                    )

                token = await asyncio.to_thread(generate)
                self.tokens[alias] = (token, now + self.lifetime)
            return token


tokens = TokenPassword("eu-west-1")
```

```python
# settings.py
from myproject.passwords import tokens

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        # NAME, USER, PASSWORD, HOST, PORT ... as before
        "ASYNCOPATION": {"password": tokens},
    }
}
```

The example uses PostgreSQL's default port 5432 when `PORT` is empty; use 3306 for MySQL and
MariaDB. One `asyncio.Lock` belongs to one event loop: if the process runs pools in more than one
event loop, give each loop its own `TokenPassword`.

On MySQL and MariaDB AWS IAM authentication sends the password as clear text, so set
`OPTIONS["ssl"]` to the RDS certificate bundle as [the MySQL page](mysql.md#driver-and-options)
describes; otherwise the login fails with error 2059. `boto3` is synchronous, so both creating the
client and signing the token run in `asyncio.to_thread()`.

### A backend of your project

Django's own connection does not call the function. To give it a changing password too, subclass
Django's backend, override `get_connection_params()` (or `get_new_connection()` on Oracle to change
its password) and name the subclass in `ENGINE`. Give `ASYNCOPATION["engine"]` the one of Django's
three engines that the subclass extends:

```python
# myproject/db/backend/base.py
from django.db.backends.postgresql.base import DatabaseWrapper


class DatabaseWrapper(DatabaseWrapper):
    def get_connection_params(self):
        params = super().get_connection_params()
        params["password"] = current_password()  # Django's synchronous password source
        return params
```

```python
# settings.py
DATABASES = {
    "default": {
        "ENGINE": "myproject.db.backend",
        "ASYNCOPATION": {
            "engine": "django.db.backends.postgresql",
            "password": password_for,
        },
    }
}
```

`ASYNCOPATION["engine"]` is one of `django.db.backends.postgresql`, `django.db.backends.mysql`
(MySQL and MariaDB) and `django.db.backends.oracle`. Asyncopation never imports the project's
backend and does not check that it is a subclass; the value is trusted. Beside an `ENGINE` that is
one of those three names it must be the same. Without the key another `ENGINE` is unsupported, as
before. The engines of `django.contrib.gis` (`django.contrib.gis.db.backends.postgis`, `.mysql`,
`.oracle` and `.spatialite`) are refused with the key; they need a GIS compile wrapper of their own.

With Django's PostgreSQL pool (`OPTIONS["pool"]`) the backend's `get_connection_params()` runs once
when Django creates the pool, and every connection the pool opens uses that one result: a password
or token it returns does not rotate. With a changing password, leave Django's pool off for that alias
and let Django call `get_connection_params()` for each new connection.

What the backend changes in SQL, in `OPTIONS` or in the connection does not reach Asyncopation's
connections; the compile-only wrappers stay Django's stock ones. A key in `OPTIONS` that only the
backend knows, such as `use_iam_auth` of django-iam-dbauth, still fails in our driver: on MySQL and
Oracle at configuration, on PostgreSQL when the pool opens. A project backend of a few lines that
needs no extra `OPTIONS` key is all that is needed.

### Limits

- A login to RDS with IAM authentication was **not tested against AWS**: the tests use a local
  database server whose password changes and a stand-in for the token source. There is no
  validation against a real RDS instance.
- A package that reads its own keys from `OPTIONS`, such as django-iam-dbauth, cannot be used with
  Asyncopation on the same alias: our drivers reject keys they do not know. Use a backend of your own
  as shown above.
- On PostgreSQL an error of the function appears when the borrow times out (30 seconds by default),
  as a wrong password does today; `setup()` gives the first connection's error at once, and a later
  initial connection's after the pool's 30 seconds.
- The function must not query the database whose password it gives. Oracle's `access_token` (OAuth
  and OCI tokens) and other changing arguments, such as a certificate or a user name, are not
  supported.
- On MySQL and MariaDB asyncmy calls the function under the pool's lock, so a slow function holds up
  every borrow of the alias, also when connections are idle; a cache in the function avoids that. A
  `close()` gives a borrow that waits for the function its `timeout` (10 seconds by default), on every
  database, and then cancels the call: the borrow gets an `OperationalError`, and `close()` raises
  `TimeoutError`.
- `close()` also waits for a function that takes long to clean up after its cancellation: up to 5 seconds on
  PostgreSQL, where the function then finishes on its own without a login. The function must not call
  `uncancel()` on the task that runs it, which is not its own.
