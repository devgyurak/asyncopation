---
name: e2e-harness
description: End-to-end tests against a real uvicorn process serving the harness Django site on the test DB. Use when adding a user-visible scenario, testing ASGI integration, or reproducing a production-like bug.
---
# E2E harness

- Site: `harness/site` (urls in `urls.py`, scenarios in `views.py`, variants `/sync`, `/core`, `/aopt`).
  `harness/site/aopt_orders.py` holds the `/aopt` pieces of `orders/` (ADR-0011): one
  module-level `async_atomic()` instance shared by every request (the sync twin is
  `views.SYNC_ORDER_BLOCK`); each variant's view is decorated with `@atomic` / `@async_atomic`,
  writes in a savepoint of that instance and registers a commit hook that sets the
  `X-Order-Hooked: true` response header (`tests/support/transaction/live_orders.py` reads it).
  `/aopt/orders/with-django/` has no other variant: Django's own `asave()` in a block, refused (ADR-0016).
- Fixture: `live_server_url` (tests/e2e/conftest.py) starts
  `uvicorn harness.site.asgi:application` on a free port with `ASYNCOPATION_DB_NAME` pointing at
  the pytest test database (seeded and committed), waits for `/health/`, and stops it after the
  session. Server logs are attached to failures.
- Client: `httpx.AsyncClient(base_url=live_server_url)` via the `http` fixture.
- Lifespan: the harness ASGI app is wrapped in `LifespanApp` on every backend (ADR-0004); `GET /diag/pool`
  returns the server process's registry (`entries`, `server_info`, per-alias `PoolStats`) and the
  wrapper prints `ASYNCOPATION_DIAG sessions before-close=<n> after-shutdown=<n>` around shutdown.
  `ASYNCOPATION_APP_NAME` tags the server's database sessions: an `application_name` counted in
  `pg_stat_activity` on PostgreSQL; the name of the program in `v$session` on Oracle, read as the
  administrator of the container; on MySQL/MariaDB (no `application_name`) the server logs in as a
  user created for it (`ASYNCOPATION_DB_USER`, `e2e_<epoch>_<hex>`, granted the test database only,
  dropped after the test; created through the container's root account, password
  `ASYNCOPATION_DB_ROOT_PASSWORD` (default `asyncopation`), since the test account has no GRANT
  OPTION) and its processlist sessions are counted. Users older than an hour (left by a killed run)
  are dropped when the next server starts. Use the `lifespan_server` /
  `lifespan_http` fixtures (tests/e2e/conftest.py, `server_identity` in tests/support/e2e_server.py)
  for lifecycle tests.

## Adding a scenario
1. Implement the view in all three variants in `harness/site/views.py` (same semantics) and
   route it in `urls.py`.
2. Add e2e tests (GWT, no control flow) asserting status and payload per variant using
   `@pytest.mark.parametrize("prefix", ["/sync", "/core", "/aopt"])`.
3. While Asyncopation cannot serve it yet, mark the `/aopt` case with
   `pytest.param("/aopt", marks=pytest.mark.xfail(strict=True, reason="Phase N"))`.
   `strict=True` turns the first passing run into a failure, forcing the marker's removal.
4. Register the scenario for load testing in `bench/k6/scenarios.js`.

## The API framework examples
`tests/e2e/test_api_frameworks.py` serves `examples/api_frameworks` instead of the harness site, from a
database of its own (`test_asyncopation_examples`, kept between runs), through
`tests/support/api_frameworks/`. `tests/e2e/test_django_bolt.py` does it with `runbolt`. The code blocks of `docs/guide/api-frameworks.md` are that project's
code; a unit test compares them. Without `make`, run it with `uv run --group examples pytest ...`.

Run: `make test-e2e` (needs `make db-up`). e2e runs refuse `ASYNCOPATION_DB_PROXY` (the session
counts above read `pg_stat_activity` of a direct connection); connection proxies are measured in
`tests/integration/proxy/` (`make test-proxy`, docs/proxy-measurements.md).
