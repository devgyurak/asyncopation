---
name: test-db
description: Start, stop, reset and troubleshoot the docker-compose test databases (PostgreSQL 17, MySQL 8.4, MariaDB 11.8, Oracle 23) and the PgBouncer and ProxySQL proxy services, and select the backend or proxy for tests. Use when tests cannot connect or a backend- or proxy-specific run is needed.
---
# Test databases

| Backend | Service | Host port | `ASYNCOPATION_DB` |
|---|---|---|---|
| PostgreSQL 17 | `postgres` | 25432 | `postgresql` (default) |
| MySQL 8.4 | `mysql` | 23306 | `mysql` |
| MariaDB 11.8 | `mariadb` | 23307 | `mariadb` |
| Oracle Free 23 | `oracle` (profile `oracle`) | 21530 | `oracle` |

User/password/database: `asyncopation` / `asyncopation` / `asyncopation`. Data lives on tmpfs.
The MySQL/MariaDB root password is `asyncopation` too: the e2e lifespan tests (a user
per server process), the `kill_on_cancel` integration tests (a user per driver, `aokill_<epoch>_<hex>`,
so a KILL reaches no other session) and the password tests (a user per test, `aopw_<epoch>_<hex>`) use it
to create users (the test account has no GRANT OPTION). The password tests also create roles/users on
PostgreSQL and Oracle through their admin connections. It is read from
`ASYNCOPATION_DB_ROOT_PASSWORD` when set.

`harness/settings.py` reads `ASYNCOPATION_DB` (backend), `ASYNCOPATION_DB_HOST`,
`ASYNCOPATION_DB_NAME` (the e2e/bench servers point at the test database),
`ASYNCOPATION_TEST_DB_NAME` (the name of the test database, default `test_asyncopation`),
`ASYNCOPATION_DB_USER` (default `asyncopation`; the e2e lifespan server on MySQL/MariaDB logs in as
its own `e2e_<epoch>_<hex>` user so its processlist sessions are countable),
`ASYNCOPATION_ASGI_HANDLER` (`django`: the site runs on Django's ASGI handler, not ours), `ASYNCOPATION_CONN_MAX_AGE`, `ASYNCOPATION_DB_POOL` (the pool's `max_size`; on PostgreSQL and Oracle it turns on
Django's pool too) and `ASYNCOPATION_LOG_LEVEL` (the root logger level, default `WARNING`).

```bash
make db-up                         # all, waits for healthchecks
make db-up SERVICES=postgres       # one
make db-down                       # stop and wipe
make db-reset                      # down + up
make test-int ASYNCOPATION_DB=mariadb
make db-psql / make db-mysql       # interactive shells
```

## Oracle (issue #157)
`make db-up` does not start it: the image has 6.5 GB and the server takes 2 GB of memory. CI runs it for every pull request.

```bash
make oracle-up                     # the image is ASYNCOPATION_ORACLE_IMAGE (default gvenzl/oracle-free:23-slim-faststart)
make test-oracle                   # tests/integration, about 40 minutes; one folder: make test-oracle ORACLE_TESTS=tests/integration/oracle
```

The run also logs in as `system`, with the password of the test user: it looks at the sessions, and tells the listener how many there are
(`informed_listener` in `harness/oracle_listener.py`). Without that login the run ends with an error before the first test.

The service name is `FREEPDB1` (`ASYNCOPATION_ORACLE_SERVICE`). Oracle 21 has another one, and runs every night in `.github/workflows/oracle.yml`:
`ASYNCOPATION_ORACLE_IMAGE=gvenzl/oracle-xe:21-slim-faststart ASYNCOPATION_ORACLE_SERVICE=XEPDB1`, for `make oracle-up` and for the tests.
The harness knows the version by the service: `Invoice.total` is not stored on 21. `SELECT` without `FROM` and `DROP TABLE IF EXISTS` need 23.

There is no separate test database: the tables go into the schema of the user `asyncopation`, because creating a user and a tablespace for them, as
Django does by default, needs an administrator (`TEST` in `harness/settings.py`). They stay there after a run, and the next one fills them again.
`make bench` and the API framework examples of `make test-e2e` use the same schema: start a new container (`make db-down`, `make oracle-up`) between them and
`make test-oracle`.

## Connection proxies (issue #89)
PgBouncer 1.26.1 in front of `postgres`, one service per pooling mode (compose profile `proxy`,
image built from `docker/pgbouncer/Dockerfile`, version and checksum pinned there; settings in
`docker/pgbouncer/<mode>.ini`, recorded in `docs/proxy-measurements.md`), and ProxySQL 3.0.14 in front
of `mysql` and of `mariadb` (same profile; settings in `docker/proxysql/<server>.cnf`).

| Proxy | Service | Host port | `ASYNCOPATION_DB_PROXY` |
|---|---|---|---|
| PgBouncer, session pooling | `pgbouncer-session` | 25433 | `pgbouncer-session` |
| PgBouncer, transaction pooling | `pgbouncer-transaction` | 25434 | `pgbouncer-transaction` |
| ProxySQL, MySQL | `proxysql-mysql` | 23316 (admin 23318) | `proxysql`, with `ASYNCOPATION_DB=mysql` |
| ProxySQL, MariaDB | `proxysql-mariadb` | 23317 (admin 23319) | `proxysql`, with `ASYNCOPATION_DB=mariadb` |

```bash
make proxy-up                      # postgres + both PgBouncer services
make test-proxy                    # measurements + suite subset, both modes (PROXY_MODES, PROXY_TESTS)
ASYNCOPATION_DB_PROXY=pgbouncer-transaction uv run pytest tests/integration/proxy
make proxysql-up                   # mysql, mariadb + ProxySQL in front of each
make test-proxysql                 # the same through ProxySQL, both servers (PROXYSQL_DBS, PROXYSQL_TESTS)
```

`ASYNCOPATION_DB_PROXY` moves the `default` alias to the proxy port and, for
transaction mode, sets `DISABLE_SERVER_SIDE_CURSORS`; unset, nothing changes. Test helpers that
observe the server (`admin_query`, the scratch-database DDL; `direct_connection_params`) connect to
the database port directly while a proxy is set: PgBouncer rejects the `options` startup
parameter and `pg_stat_activity` is the server's view.
Django creates and migrates the test database through either mode. Exclusion markers for tests
that cannot hold behind a proxy are in `tests/support/backends.py`. The proxy admin console is
database `pgbouncer` on the proxy port (`SHOW POOLS`, `RECONNECT`), user `asyncopation`;
ProxySQL's is a MySQL server on the admin port, user `asyncopation_admin`, password `asyncopation`. ProxySQL
knows only the database users in its settings, so a test that creates a user cannot log in through it.

One run through the proxies at a time per machine, even with an isolated test database: the
measurements rely on PgBouncer handing server connections to their own clients, change
PgBouncer-wide settings and leave state on server connections until they scrub it. Every
integration run with `ASYNCOPATION_DB_PROXY` set takes a PostgreSQL advisory lock (in the
`postgres` database, so isolated test databases share it) and stops before its first test when
another run holds it (behind ProxySQL: a named lock on the database server, and ProxySQL's variables are
restored). Right after taking the lock it restores PgBouncer's
`max_prepared_statements` and runs `RECONNECT` (all databases: the released server connections
an aborted run may have left state on are closed). At its end the run closes PgBouncer's server
connections to the test database, so `DROP DATABASE` / `--create-db` work right after. Benchmarks and e2e tests refuse
`ASYNCOPATION_DB_PROXY`.

pytest-django creates `test_asyncopation` and keeps it between runs (`--reuse-db`); use
`uv run pytest --create-db` after model changes. Sessions in other worktrees share these servers:
give a run its own test database with `ASYNCOPATION_TEST_DB_NAME=test_asyncopation_<name>`
(`ASYNCOPATION_DB_NAME` does not rename the test database; on Oracle neither has an effect).

`make test-int` runs in several processes (pytest-xdist, `PYTEST_WORKERS`). Each worker creates and keeps a
database of its own, `test_asyncopation_gw0`, `test_asyncopation_gw1`, ..., so `PYTEST_ARGS=--create-db` is needed
there too after model changes. Oracle and the proxies run in one process, and the integration tests fail with `-n` there.

MySQL/MariaDB sync side needs `mysqlclient` (`uv sync --group mysql-sync`, plus
`brew install mysql-client pkg-config` on macOS). With it installed, also run
`ASYNCOPATION_REQUIRE_MYSQLDB=1 uv run pytest tests/unit/django_drift tests/unit/compile` (the MySQL
wrapper drift suite and the "no `MySQLdb` loaded" subprocess checks; CI: integration and Django-main jobs).

The API framework examples have a database of their own on each server, `test_asyncopation_examples`,
migrated and kept by every run; `--create-db` does not recreate it. After an edit of its first
migration drop it by hand.

## Troubleshooting
- `connection refused` -> `docker compose ps`; ports clash -> stop local DBs or change the
  host port in docker-compose.yml **and** harness/settings.py.
- `too many connections` during benchmarks -> `max_connections` is 500; check for leaked pools.
- Users left behind by a killed run (`e2e_<epoch>_<hex>` from the e2e lifespan tests,
  `aotmp_<epoch>_<hex>` from the MySQL/MariaDB login tests) are dropped by the next run of the same
  tests once they are an hour old.
- Stale schema -> `uv run pytest --create-db`.
- Proxy tests hang or fail to connect -> `make proxy-up` (the services are in the `proxy`
  profile, `make db-up` does not start them); state left on PgBouncer's server connections by an
  aborted run -> `RECONNECT` on the admin console, or `make db-down` + `make proxy-up`.
