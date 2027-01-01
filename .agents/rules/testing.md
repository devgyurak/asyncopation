---
description: Given/When/Then, zero control flow, fixtures, DB isolation and differential testing
paths:
  - "tests/**"
---
# Testing rules (enforced by tools/guards: T1xx-T3xx)

## Shape of every test (`tests/**/test_*.py`)
```python
async def test_aget_returns_same_instance_as_sync(readonly_db, differential):
    # given
    build = partial(Book.objects.filter, title="book-1")
    # when
    result = await differential(build)
    # then
    assert result.async_outcome == result.sync_outcome
```
- Markers `# given`, `# when`, `# then` in that order, each at most once. `# given` may be
  omitted only when nothing happens before `# when`. Use `# when / then` for `pytest.raises`.
  Optional trailing text is allowed: `# given: an author without books`.
  Explanatory comment lines may follow a marker, up to the first statement of the body (the
  comment block directly above that statement belongs to the function), but a marker on the
  `def` line (`async def test_x():  # given`) is not read as one. `tests/support/**` is exempt
  from the lint; other folders named `support` (`tests/unit/support`) are not.
- At least one assertion after `# then` (`assert`, `pytest.raises`, or an `assert_*` helper).
- One behaviour per test. Name: `test_<subject>_<condition>_<expected>`.

## Absolutely no control flow in test modules
`for`, `async for`, `while`, `if`, conditional expressions, `match`, `try`, and all
comprehensions are forbidden anywhere in a test module - no exceptions, no suppressions.
- Variation -> `@pytest.mark.parametrize` with literal values, or Hypothesis `@given`.
- Setup logic -> fixtures in `conftest.py` or helpers in `tests/support/`.
- Iterating an async iterator -> `await collect(aiter)` from `tests/support`.
- No `sleep` in tests; await a condition via a support helper.
- Every test has a 120 s `pytest-timeout` (signal method, `pyproject.toml`): a hang fails the test
  instead of making the run slow. Give a test its own tighter bound with `@pytest.mark.timeout(n)`;
  never raise the global one to hide a hang.

## Layout
| Dir | Needs | Notes |
|---|---|---|
| `tests/unit/` | nothing | pure Python; no DB access (pytest-django blocks it) |
| `tests/integration/` | `make db-up` | auto-marked `integration`; runs per backend via `ASYNCOPATION_DB`; on MySQL/MariaDB the `kill_on_cancel` and password tests (`tests/support/passwords.py`) create users through the root account, as e2e does |
| `tests/integration/oracle/` | `make oracle-up` | the Oracle driver, on a table of its own, and the reads and writes that differ on Oracle (#157); skipped unless `ASYNCOPATION_DB=oracle`. `make test-oracle` runs the whole integration suite |
| `tests/integration/testing/` | `make db-up` | `rolled_back()` and `RollbackTestCase` (ADR-0025). The latter, and the fixtures of the guide, run in processes of their own on the sample modules `tests/support/rollback/sample_*.py`; on PostgreSQL one run creates and drops `test_asyncopation_parallel_<checkout and worker>` and its clones |
| `tests/integration/proxy/` | `make proxy-up` | connection-proxy measurements (issue #89; `proxysql/` needs `make proxysql-up`); skipped unless `ASYNCOPATION_DB_PROXY` is set (`make test-proxy`, `make test-proxysql`) |
| `tests/e2e/` | `make db-up` | boots uvicorn on the harness site, or on `examples/api_frameworks` (`test_api_frameworks.py`; `test_django_bolt.py` with bolt's own server); auto-marked `e2e`; runs per backend via `ASYNCOPATION_DB`; on MySQL/MariaDB it creates a user per server through the root account (`ASYNCOPATION_DB_ROOT_PASSWORD`, see the `test-db` skill); refuses `ASYNCOPATION_DB_PROXY` |
| `tests/support/` | - | the only place for helper logic; has its own unit tests when non-trivial |

## Markers
`integration` and `e2e` are applied automatically by directory. `django_pin` is applied by hand to
the two tests that assert the *pinned* Django version
(`test_installed_django_satisfies_the_pyproject_pin`, `test_django_classifiers_match_the_pyproject_pin`
in `tests/unit/django_drift/test_ledger_drift.py`); the `django-main` canary deselects them
(`-m "not django_pin"`) because they must fail on Django main. Do not put it on ledger or
dependency drift checks: those are the canary's signal. Markers must be registered in
`pyproject.toml` (`--strict-markers`). Marker selection is verified by
`tests/unit/django_drift/test_pin_marker.py`, which collects in a subprocess (bounded by a timeout);
update `PIN_TESTS` in `tests/support/pin_marker.py` when a test gains or loses the marker. The same
test module pins the two CI drift steps (ids `django-drift` in `django-main` and `integration-drift`
in `integration` of `.github/workflows/ci.yml`): each whole step (except `name`), the job keys that
can skip or neuter it (`if`, `defaults`, `continue-on-error`, `needs`, `strategy.fail-fast`, matrix
`include` / `exclude`, `PYTEST_ADDOPTS` in the job or workflow `env`), a workflow-level `defaults`,
and that the canary's drift step directly follows the Django main install step are compared
exactly with `DRIFT_STEPS` in `tests/support/pin_marker.py`, so a change to either step is made together
with that constant.
The check is a deny-list of the ways a workflow edit can skip or neuter a step; its accepted gaps
are listed in the `tests/support/pin_marker.py` module docstring.

## Database isolation
Async connections cannot see the sync test transaction, so pytest-django's default
`django_db` rollback isolation does **not** apply to code under test.
- Read-only tests use the `readonly_db` fixture: the deterministic seed (`harness/seed.py`)
  is committed once per session. Never write in these tests.
- Tests that write use `writable_db`; it re-seeds (committed) after the test.
- `tests/e2e/test_api_frameworks.py` and `test_django_bolt.py` write through their server into a kept database of its own
  (`test_asyncopation_examples`; on Oracle the one schema of all tests): unique names (`unique()`), and no assertion about the other rows.
- Allowed alternative for write tests: a **scratch-table fixture**. The test creates and drops
  its own table through a `tests/support` helper (e.g. `create_scratch_table` /
  `drop_scratch_table` in `tests/support/drivers/admin.py`, wrapped by the `scratch` fixture in
  `tests/integration/drivers/conftest.py`). The committed seed is never touched, so no re-seed is
  needed. Table names carry a per-run random suffix so that concurrent checkouts sharing one test
  database cannot collide; they are not isolated from other connections to the same database.
  Use it for driver-level tests that execute raw SQL; ORM-level tests keep `readonly_db` /
  `writable_db`, except for an ORM shape the harness does not have: throwaway models in a private
  `Apps()` registry with suffixed table names, created and dropped by a fixture with the schema
  editor (`tests/support/engine/mti_models.py`, the `mti_tables` fixture in
  `tests/integration/engine/conftest.py`); add the shape to the harness instead when other tests
  or the benchmarks would use it. MySQL/MariaDB driver tests live in `tests/integration/mysql/`: the same fixtures
  (`scratch`, `typed`, `binary_table`, `signal_procedure`, `two_result_calls`; drivers such as
  `single_driver` and `single_no_cursor_driver`, the buffered one) are in its `conftest.py`, the helpers
  in `tests/support/mysql_env.py` (`create_scratch_table`, `admin_query`, `open_my_driver`,
  `tracked_pool_threads` for per-run leak counts) and `mysql_scenarios.py`; mark them
  `MYSQL_FAMILY` (and `MARIADB_ONLY` / `MYSQL_ONLY` with a reason).
- A wait whose predicate asks the server (admin queries: sessions, statements running, lock
  waits) uses `poll_server` (`tests/support/live_backend.py`, `mysql_env.py`), not `wait_until`:
  it keeps one admin connection for the whole wait, while a new connection per 50 ms poll runs out
  of local ports under parallel runs. `wait_until` stays for in-process state (pool counters,
  events). A wait for a worker task to reach a state uses `wait_while_running`
  (`tests/support/aio.py`) so the worker's own error surfaces instead of a timeout.
- Run one integration suite per backend at a time: the committed seed of `readonly_db` /
  `writable_db` is shared, so two concurrent runs against the same database (two checkouts, or
  agents in parallel) fail while seeding. Scratch-table tests are safe to overlap; schema-wide
  names (MySQL check constraints) carry the run suffix too.

## Differential testing is the default for read APIs
For every read API compare against the sync ORM with the `differential` fixture
(see the `differential-testing` skill). Snapshots compare model, pk, every concrete field,
every annotation (any public non-field instance attribute), related objects cached in
`_state.fields_cache` (`select_related`, single-valued prefetch; recursively; "not loaded"
differs from "loaded as None"), value **and type**, and order. Top-level values that compare
equal but read differently differ too: a Decimal's exponent, a float's sign, a datetime's or time's
tzinfo, a `values()` dict's key order. Deferred fields
(`only()`/`defer()`) are never loaded by the snapshot (in any fetch mode); they are compared as a
`"<deferred>"` marker. The rows of `_prefetched_objects_cache` (multi-valued prefetch: reverse FK, M2M,
GenericRelation) are compared in order, recursively, under a `"<prefetched>"` marker.
Every differential outcome also carries its **query count** per alias, so comparing outcomes
compares counts by default (#9; Django 6.1 counting, BEGIN / COMMIT / ROLLBACK and savepoints
included); the afetch, cores (count / exists / aggregation, fetch, prefetch, the `async_atomic`
cores' control trace), peers, prefetched-manager, combination-cache and filled-result-cache
comparisons count too. Driver-level comparisons (below the executors) have no such count, and
compile-only differentials run no query. A count mismatch is investigated, never compared away. The
documented differences (ADR-0005 Decisions 2 and 7): a statement, stream or savepoint call the
`async_atomic` rollback gate refuses is counted by Django only; in a broken transaction (a
statement, stream or savepoint call of the block lost the connection or was cancelled) Django also
counts the ROLLBACK, or COMMIT and ROLLBACK, it still tries, and on MySQL / MariaDB more (the later
calls, the reconnection's setup statement; counts per backend in Decision 7); an outermost COMMIT or
ROLLBACK that is the first to find the loss is counted on both sides, Django adding the ROLLBACK
after a failed COMMIT and, on MySQL / MariaDB, its reconnection's setup statement; inside a
`TestCase` a rolled-back sync `atomic()` is a savepoint (4 queries against 3). Oracle differs after a failed COMMIT and in the
release of a savepoint: see the amendment of 2026-12-27 in Decision 7.
Add Hypothesis strategies when adding QuerySet features. Generated `only()`/`defer()` specs may
be invalid (`FieldError`, same type on both sides); use `valid_deferred_specs()` when rows are needed.

Driver-level tests (no QuerySet) use the same idea one layer lower: run the same SQL through the
async driver and through a synchronous Django `DatabaseWrapper` built from the same settings and
`OPTIONS`, then compare rows **and** Python types (`compare_with_sync` in
`tests/support/drivers/reference.py`; MySQL/MariaDB: `compare_with_sync` / `compare_outcomes` in
`tests/support/mysql_reference.py`, against mysqlclient). See the `differential-testing` skill.

## Workers
`make test-unit` and `make test-int` split the tests over several processes (pytest-xdist) in no fixed order, also in CI.
A worker of the integration tests has its own test database, but the server, the file system and the ports are shared: give a role, a user, a
database or a file that a test creates a name of its own (`RUN_ID`, `tmp_path`), look only at sessions that the test opened,
and pass `ASYNCOPATION_TEST_DB_NAME` to a process that opens the test database.

## Backends
Every integration test must pass on postgresql, mysql, mariadb and oracle (Oracle 23 runs in CI for
every pull request and 21 every night, `make test-oracle` locally; `ORACLE_FROM_23_ONLY` and `ORACLE_BEFORE_23_ONLY` mark what differs). Backend-specific behaviour
is expressed with parametrize ids or separate tests marked
`@pytest.mark.skipif(VENDOR != ..., reason=...)` - never with `if` in the test body.

Behind a connection proxy (`ASYNCOPATION_DB_PROXY`, issue #89) the same rule holds: the markers in
`tests/support/backends.py` (`PGBOUNCER_ONLY`, `PROXYSQL_ONLY`, `PGBOUNCER_SESSION_ONLY`, `PGBOUNCER_TRANSACTION_ONLY`,
`NEEDS_SERVER_SIDE_CURSORS`, `CLIENT_OWNS_BACKEND`, `CLIENT_BOUND_TO_BACKEND`,
`CANCELLED_STATEMENT_RUNS_ON`, `BACKEND_TERMINATION_DIRECT_ONLY`) state why a test cannot hold there. A test that runs behind a
proxy (a module listed in `PROXY_TESTS` or `PROXYSQL_TESTS` in the `Makefile`) and does not hold there - it would fail,
or pass only vacuously or only through PgBouncer's reuse of a released server connection (typical
for backend pids, server session counts and server cursors) - carries the matching marker, and its
proxy-independent assertions live in a separate unmarked test (for "the driver kept the
connection", assert the client connection - `same_client` - rather than the pid). A pid read
inside the transaction it describes holds in both modes and needs no marker.
`docs/proxy-measurements.md` lists every excluded test, checked by
`test_the_exclusion_table_lists_exactly_the_marked_tests_of_the_proxy_subset`. Behind ProxySQL a server thread
is read with `server_thread(connection)` (`tests/support/mysql_env.py`), never with the bare
`SELECT CONNECTION_ID()`, which the proxy answers itself. Tests outside
those lists never run behind a proxy and need no such marker.
Backend-specific expectations are literals in those tests (split by markers such as
`DRAINS_STREAMS_ONLY` / `CLOSES_CURSORS_ONLY` in `tests/support/backends.py`), never constants in
`tests/support/` that pick a value per backend: a reader sees what each backend does in the test.
