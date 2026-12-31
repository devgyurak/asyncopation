---
description: Shared harness (models, seed, site), e2e and benchmark conventions
paths:
  - "harness/**"
  - "bench/**"
  - "tests/e2e/**"
---
# Harness and benchmark rules

- `harness/` is shared by integration tests, e2e and benchmarks: `settings.py` (backend via
  `ASYNCOPATION_DB`), `catalog/` models, `seed.py` (deterministic dataset), `oracle_listener.py` (Oracle's administrator and listener), `site/` (Django
  site with `/sync`, `/core`, `/aopt` variants of each scenario).
- `ASYNCOPATION_DB_PROXY` (`pgbouncer-session` / `pgbouncer-transaction` with PostgreSQL, `proxysql` with
  MySQL and MariaDB, issue #89) moves the `default` alias to the proxy's port for `make test-proxy` and
  `make test-proxysql`. e2e tests
  (`direct_database_only` in `tests/e2e/conftest.py`) and benchmarks (`refuse_proxy` in
  `bench/db.py`) refuse to run with it set: their session and connection counts read the database
  directly.
- Backend-specific models (e.g. `contrib.postgres` fields) go in a separate app installed by
  `harness/settings.py` only for that vendor (`harness/pgcatalog`, PostgreSQL), never in `catalog`:
  MySQL/MariaDB migrations must not see extension operations. Its seed counts are
  `PG_EXPECTED_COUNTS`.
- A JSON or text column of a `catalog` model that queries put in `DISTINCT`, `GROUP BY`, `UNION` or `ORDER BY` uses `comparable_json()` or
  `comparable_text()` (`harness/catalog/fields.py`): Oracle refuses its NCLOB there. `makemigrations` writes the field of the current
  database instead; put the helper back into the migration by hand. The same for `db_persist=STORES_GENERATED_COLUMNS` of `Invoice.total`.
- Changing models or seed sizes changes every expectation: update `EXPECTED_COUNTS` and run the
  full integration suite on all backends.
- A new benchmark scenario must exist in **all three** variants with identical semantics,
  otherwise comparisons are meaningless. Register it in `bench/k6/scenarios.js`.
  `bench/external_wait.py` is not one: it has its own views and compares the ASGI configs only. Neither is
  `bench/free_threading/`: it compares ways to run one API, not ORMs (results in `docs/free-threading.md`).
- Benchmark numbers are only comparable on the same machine, same backend, same commit of
  `harness/`. Never commit raw results; update `bench/baseline/<backend>.json` only via the
  `perf-bench` skill with the machine description filled in.
- A change on a hot path (`query/`, `connection/`, `drivers/`) must include a micro-benchmark
  comparison (`make bench-micro`) in the PR description.
