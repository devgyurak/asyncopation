# ADR-0027: Database passwords from a function

- Status: Accepted
- Date: 2026-12-29
- Deciders: maintainer (@devgyurak), 2026-12-29: all decisions as recommended, with Decision 11 as an addition
- Architect review: APPROVE WITH CHANGES (2026-12-29) for Decisions 1 to 10; the required changes are in this text. Decision 11 was added after that review: its details are to be reviewed before it is implemented
- Amends: [ADR-0001](0001-connection-ownership.md) Decision 8 (further keys of `ASYNCOPATION`, which PostgreSQL takes too),
  [ADR-0003](0003-driver-contract.md) Decision 4 (an error of the project's function is not translated; the cause of a `PoolTimeout`), and
  [ADR-0024](0024-oracle-driver.md) Decision 6 (further keys for Oracle)

## Context
Issue #160. The password is read once from `DATABASES`. A token of AWS IAM authentication for RDS and Aurora opens connections for 15 minutes, and a pool opens
connections later: when it grows, after a lost connection, and after `max_idle` or `max_lifetime`. Those logins fail once the token has expired.

What the installed libraries do (read, and run on PostgreSQL 17 and MariaDB 11.8 on 2026-12-29):

| | psycopg_pool 3.3 | asyncmy | python-oracledb 26.2 |
|---|---|---|---|
| a password for each connection | `kwargs` may be a function, also an async one | `password_creator`, whose result is awaited when it is awaitable | none for a password (`access_token` may be a function, called synchronously). Our own pool opens the connections |
| who calls it | a worker task of the pool | the borrower | the borrower |
| the function raises after the pool was opened | the pool logs a warning and tries again; the borrower gets `PoolTimeout` after its `timeout`, with neither cause nor context | the borrower gets the error, but any `OSError`, also a `TimeoutError`, as `OperationalError(2003)` | the borrower gets the error |

Connections are opened in five places: the pools of the three drivers, the first connection of PostgreSQL and of MySQL (the probe), and the connection of `kill_on_cancel`. `OPTIONS` is shared with Django's
backends, and mysqlclient refuses a key that it does not know. `boto3` is synchronous: `generate_db_auth_token()` signs without I/O, but may first fetch new credentials over HTTP.

Django has no such setting (ticket #36169, closed as wontfix). It reads `PASSWORD` in `get_connection_params()`, for every new connection, so projects subclass its backend, override that method and name the subclass in
`ENGINE`. (With Django's own `OPTIONS["pool"]` the method runs once for the pool.) Asyncopation takes an alias only when `ENGINE` is exactly one of Django's three names, so today such a project cannot use it for that database.

## Options
### Option A - an async function in `DATABASES[alias]["ASYNCOPATION"]["password"]`
- \+ One setting and one meaning for all databases. Django ignores the key.
- \- PostgreSQL refuses `ASYNCOPATION` today, because its pool is in `OPTIONS["pool"]`. It has to take the new keys.

### Option B - what each library has
`OPTIONS["password_creator"]` on MySQL, a function in `OPTIONS` on PostgreSQL.
- \+ Little code.
- \- Django's own backend fails with these keys, so the project cannot share its `DATABASES`. Oracle has nothing to pass on.

### Option C - the project replaces the password and calls `configure()` and `setup()` again
- \+ No new API.
- \- The project needs a timer, and closing the pool interrupts requests.

## Decision
**Option A.**

1. **The setting.** `DATABASES[alias]["ASYNCOPATION"]["password"]` is an async function: an `async def`, or an object whose `__call__` is one, which suits a cache of tokens. A dotted path is not accepted, because guard A101
   forbids imports by name in `src/`. The settings import the function, so its module must not import models. On PostgreSQL `ASYNCOPATION` takes `password` and `engine` only; the error for `pool` names `OPTIONS["pool"]`.
2. **The call.** `password = await function(alias)`, once for every connection that we try to open: pool, first connection and `kill_on_cancel`. It returns `str`. With the alias, one function can serve several
   databases and read host, port and user from `settings.DATABASES[alias]`. Calls can overlap, so a cache needs a lock. On PostgreSQL a worker of the pool calls it, so it must not rely on context variables.
3. **Only async functions.** A synchronous one is refused with `ImproperlyConfigured`: it would block the event loop when it does I/O, which with `boto3` is hidden in the refresh of the credentials, and `src/` starts no
   threads (non-negotiable 1). The guide shows `await asyncio.to_thread(...)` in the function of the project.
4. **No cache of ours.** How long a password is good is known to the project only. The guide shows a cache for tokens.
5. **Errors.** One vendor-neutral module, `drivers/passwords.py`, calls the function, checks the type of the result (`TypeError` with the name of the function and the type, never the value) and carries an error in a private
   exception that the libraries do not translate. The drivers take it out, so `setup()`, and a query on MySQL, MariaDB and Oracle, raise the error of the function itself.
   On PostgreSQL the pool tries again until the `timeout` of the borrow. The `OperationalError` then has the `PoolTimeout` as its cause, as ADR-0003 says, and that has the last error of the function as its own. The stored
   error goes with the next success and with `close()`, and keeps no frames. `setup()` gives the error at once for the first connection, and after the 30 seconds of the pool for a later one of `min_size`.
6. **Time.** Every call is limited by the `timeout` of a borrow, also the one for the first connection. Without that a function that hangs stops the PostgreSQL pool from growing for good. `kill_on_cancel` includes the call in
   its 5 seconds and only logs an error.
7. **`PASSWORD` stays Django's.** Django's own connection does not call the function: migrations, the admin and synchronous views use `PASSWORD`, or the backend of the project (Decision 11). The function wins over `PASSWORD`
   and over a password in `OPTIONS` for our connections. `OPTIONS["password_creator"]` on MySQL and `OPTIONS["access_token"]` on Oracle are refused beside it.
8. **The function must not query the database whose password it gives.** That query would need a connection and call it again. We do not detect it; the guide says so.
9. **Secrets.** `PostgresConfig`, `MySQLConfig` and `AliasConfig` do not show the password in their `repr()`. The last two do today; this is repaired here. We log neither the result nor the arguments of a connection.
10. **Dependency.** The extra `postgresql` names `psycopg-pool>=3.3`, the first version that takes a function. `psycopg[pool]>=3.3` does not limit it. No new package.
11. **A backend of the project beside ours.** `DATABASES[alias]["ASYNCOPATION"]["engine"]` names the one of Django's three engines that `ENGINE` is a subclass of, and Asyncopation treats the alias as that one:
    - `ENGINE` stays the project's; Django uses it for its own connections. We never import it, and do not check that it is a subclass.
    - The value is one of the three names. Beside an `ENGINE` that is one of them it must be the same. Without the key another `ENGINE` is not supported, as today.
    - The engines of `django.contrib.gis` stay refused with it: they need a compile wrapper of their own.
    - What the backend changes in SQL, in `OPTIONS` or in the connection does not reach our connections. A key in `OPTIONS` that only the backend knows, such as `use_iam_auth` of django-iam-dbauth, still fails in our driver. The guide shows a
      backend of a few lines that needs none.

## Consequences
- \+ Tokens work for as long as the process runs, on every database, with one setting, and Django's own connections can have them too.
- \- For Django's connections the project writes, or installs, a backend. A package that reads its own keys from `OPTIONS` does not work with ours on the same alias.
- \- On PostgreSQL an error of the function takes the `timeout` of the borrow (30 seconds by default) to appear, as a wrong password does today. The pause between the attempts doubles, so the pool can recover later than the token service.
- \- On MySQL and MariaDB the function runs under the lock of asyncmy's pool: a slow one holds up every borrow of the alias, also when connections are idle. A cache in the function avoids that.
- Not included: OAuth and OCI tokens of Oracle (`access_token`), and other changing arguments, such as a certificate or a user name.

## Validation
- On every database: a login whose password changes while the pool is open (it is changed on the server, then the pool grows); the function is called once for each attempt, with the alias.
- The first connection and the one of `kill_on_cancel` use it.
- An error at `setup()` and one when the pool grows, among them an `OSError`, a `TimeoutError` and an error class of the database library: the same object arrives, and on PostgreSQL as the cause of the `PoolTimeout`. Such an error is
  no lost connection for `is_disconnect()`. No old cause after a later success or after `close()`.
- A function that hangs: the borrow ends in time, and the pool grows again once the function works. A cancel while it runs leaves no connection and no turn behind.
- Refused: a synchronous function, a dotted path, a result that is not a `str`, `pool` in `ASYNCOPATION` on PostgreSQL, `password_creator` or `access_token` beside it.
- The password is in no `repr()` of a configuration and in no log record at DEBUG.
- A subclass of Django's backend in `ENGINE`, with a wrong `PASSWORD` in the settings: Django's connection and ours both log in; reads match (differential); the guard of ADR-0016, `rolled_back()` and `RollbackTestCase` work.
  Refused: an unknown `engine`, one that contradicts `ENGINE`, and an engine of `django.contrib.gis`.
- By hand, once: a login to RDS with IAM authentication. Without access to AWS the guide says that this was not tested.
