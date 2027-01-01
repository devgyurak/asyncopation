# MySQL and MariaDB

> **Decide on `kill_on_cancel` first.** It is off by default. When a client disconnects while its request waits for a lock, the
> request is cancelled but the statement stays at the server, for up to 50 seconds (`innodb_lock_wait_timeout`), together with
> its session. With `"ASYNCOPATION": {"kill_on_cancel": True}` Asyncopation ends that session at once, over one more
> connection per process; leave it off behind a proxy. [Cancelled statements](#cancelled-statements) explains both.

## What is installed and which driver runs what

| Code | Driver | Connections |
|---|---|---|
| `aq()`, `aobjects`, `asave()`, `async_atomic`, ... | asyncmy | Asyncopation's pool |
| `Model.objects`, `migrate`, the admin, sync views, Django's own `a*` methods | mysqlclient | Django's, one per thread |

- **mysqlclient stays installed**, in production too. With `ENGINE = "django.db.backends.mysql"` Django
  loads it at startup, before any query, because defining models loads the backend. Asyncopation itself never imports it.
- There is **one settings module and one `DATABASES` entry** for both. Do not look for an `ENGINE` of Asyncopation:
  there is none, and an image without mysqlclient is not supported
  ([ADR-0008](../adr/0008-compile-only-wrapper-reachability.md)).
- **Two sets of connections** reach the server. Per worker process and database, plan for the pool's `max_size`,
  the connection of `kill_on_cancel` if you use it, and one for every thread that runs Django's synchronous ORM
  (`CONN_MAX_AGE` decides how long it lives). A process that only serves async views with Asyncopation
  opens few of the latter. What usually does are Django's sessions and authentication;
  [our session engine](sessions.md) and [our backend](authentication.md) leave few of them.
- A cancelled statement can leave its session on the server for a while, so leave room in
  `max_connections` ([below](#cancelled-statements)).

## Driver and options

`ENGINE` is `django.db.backends.mysql` for both servers, or a project backend that subclasses it with
`ASYNCOPATION["engine"]` naming the canonical engine ([a backend of your project](setup.md#a-backend-of-your-project)).
`pip install "django-asyncopation[mysql]"` installs asyncmy and `cryptography`, which MySQL 8's default
`caching_sha2_password` login needs.

`OPTIONS` are shared with mysqlclient and checked against `asyncmy.connect`: a key that only mysqlclient knows
raises `ImproperlyConfigured`, and so does a true `binary_prefix`, which asyncmy accepts but ignores. Values
decode as they do with mysqlclient (`TIME` as `datetime.time`, zero dates as `None`).

**Login timeouts.** `OPTIONS["connect_timeout"]` (seconds, 10 by default) limits each connection that `setup()`
opens - the first probe connection and each of the `min_size` connections, one at a time - and the open that the
first query of a process without `setup()` triggers. It covers the TCP connection and TLS handshake, the server's
greeting, the login, asyncmy's session queries (`sql_mode`, `init_command`, autocommit) and the probe's
`mysql_server_data` query. The outer deadline adds 50 ms so asyncmy's own TCP/TLS timeout can fire first, raising
`django.db.OperationalError` number 2003 (`Can't connect to MySQL server ...`); otherwise a stalled greeting, login
or query raises `django.db.OperationalError` number 2013 with a `Lost connection to MySQL server ...` message (on
a server that accepts TCP and never answers, Django's connection raises the same class and number for the initial
packet; Django has no limit for later stalls). A TLS handshake that
stalls can give either number. `True` and `False` as the value raise `ValueError`. The time of an `ASYNCOPATION["password"]` function is not counted; the pool's
`timeout` limits it (an `OPTIONS["password_creator"]` call is counted). Unlike Django's `connect_timeout`, the
limit also covers `init_command` and the probe query: a slow `init_command` longer than it now fails where Django
waits for it. Queries after `setup()` are not limited by `connect_timeout`; use server-side limits
(`max_statement_time`, `max_execution_time`, lock timeouts) or `OPTIONS["read_timeout"]`, which limits every answer
of the server. Connections that a pool opens later (when it grows or replaces one) are limited by the pool's
`timeout`; of `connect_timeout` only asyncmy's own limits for the TCP connection and the TLS handshake remain. A login of `setup()` (or of the first query of a process without `setup()`)
that fails or is cancelled aborts its transport at once, also after TLS is established. asyncmy closes a failed
or cancelled connection that a pool opens later gracefully, so over TLS a silent server can keep it until the
shutdown timeout (30 seconds).

**TLS:** asyncmy uses TLS only if `OPTIONS` has `ssl`; mysqlclient uses it whenever the server offers it. Between hosts, set
`"OPTIONS": {"ssl": {"ca": "/path/to/ca.pem"}}`, which both drivers accept. asyncmy then verifies the certificate and the host
name. This does not work with the certificate that MySQL generates for itself: Python 3.13 and later refuse it even with its
`ca.pem`. For such a server `{"ssl": {"verify_mode": False}}` encrypts without verifying, or give the server a proper
certificate. Without a verified certificate, someone who can change the traffic between the application and the server can
learn the password and read the data.

**A login that sends the password as clear text**, such as AWS IAM authentication for RDS and Aurora and some LDAP or PAM
logins, needs `ssl` with the certificate and the host name verified: for RDS, set `ca` to the certificate bundle of AWS. A Unix socket needs no `ssl`.
Otherwise it fails with error 2059.

**Another charset** than the default `utf8mb4` belongs in `OPTIONS["charset"]`. **Never use `SET NAMES` for it**, not in
`init_command` either: values are escaped for the charset the driver knows, and with another one such as `gbk` on the server,
a value can run as SQL.

Asyncopation's own settings have a separate key, because Django passes every `OPTIONS` key to `MySQLdb.connect`:

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        # NAME, USER, PASSWORD, HOST ... as before
        "ASYNCOPATION": {
            "pool": {
                "min_size": 1,
                "max_size": 10,
                "timeout": 30.0,
                "max_waiting": 0,
                "max_idle": 3600,
            },
            "kill_on_cancel": False,
        },
    }
}
```

| Pool option | |
|---|---|
| `min_size`, `max_size` | connections kept open, and the most there can be |
| `timeout` | seconds a query waits for a connection before it raises `OperationalError` |
| `max_waiting` | how many may wait at once; 0 is no limit |
| `max_idle` | seconds a connection may stay idle before it is replaced; not a total lifetime like PostgreSQL's `max_lifetime` |

These are the defaults. With `CONN_HEALTH_CHECKS` a connection is pinged each time the pool lends it, so every query outside a
transaction makes one more round trip; Django pings once per request.

`ASYNCOPATION["password"]` takes an [async password function](setup.md#passwords-from-a-function) for every connection of the pool, the first
connection and `kill_on_cancel`. It wins over `PASSWORD` and `OPTIONS["password"]`; `OPTIONS["password_creator"]` is refused beside it.
MySQL and MariaDB encode passwords as `latin1`, so the function must return text that fits in `latin1`; another result raises `ValueError` naming the function and `latin1`, never the value.
asyncmy calls the function under the pool's lock, so a slow function holds up every borrow of the alias, even when connections are idle; a
cache in the function avoids that. With a password function, a login that sends the password as clear text (AWS IAM authentication) still needs
`OPTIONS["ssl"]` that verifies the server and its host name, as described above. On a PostgreSQL alias `ASYNCOPATION` takes only `password`
and `engine`; its pool stays in `OPTIONS["pool"]`.

## Cancelled statements

A task is cancelled by a timeout, a failed `TaskGroup`, or Django's ASGI handler when the client disconnects. asyncmy then
closes the connection, which costs a reconnect, and **the server goes on with the statement**. It notices the closed connection
when it next writes to it, so a write or a wait for a row lock runs to its end:

- A **row-lock wait** lasts until the lock is granted or `innodb_lock_wait_timeout` (50 s by default) expires. On MySQL a
  metadata-lock wait lasts until `lock_wait_timeout`; MariaDB notices within about 1 s. Locks the
  transaction took stay held until then.
- **`SLEEP()`** returns within about 5 s and `GET_LOCK()` within about 1 s, but the statement goes on: a `SLEEP()` per row
  still runs for every remaining row (measured on MySQL 8.4 and MariaDB 11.8).
- A cancelled write **outside a transaction may still commit**.
- The session stays until the statement ends, so the server can have more connections than `max_size`.

**To bound such statements**, set a limit on the server in `OPTIONS["init_command"]`. MariaDB's `max_statement_time`
(seconds: `SET SESSION max_statement_time = 30`) applies to every statement. MySQL's `max_execution_time` (milliseconds)
applies to `SELECT` only, so bound writes through their lock waits
(`SET SESSION innodb_lock_wait_timeout = 10, lock_wait_timeout = 10`).

**To stop them**, set `"kill_on_cancel": True`. When a cancelled statement, a dropped stream or a stream that was not read
to its end in time closes a connection, the driver ends its server session with `KILL CONNECTION`. One background task
sends it over one connection of its own next to the pool; inside `async_atomic` it is sent when the outermost block
is left.

- The locks are free once the server has rolled the transaction back. A cancelled write commits only if it finished
  before that.
- A KILL that was not sent is a WARNING on the logger `asyncopation.drivers.mysql`.
- **Leave it off behind a proxy or a load balancer.** The driver compares the server's identity first and turns the option off when
  it notices a proxy, but it cannot notice every one.
- The database user needs no extra rights. Do not give it `CONNECTION_ADMIN` or `SUPER`: it could then end sessions
  of other users.

**Room in `max_connections`:** `max_size` per process and alias, plus the cancels per second times the seconds a cancelled
statement goes on (up to the lock-wait timeout). With `kill_on_cancel`: plus one, plus the cancels per second
times the time of the KILL and the rollback, usually under a second and longer for large writes
([ADR-0003](../adr/0003-driver-contract.md) has measurements).

## Streams that end early

`async for` over `aiterator()` reads from the server while you loop. MySQL's protocol has to read a result to its end before the connection
can run anything else, so leaving the loop early costs something. In short: **bound the query (slicing, `LIMIT`)
when a loop may stop early, and close a generator that holds a stream in the task that iterates it**
(`async with contextlib.aclosing(gen()) as rows:`).

| How the loop ends | Outside a transaction | Inside a transaction |
|---|---|---|
| `break` | the rest is read for at most 5 s, then the connection is replaced | the rest is read, without a time limit |
| an error in the loop body | the connection is replaced at once | the rest is read, without a time limit |
| the loop is cancelled | the connection is replaced at once | the same, so the transaction is lost |

- Reading a large rest takes as long as it takes, and is logged once as a WARNING on `asyncopation.drivers.mysql` after 5 s.
- **The outermost block rolls back** with a stream still open: the ROLLBACK closes the connection instead of reading the
  rest. The server rolls back when it notices, and the next query opens a new connection.
- **After an error in the loop body** the transaction is lost if the server ends the reading with an error other than its
  statement time limit or `KILL QUERY`, such as a deadlock or a lock wait timeout. The loop's error gets a
  note, and the next statement of the block raises `TransactionManagementError`.
- **While the task is being cancelled** a stream that is closed inside a transaction is read for at most 5 s, then the
  transaction is lost (`OperationalError`). That includes cleanup code in `except asyncio.CancelledError:` or `finally`, and
  a task that swallowed a cancellation without `Task.uncancel()`. So when `asyncio.timeout` cuts a nested block and the outer block goes on, a rest
  that takes longer than 5 s to read loses the outer transaction. PostgreSQL closes its cursor at
  once, and the outer block commits.
- **A generator you leave without closing it** is closed later by the event loop, in another task. The outermost ROLLBACK does not
  wait for that. A COMMIT or a savepoint does: at most 5 s when the task is being cancelled, then
  `TransactionManagementError`; a cancellation during the wait rolls back at once.
- A **slow consumer** can lose its connection to the server's `net_write_timeout`.

With **`DISABLE_SERVER_SIDE_CURSORS`** the result is read when the query runs, so a single query leaves nothing to read. A `CALL` still
reads its further results at the close; a ROLLBACK closes the stream first, and it, a COMMIT and a savepoint wait
for a stream another task is closing, without a time limit.

## Session state

State you set yourself stays on the pooled connection when it is returned: a `LOCK TABLES` without
`UNLOCK TABLES`, a `SET SESSION`. The driver does not track it. Put settings every connection needs into
`OPTIONS["init_command"]`.
