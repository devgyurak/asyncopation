---
name: perf-bench
description: Benchmark harness - in-process micro-benchmarks and k6 load tests comparing WSGI+sync, ASGI+core async and ASGI+Asyncopation, with DB connection and memory sampling and baseline comparison. Use for hot-path changes, performance questions and releases.
---
# Performance benchmarks

## Micro (in-process, seconds)
```bash
make bench-micro                       # = uv run python -m bench.micro
uv run python -m bench.micro --iterations 2000 --only aget
```
Measures per-call latency of core async vs Asyncopation for single lookups, gathered lookups
and list evaluation against the seeded DB. Writes `bench/results/micro-<ts>.json`.
`books_with_authors` is the site's N+1 page (20 books and their authors: Django's
`prefetch_related` against one `afetch()` for every peer), `books_with_authors_one` the same page with
one load per book, `prefetch_nested` 20 authors with `prefetch_related("books__tags")` (three
statements) through Django core and `alist()`. Compile cases
(`compile_scope`, `as_sql_scoped`, `as_sql_unscoped`, and `key_filter1000`, the filter of a relation load over 1000 keys with
Django's `TupleIn` (`core`) and with `KeyIn`; PostgreSQL only) measure the cost of the
synchronous `compile_scope` swap and need no database round trip. `transaction.*` cases
(`empty_block`, `nested_savepoint`, `on_commit_x10`, `list20_in_block`) time `async_atomic`
(ADR-0011) on the live database; `list20_in_block` against `asyncopation.list20` shows the pinned
executor and its rollback gate (expected within noise of `develop`).
`writes.<case>.core` / `.asyncopation` (ADR-0014, `bench/write_micro.py`; `save_insert`, `save_update`,
`bulk_create_1000`) save through Django in a thread / `asave()` and `abulk_create()`, each in a block that is
rolled back.
`deletion.cascade_120.core` / `deletion.cascade_120.asyncopation` (ADR-0013, `bench/deletion_micro.py`)
delete the seeded hub with 120 spokes and 3 rims through Django's `delete()` in a thread /
`aq(qs).adelete()`, each in a block that is rolled back (the write-path baseline: collect, BEGIN,
the DELETEs, ROLLBACK). The two run in paired, interleaved rounds (`--deletion-calls`,
`--deletion-rounds`); the `asyncopation` row carries the paired ratio to `core` for wall and CPU
time (`ratio_core`, `ratio_cpu`: median and IQR of the per-round ratios) and both rows the statement
count of one call without the block's BEGIN / ROLLBACK (10). Compare the ratios, not the p50s, when
the machine is loaded.

### Driver cases
`bench/micro.py` also runs PostgreSQL driver cases (implementation in `bench/driver_micro.py`; the MySQL/MariaDB set is described below)
named `driver.<group>.<impl>.t<N>` with `N` = 1, 8 or 64 concurrent tasks:
- groups: `select1` (`SELECT 1`), `wide` (one row with 15 columns), `execute` (`execute()` with
  rowcount), `tx` (`begin` / statement / `commit`), `stream` (200 rows in chunks of 50);
- impls: `raw` (`pool.connection()` + cursor on a pool built from the driver's own
  configuration), `getconn` (raw `getconn` / `putconn`, the cheapest baseline, present in every
  group), `driver` (`driver.connection()` + the driver API);
- flags (see `uv run python -m bench.micro --help`): `--driver-seconds` (seconds per
  `driver.*` round, default 1.0), `--driver-rounds` (interleaved rounds, default 7), `--only`
  (comma-separated case names with the first dot-separated part removed, e.g.
  `--only select1.driver.t8`; the same filter as for the other cases);
- impl `executor` (groups `select1`, `noio`, `noio-yield`): `BorrowedExecutor.fetch_all` over the registered driver (`ensure_driver`, the in-flight counter, `_run`); its paired ratio and `diff` are reported against `driver` (the executor layer's own cost);
- no-I/O cases `driver.noio.<impl>.t1` and `driver.noio-yield.<impl>.t1` (impls `getconn` and
  `driver`, run with 1 task only): fake pool and cursor objects take the database out, so the
  difference measures the driver's own cost; `noio-yield` uses a fake that yields
  (`await asyncio.sleep(0)`). Treat the result as a LOWER BOUND of the driver's own cost;
- output columns: `CPU µs/op` (client CPU per operation, the stable metric), `paired ratio
  (IQR)` (per-round paired ratio vs the baseline: median and inter-quartile range over the
  rounds), `driver-getconn µs` (driver minus `getconn` CPU per operation, shown with its IQR
  only for the noio groups), `load` (min-max 1-minute load average over the rounds) and a
  `note` column (error or skip reason). A case without samples has status `no-samples`. The baselines of a
  selected case always run too, so its ratio can be computed.

### Hook cases (ADR-0005)
`bench/hooks_micro.py` adds `hooks.<executor>_<call>.s<N>` (`--only pinned_fetch.s0`): executors
`borrowed` / `pinned` and the baseline `connection` (the `RecordingConnection` method called
directly), calls `fetch` (`fetch_all`) / `stream` (open, read one chunk, close), with `s0` (nobody
observes: the zero-overhead path) or `s1` (one scoped no-op observer). The driver is a
`RecordingDriver` (no server), so the numbers resolve the executor's and the hooks' own cost per
call; each round times a batch (`--hooks-calls`, default 2000) per case, interleaved over
`--hooks-rounds` (default 15). `p50` is the median of the per-round means, `p95` / `p99` are
percentiles of those means (not of single calls), and the `note` column gives the overhead vs the
`connection` case of the same call. For a hook change, run the current `bench/` against the base
commit's `src/` (a detached worktree of the base with the current `bench/` copied in and
`PYTHONPATH=<base>/src`) and against the change, alternating runs on a quiet machine, and compare
each `s0` case with the same case on the base, and `asyncopation.list20` (within noise). The
ADR-0005 Validation bound is a total, not a per-change allowance: against the hook-free `src/` it
names (`0b8c93a`), each `s0` case adds at most 0.1 µs per call at p50; `s1` cases are
skipped where `asyncopation.observe` does not exist.

### Fetch-mode cases (ADR-0010)
`bench/fetch_mode_micro.py` adds `fetch_mode.<what>1000.<mode>` (`--only alist1000` selects both
modes): `alist1000` is `engine.evaluate.evaluate_list` of a fresh 1000-row QuerySet (ten
`UNION ALL` copies of the 100 seeded books), `materialize1000` is `engine.materialize` alone over
rows fetched once (no I/O), each in Django's `FETCH_RAISE` (`raise`) and in `FETCH_RAISE_PEERS`
(`raise_peers`). Both modes go through the engine directly, because `aq()` clones a `FETCH_RAISE`
QuerySet into `FETCH_RAISE_PEERS`. Rounds are interleaved (`--fetch-mode-calls`, default 10 calls
per batch; `--fetch-mode-rounds`, default 21); the `raise_peers` rows carry the paired ratio
(per-round peers / raise, median and IQR) and the ADR-0010 gate verdict; both cases are gated
(`alist1000` alone would dilute a materialization slowdown with compile and database time): a
median above 1.10x in either reopens the decision (peers only on request). Under load, raise the
rounds and calls (`--fetch-mode-calls 30 --fetch-mode-rounds 61`).

Compare ratios, not absolute times, and rerun when the load is high. Real-DB ratios within about
+-5% are noise. Driver overhead (driver minus `getconn`), as ranges: `noio` (plain fake) about
0.5-0.7 us/op, `noio-yield` about 0.6-1.4 us/op (the IQR reaches about 2.4 us under load, so
rerun on a quiet machine).

### MySQL / MariaDB driver cases
With `ASYNCOPATION_DB=mysql|mariadb` (`ASYNCOPATION_DB=mysql make bench-micro`) the `driver.*`
cases are replaced by `mysqldriver.<group>.<impl>.t<N>` (implementation in
`bench/driver_micro_mysql.py`; `driver.*` runs on PostgreSQL only). Same method, flags, metrics
and `--only` suffixes (`select1.driver.t8`) as above, comparing `MySQLDriver` with raw asyncmy
pool calls:
- groups: `select1` (`SELECT 1`), `wide` (one row, 12 mixed-type columns: ints, text, DATETIME,
  DECIMAL, JSON, BLOB, DATE, TIME, float, NULL), `execute` (`INSERT` with rowcount and lastrowid
  into a scratch table that the run creates and drops), `tx` (`begin` / statement / `commit`),
  `stream` (200 rows of a recursive CTE in chunks of 50, unbuffered cursor), `noio` (1 task; fake
  pool, connection and cursor: LOWER BOUND of the driver's own cost);
- impls: `raw` (`pool.acquire()` + cursor + `release()`, rolling back an open transaction before
  release like the driver's reset), `getconn` (acquire, the same statement, release: the cheapest
  baseline; present in every group) and `driver` (`driver.connection()` + the driver API); the
  raw pool is built from the driver's own configuration;
- no `executor` impl and no `noio-yield` group yet in the MySQL micro-benchmarks;
  on MySQL the `noio` ratio against `getconn` is large because the baseline is a few
  tenths of a microsecond: read `driver-getconn µs` instead.

## Load (k6, minutes)
```bash
make bench BENCH_ARGS="--configs wsgi,asgi-core,asgi-core-pool,asyncopation --scenarios single,gather,nplus1,write --duration 10s --vus 50"
```
`bench/run.py` per config: prepares `bench_asyncopation` DB (create + seed; on Oracle the tables of the tests), starts the server
(gunicorn for `wsgi`, uvicorn for ASGI configs, same worker count), waits for `/ready/` (no query, so no connection of its own),
pins the default database account (`ASYNCOPATION_DB_USER=asyncopation`, `bench.db.bench_env`), uses `--lifespan on` for the `asyncopation` config on every backend (its pools are opened at startup by `LifespanApp`, ADR-0004, so the first requests do not pay for the open and the probe) and `--lifespan off` for `asgi-core` and `asgi-core-pool` (they do not use the registry). A server that fails to start is reported as an `error` row instead of aborting the run. The runner
samples DB connections (`pg_stat_activity`; the processlist from `performance_schema` on MySQL and `information_schema` on MariaDB) and server RSS
every 250 ms, runs k6 in docker (`docker compose --profile bench run k6`), and writes
`bench/results/load-<ts>.json` plus a markdown table to stdout.

How each config connects (`bench.run.server_env`). [Django's documentation](https://docs.djangoproject.com/en/6.1/ref/databases/)
says to disable persistent connections under ASGI and to use the backend's pool, or a third-party one, instead:

| Config | Connections | Limit per worker |
|---|---|---|
| `wsgi` | persistent (`CONN_MAX_AGE=600`), one per thread | `--connections` threads |
| `asgi-core` | a new one per request (`CONN_MAX_AGE=0`, Django's default). Never set it higher: under ASGI each request has a thread of its own, so a kept connection is not used again and they pile up to the server's limit | none |
| `asgi-core-pool` | Django's pool; PostgreSQL and Oracle, `unavailable` on MySQL / MariaDB, where Django has none | `--connections` |
| `asyncopation` | its own pool | `--connections` |

`asyncopation` is also served by our ASGI handler; the other ASGI configs keep Django's (`ASYNCOPATION_ASGI_HANDLER=django`, ADR-0018).
`asyncopation-django-asgi` (not in the default list) is `asyncopation` with Django's handler: run it next to the others to say how
much of a difference is the handler and how much the ORM. The harness site has no middlewares; say so with a published number, because
a synchronous one takes the handler's gain away.

`--connections` defaults to 10. Say with every published number:
- **PostgreSQL and Oracle:** `asgi-core-pool` is Django's recommended set-up, so compare `asyncopation` with it. The
  difference to `asgi-core` contains the cost of a connection per request.
- **MySQL / MariaDB:** the only async Django row is `asgi-core`, so its difference to `asyncopation` always contains
  the cost of a connection per request. `wsgi` is the only Django row without that cost. A third-party
  pool in front of Django is not measured.

**Ports:** `asgi-core` closes a connection per request, and each keeps its local port for 30 s (macOS) or 60 s
(Linux). The runner waits that long after each of its rows. Keep its req/s times `--duration` below the number of ports (16384 on
macOS): 10 s is enough for about 1600 req/s, 20 s was too long.

A row in which more than 0.1 % of the requests failed has the status `failed-requests` instead of `ok`: find
the cause and run it again. Results from before this split (every config with `CONN_MAX_AGE=600`, 4 `wsgi`
threads, one query more in the `wsgi` dashboard) are not comparable.

The `write` scenario (`POST <prefix>/orders/`) runs, in every variant, a view decorated with
`@atomic` / `@async_atomic` whose write sits in a savepoint of a shared module-level instance, plus
one commit hook (BEGIN, SAVEPOINT, INSERT, RELEASE SAVEPOINT, COMMIT; ADR-0011). Results from
before that shape (one plain `atomic()` block, no savepoint) are not comparable.

Metrics: p50/p95/p99 latency, req/s, error rate, peak/avg DB connections, peak RSS.

## Requests that wait (one minute, PostgreSQL)
```bash
make bench-external-wait               # BENCH_ARGS="--requests 50 --wait 1 --bursts 3 --connections 10 --runs 3"
```
`bench/external_wait.py`: `--requests` at once, each a query, a wait and a query, `--bursts` times in one process (a pool grows over the bursts, with the defaults to 9-10 of its 10 connections: one burst on a new pool
shows too few connections); prints the peak of the database connections and
the seconds per burst, for `asgi-core`, `asgi-core-pool` and `asyncopation`. Every measurement is a process of its own that calls the ASGI
application directly (no k6, no server). It shows how long a request keeps its connection, not throughput: do not quote it as a speed-up.

## Comparing
```bash
uv run python -m bench.compare bench/baseline/postgresql.json bench/results/load-<ts>.json --threshold 0.10
```
Exit code 1 on a regression beyond the threshold (p95 up or throughput down), and when a row that was `ok` in the
base has another status now. A row the new run does not have is listed as `not run`.

## Several runs
```bash
uv run python -m bench.combine <out>.json bench/results/load-A.json bench/results/load-B.json --machine "CPU, RAM, OS, docker"
```
The median and range of every number. Give `--configs` in another order in each run, and at least five runs on a machine
that is not quiet.

## Updating the baseline
Only on a quiet machine, after a reviewed perf change, and the maintainer decides about it (`docs/workflow.md`). (The first baselines are from a busy machine; their `meta.machine` says so.)
Write a combined result to `bench/baseline/<backend>.json` (Oracle: `bench/report/load-oracle.json`, from GitHub runners), update the tables of `docs/benchmarks.md` and of the README and its
translations (they quote the baselines) and commit with `UPT: update the <backend> baseline` explaining why.

## Threads and processes without the GIL
`make bench-free-threading` (`bench/free_threading/`, PostgreSQL, in a container with Python 3.14 and 3.14t) runs
`correctness.py`, `stages.py` and `throughput.py`. Copy the tables by hand into `docs/free-threading.md`, with the
ranges. Read the factors of the stages against the plain-loop row of the same run.

## Hygiene
Close other heavy apps; run each config at least twice and discard the warm-up run; never
compare numbers from different machines or backends. Benchmarks connect to the database
directly: `bench.micro`, `bench.run` and `bench.external_wait` exit when `ASYNCOPATION_DB_PROXY` is set (issue #89; the
connection counters read the database port).
