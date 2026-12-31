# Oracle

> **One driver, two sets of connections.** Django and Asyncopation both use python-oracledb, from the same `DATABASES` entry. Asyncopation
> uses its asyncio connections, which work in **Thin mode** only: a process that calls `oracledb.init_oracle_client()` cannot use Asyncopation
> on Oracle.

## Install and versions

```bash
pip install "django-asyncopation[oracle]"
```

- **python-oracledb 26.2.** Another minor version is refused, because what a cancelled statement leaves behind differs between versions.
- **Oracle 19c or later**, as for Django 6.1. The tests run on 23 for every change and on 21 every night. 19c is not tested.
- **No Thick mode.** If your settings call `init_oracle_client()`, or you have the wrong version of python-oracledb, `setup()` skips the Oracle
  database with a warning and a query on it raises `ImproperlyConfigured`. Call it in the settings and
  nowhere later: in `asgi.py` after `get_asgi_application()`, or in an `AppConfig.ready()` that runs after Asyncopation's, `setup()` fails, and with it the start for every database. After Asyncopation has
  connected, python-oracledb refuses Thick mode.
- **Encryption:** Thin mode has no native network encryption. Use TLS.

To leave an Oracle database to Django alone, give `setup()` only the aliases that Asyncopation shall open, in [your own lifespan handler](setup.md#configure): `await asyncopation.setup(["default"])`.
Leave out the Oracle database and every other that only Django uses, such as SQLite: `setup()` raises for one that it cannot open. An Oracle database that is named there has to be usable: the version, the mode and the options are then errors, not a reason to skip it.

## Options

`ENGINE` stays `django.db.backends.oracle`, or a project backend that subclasses it with
`ASYNCOPATION["engine"]` naming the canonical engine ([a backend of your project](setup.md#a-backend-of-your-project)).
`OPTIONS` are shared with Django. An option that python-oracledb does not know is refused,
and so are options that fetch a token with code of their own, `params`, `pool_alias`, `conn_class`, the callbacks (`on_connect_callback` and others)
and `"use_returning_into": False`. A refused option works like Thick mode: a warning, `setup()` skips the database, and a query on it raises `ImproperlyConfigured`.

The pool has a setting of its own, because `OPTIONS["pool"]` is for Django's connections:

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.oracle",
        "NAME": "db.example.com:1521/service",
        # USER, PASSWORD ... as before
        "ASYNCOPATION": {
            "pool": {
                "min_size": 1,
                "max_size": 10,
                "timeout": 30.0,
                "max_waiting": 0,
                "max_idle": 3600,
            },
        },
    }
}
```

These are the defaults. The options mean the same as [on MySQL](mysql.md#driver-and-options), and so does `CONN_HEALTH_CHECKS`: a ping for every
query outside a transaction.

`ASYNCOPATION["password"]` takes an [async password function](setup.md#passwords-from-a-function) called for every connection the driver opens,
including the first connection of `open()`. It wins over `PASSWORD` and over `OPTIONS["password"]`; `OPTIONS["access_token"]` is refused beside it, and so is a `NAME` connect string that
contains credentials such as `user/password@host:1521/service`. With `USER` empty, python-oracledb would also read a name with a slash (`user/password`, `host:1521/service`) as credentials, so set
`USER` and put the address in `NAME` (`host/service`, `host:1521/service` and `//host/service` work with `USER` set; a URL with `tcp://`, `tcps://` or a leading `//` whose query value contains `@`, such as `tcps://h/s?ssl_server_cert_dn="CN=a@b"`, and a valid connect descriptor are accepted; a URL of another scheme, such as `config-file://` or `ldap://`, is refused beside the function). OAuth or OCI access tokens are not supported in its place.

**Host names:** python-oracledb looks the host name up with a blocking call each time it opens a connection, and the event loop stands still for
that long. An IP address or a resolver on the same machine avoids it. With TLS the certificate has to match what you write. If `NAME` is an
alias of `tnsnames.ora`, that file is looked at each time too, also with a blocking call.

## Cancelled statements

A task is cancelled by a timeout, a failed `TaskGroup`, or Django's ASGI handler when the client disconnects. The driver asks the server to
stop the statement and waits at most 0.5 s for the answer.

- **A computing query** stops within milliseconds, and the connection is kept.
- **A wait for a row lock or a sleep** does not stop. The connection is closed after the 0.5 s and the **server goes on** until the wait
  ends. Outside a transaction a cancelled write that waited for a lock **is still written** then.
- **Inside a transaction** the connection is always closed. The server rolls the transaction back, at the latest when the wait ends, and keeps its
  locks until then. If the COMMIT itself was cancelled, it may have been committed.
- The server can have more sessions than `max_size` for a while. Leave room in `SESSIONS_PER_USER` and `processes`. After many
  cancels in a short time the listener can refuse new connections for up to a minute (`ORA-12516`, `DPY-6000` or `DPY-6005`).
- Above about 0.15 s per round trip to the server, every cancel costs the connection.
- In rare cases asyncio logs an error from `data_received()` of python-oracledb at a cancel. That connection is closed and not used again.

## What is different on Oracle

Results are Django's, with Oracle's own rules. Most of this list is true for Django too; the last part is not.

**An empty string is NULL.** When Oracle is the `default` database, `filter(name="")` finds the rows where `name` is NULL, and a
[declared query](reading.md#queries-that-run-often-declare) with the filter `name=""` does the same. Where the right rows cannot be guaranteed, the declared query raises `ValueError` instead, for example for:

- a negated filter in a query with annotations;
- a filter on a relation that may be missing, in a query with annotations, expressions, an XOR, `select_for_update()` and the like.

**Not available**, in Django either: `ignore_conflicts` and `update_conflicts`, `explain()`, `select_for_update()` with a slice, and `contains` of a
`JSONField`. `abulk_create()` leaves the primary keys of the objects unset.

**Foreign keys are checked at the COMMIT.** A wrong one raises no error in the block but at its end.

**Long texts.** A text of more than 32,767 bytes fails with `ORA-01461` in `abulk_create()` and `abulk_update()`, and in `asave()` and `acreate()` of a model
with a primary key of its own, such as a `UUIDField`. With an automatic key, and in `aupdate()`, it is stored.

**More than 1000 rows with a composite key** need `batch_size=1000` in `abulk_update()`, from Oracle 23.4 on.

**A lost connection** usually raises `DatabaseError`; the other databases give `OperationalError`. A further statement on that connection can raise
`InterfaceError`.

### Different from Django

- **When a COMMIT fails**, Django can let an error of python-oracledb out, which `except django.db.DatabaseError` does not catch. Asyncopation always
  raises an error of `django.db`, which `except django.db.Error` catches; the original one is its `__cause__`. Django also keeps the `on_commit()` hooks of the failed block, and its next
  COMMIT on that connection runs them, unless a rollback or a close comes first. Asyncopation drops them with the block.
- **LOB values** come with their row. Where Django gives an `oracledb.LOB` to read, as for a column of `raw()` that belongs to no field, you get `str` or
  `bytes`. An empty LOB that is not NULL is `None` in such a column and in a `JSONField`. On Oracle 21 a query with `JSONObject()`
  gives its values, where Django 6.1 can fail with `ORA-24826`.
- **`prefetch_related()` of a foreign key** works with more than 1000 different keys. Django 6.1 fails there from Oracle 23.4 on.

[ADR-0024](../adr/0024-oracle-driver.md) has the reasons and the measurements.
