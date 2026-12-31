# Asyncopation - design and roadmap for a truly asynchronous Django ORM

> Status: concept / design draft
> Written: 2026-11-24
> Form: a **third-party package**, not a Django core contribution
>
> Translations: [Korean](plan-KO.md)

| Item | Value |
|---|---|
| Project | **Asyncopation** |
| PyPI | `django-asyncopation` |
| import | `asyncopation` |
| Name | syncopation (an off-beat rhythm) + async: a beat that leaves the downbeat (sync). It also nods to the jazz guitarist Django Reinhardt, after whom Django is named |

---

## 1. Background: why Django's async ORM is not "really" asynchronous

### 1.1 Implemented as `sync_to_async` wrappers

Most async methods on `QuerySet` wrap their sync counterparts.

```python
# django/db/models/query.py
async def aget(self, *args, **kwargs):
    return await sync_to_async(self.get)(*args, **kwargs)


async def acreate(self, **kwargs):
    return await sync_to_async(self.create)(**kwargs)
```

- The sync `get()` is delegated to a thread via asgiref's `sync_to_async`; the event loop only awaits the result.
- The event loop never handles socket I/O itself. The design only "sends blocking work to a thread so the loop is not blocked".
- `aiterator()` also calls a `sync_to_async`-wrapped method for every chunk it reads.

### 1.2 `thread_sensitive=True` means effectively serial execution

- `sync_to_async` defaults to `thread_sensitive=True`.
- Django's `ASGIHandler` wraps every request in a `ThreadSensitiveContext`, so **all sync calls within one request run one after another on the same single thread**.

```python
# Expected: three queries in flight at once
# Actual: executed one by one on the same thread
a, b, c = await asyncio.gather(
    User.objects.aget(pk=1),
    Order.objects.acount(),
    Item.objects.afirst(),
)
```

### 1.3 Root cause: the whole DB layer assumes synchronous execution

| Area | Why it is synchronous |
|---|---|
| Connections | `django.db.connections` is thread (context) local. Creation, reuse, `CONN_MAX_AGE` and transaction state are all managed per thread |
| Safety guard | Backend methods carry `@async_unsafe`; calling them directly from the event-loop thread raises `SynchronousOnlyOperation` |
| Transactions | `transaction.atomic` is a sync context manager with no async version |
| Execution path | SQLCompiler -> backend -> cursor, signals and lazy loading are all sync chains |
| Driver | psycopg3 is supported, but only its sync `Connection`. `AsyncConnection` is not integrated |

### 1.4 Practical impact

- Pro: the event loop is not blocked.
- Con: every query pays a thread hop, queries within a request cannot run in parallel, and you get as many connections as threads.
- As a result, ASGI + async ORM is often slower than WSGI + sync on DB-heavy endpoints.

### 1.5 Progress in core

- **#35629 Implement async cursors**: step one opens a low-level API (`new_connection()` + `acursor()`). Making the whole ORM async comes after that.
- **Django 6.1 (2026-08) fetch modes**: introduced `FETCH_ONE` / `FETCH_PEERS` / `FETCH_RAISE`.
- **#37218**: documents that lazy relation access is sync-only. Using `FETCH_PEERS` in async raises `SynchronousOnlyOperation`. The discussion raised the need for `AFETCH_PEERS` / `afetch_{one,many}()`. -> **This is a gap Asyncopation can fill.**

---

## 2. Existing third-party landscape

### 2.1 Projects doing real async I/O

| Project | What it does | Limits |
|---|---|---|
| **django-async-backend** (Arfey) | psycopg3 async cursors, `async_atomic` (nested savepoints, async `on_commit`), most a-methods, `async for` | PostgreSQL only, ASGI only. No `prefetch_related`, `aiterator`, `arefresh_from_db`, related managers |
| **django-turbo-orm** | Builds SQL with Django's `Query`/SQLCompiler on top of django-async-backend and executes it directly on an `AsyncConnectionPool` | Alpha (0.2.0, 2026-01). PostgreSQL only. Performance claims (2-4x) without published methodology |

### 2.2 Async in name only (same limits as core)

- **django-async-orm** (rednaks): patches `async_*` methods onto models; internally delegates to threads. Effectively abandoned since 2023.
- **asgimod**: its author states it is a sync ORM wrapper.

### 2.3 Alternatives outside the Django ORM

- **Tortoise ORM**: a native async ORM with a Django-style API. It does not integrate with Django models, admin or migrations.

### 2.4 What sets Asyncopation apart

1. **MySQL support** (asyncmy). Every existing real-async implementation is PostgreSQL-only.
2. **Async fetch modes**: an async version of Django 6.1 fetch modes (lazy + automatic batch loading).
3. **Async `prefetch_related`**: the area every existing project left empty.

---

## 3. Decided direction

| # | Decision |
|---|---|
| 1 | Drivers: **psycopg3 (PostgreSQL) + asyncmy (MySQL)** |
| 2 | API: leave `objects` untouched and add an **`aobjects`** accessor (a descriptor, not a `Manager` - ADR-0006). Its value is a manager-level object over the default manager: manager methods are proxied, and async manager methods are written on an `AsyncObjects` subclass (ADR-0009) |
| 3 | Scope: support the core traits of the Django ORM, **lazy loading + eager loading** |
| 4 | End goal: make **the SQL generation path async-friendly** as well (defined in §4.4) |

Prerequisites: **Django 6.1+**, **Python 3.12+**, **ASGI only**

---

## 4. Core design

### 4.1 Principle: SQL generation stays Django's, execution goes async

```python
compiler = qs.query.get_compiler(using=qs.db)
sql, params = compiler.as_sql()  # pure SQL generation, no DB I/O
cur = await aconn.execute(sql, params)  # executed on an async driver
rows = await cur.fetchall()
# then port ModelIterable.__iter__ (apply converters -> Model.from_db)
```

- QuerySet building (`filter`, `order_by`, `select_related`, ...) is lazy and does no I/O, so it is reused as-is.
- The async layer intervenes **only at evaluation time**.

### 4.2 Connection ownership model (the project's central design)

- Manage per-request/per-task connections with **`contextvars`** instead of thread-locals.
- Pools: `psycopg_pool.AsyncConnectionPool` and the asyncmy pool.
- **The `asyncio.gather` problem**: child tasks copy the contextvars, so they share the parent's connection, and one psycopg connection cannot run queries concurrently.

| Strategy | Description |
|---|---|
| (a) lock | Serialize one connection with a lock. Safe, but no parallelism |
| (b) per-query borrowing | Outside transactions, borrow from the pool per query and return it |
| (c) transaction pinning | Pin a connection only inside a transaction |

-> **(b) + (c)** is the default, because it gives real parallelism. Accepted in ADR-0001: inside a transaction, use of the pinned connection from another task raises `ConcurrentQueryError` instead of being serialized.

### 4.3 Driver abstraction

The interface assumes two implementations from day one; PostgreSQL is implemented first.

```
AsyncDriver (protocol)                       AsyncDbConnection (protocol)
├── capabilities: Capabilities (frozen)      ├── fetch_all / execute / execute_many
├── open / close                             ├── stream(...) -> async context manager
└── connection() -> borrow                   └── begin / commit / rollback / savepoints
```

The driver behaves like Django's sync backend connection (values, rowcount semantics, session
setup) and translates exceptions to `django.db`; SQL shape stays with Django's `features`
(ADR-0003).

**Per-driver pitfalls**

| Item | PostgreSQL (psycopg3) | MySQL (asyncmy) |
|---|---|---|
| Binding | `AsyncConnection`'s default cursor binds server-side. Use **`AsyncClientCursor`** for Django compatibility (default; `OPTIONS["server_side_binding"] = True` switches to `AsyncCursor`, mirroring Django's sync backend) | `%s` placeholders, compatible |
| `RETURNING` | Supported | MySQL lacks it, so use `lastrowid`. MariaDB supports it, so branch. `bulk_create` pk return also branches |
| Server info | `pg_version` requires a connection | `mysql_server_data` etc. run real queries |
| Type conversion | Almost identical to Django's expectations | Django targets mysqlclient. asyncmy (PyMySQL family) may return different types for datetime/Decimal/JSON -> verified with differential tests |

### 4.4 Redefining "async SQL generation"

**`as_sql()` will not become `async def`.**

- SQL generation is CPU work with no I/O to await; making it async only adds coroutine overhead.
- The Expression/Lookup/Func tree calls `as_sql` recursively. Custom lookups in third-party packages and user code are all sync `as_sql`, so the ecosystem would break.

**Instead, two goals:**

1. **Guarantee zero sync I/O on the SQL generation path**
   - Build a **compile-only `DatabaseWrapper`** that never connects.
   - At startup, query server version/info asynchronously and inject it into the features/ops caches.
   - SQL generation is thereby fully decoupled from sync connection objects.
   - Some Django compilers re-resolve `connections[using]` (aggregate, update) - how they reach the
     compile-only wrapper is ADR-0008 (Accepted: a synchronous, scoped `connections[alias]` swap per compile call).
2. **Rewrite orchestration that mixes I/O and logic as async**
   - `Collector.collect` (runs queries while collecting cascade-delete targets)
   - `get_or_create`, `update_or_create`
   - `prefetch_related_objects`
   - Written as sans-I/O generator cores driven by one async runner, not `async def` copies (ADR-0007).
   - When a second core needs a conversion outside `compile_scope`, generalize `Convert` to carry its own callable so `engine/runner.py` no longer imports `_django.aggregation` (ADR-0007, Decision 1).

### 4.5 Lazy loading

Python attribute access cannot be awaited, so the approach is **explicit async accessors + a raising fetch mode by default** ([ADR-0010](../adr/0010-async-fetch-modes-afetch.md)).

```python
books = await Book.aobjects.filter(...).alist()  # aobjects defaults to FETCH_RAISE_PEERS
books[0].author  # not loaded -> FieldFetchBlocked (fail fast)
await books[0].afetch("author")  # AFETCH_PEERS: fills all peers with one query
books[1].author  # already filled, sync access OK
await afetch(books[0], "title", mode=AFETCH_ONE)  # free function; deferred fields too
```

- The default mode is `FETCH_RAISE_PEERS`: it raises like Django's `FETCH_RAISE` but tracks peers
  (`track_peers = True`), so Django's own `ModelIterable` / `RelatedPopulator` / fetcher
  propagation build the peers list `afetch()` batches over.
- `afetch(instance, name, /, *, mode=AFETCH_PEERS)` and the `AsyncFetch` descriptor
  (`afetch = AsyncFetch()`, `AsyncFetch.attach(Model)`) cover forward FK / one-to-one, reverse
  one-to-one, GenericForeignKey and deferred fields; one name, one level per call.

- Descriptors returning awaitables (`await book.author`) are **not adopted**:
  - the return type would depend on whether the relation is loaded;
  - `book.author.name` would break even when `select_related` already loaded it;
  - for reference, SQLAlchemy separated `awaitable_attrs` and `lazy="raise"` for the same reason.
- `afetch` follows the semantics of Django 6.1 fetch modes (`AFETCH_ONE` / `AFETCH_PEERS`): it returns or raises what the attribute access returns under `FETCH_ONE` / `FETCH_PEERS`; the objects it loads are `FETCH_RAISE_PEERS`.
- The fetchers' `fetch_one` / `fetch_many` do sync I/O in the middle, so they are ported as sans-I/O cores (ADR-0007); the peers path needs a **single-level prefetch core**, built in Phase 3 (#15) and extended to the whole of `prefetch_related_objects` in Phase 4 (#17). `Evaluate` requests and the by-id ContentType loads of the GFK fetch arrive with it; the natural-key ContentType priming shipped in #18 (`aprime_content_types()`, ADR-0012) and #15 extends its `_django.contenttypes` halves.
- Version pinning: the `django>=6.1.4,<6.2` pin, the ledger and the drift suite (with AST pins of every ported Django function, also run by the `django-main` canary); no per-version test matrix (ADR-0010 Decision 9).

### 4.6 Eager loading

| Feature | Difficulty | Approach |
|---|---|---|
| `select_related` | Easy | The compiler generates the JOIN and `RelatedPopulator` (pure Python) is reused; only execution is replaced |
| `prefetch_related` | Hard | Port `prefetch_one_level` to async: build querysets with the descriptor's `get_prefetch_querysets` (audited for hidden I/O: the GenericForeignKey variant queries ContentType on a cache miss) -> evaluate asynchronously -> reuse the assignment logic. Must support `Prefetch` objects, `to_attr`, nested lookups and GenericForeignKey |
| related managers | Medium | `author.book_set.filter(...)` is a lazy QuerySet, so an **`aq()` adapter** intervenes only at evaluation |

```python
from asyncopation import aq

books = await aq(author.book_set.filter(published=True)).alist()
```

`aq()` stays the adapter for related managers; the manager-level `aobjects` covers the default manager only (ADR-0009). A generic relation's descriptor looks its ContentType up synchronously before `aq()` runs, so a coroutine first fills Django's ContentType cache with `await asyncopation.aprime_content_types(...)` (ADR-0012, #18); the GenericForeignKey prefetch of #17 meets the same cache and reuses `_django.contenttypes`.

---

## 5. Test and benchmark strategy

### 5.1 Differential testing (the core of correctness)

- Run the same QuerySet **through the sync ORM and the async ORM** and compare the results.
- Generate QuerySet combinations (filter/annotate/order_by/select_related/slicing ...) with Hypothesis.
- Run on both PostgreSQL and MySQL - this also catches driver type-conversion differences.

### 5.2 Benchmarks

Compare the same endpoints in these configurations:

1. WSGI + sync ORM
2. ASGI + Django core async ORM (`sync_to_async`): a connection per request, and on PostgreSQL also with Django's pool
3. ASGI + Asyncopation

- Tool: k6 or locust
- Metrics: p50/p95/p99 latency, throughput, **DB connection count**, memory
- Scenarios: single lookup, parallel lookups with `gather`, N+1 (`afetch` peers vs `prefetch_related`), writes + transactions

---

## 6. Roadmap

| Phase | Content | Difficulty | Deliverable |
|---|---|---|---|
| 0 | **Test harness**: differential test runner, QuerySet generation strategies, async query capture, CI matrix | Medium | harness, CI |
| 1 | Driver abstraction + compile-only connection + `aq()` / `aobjects` read API (`alist`/`aget`/`afirst`/`acount`/`aexists`; `async for` on `aq()`) - PG -> MySQL. Refines the harness against the real implementation | Medium | first working version |
| 2 | `select_related`, `values` / `values_list` | Medium-low | |
| 3 | **`afetch` + a raising fetch mode by default (`FETCH_RAISE_PEERS`) + async peer loading** (flagship feature) | Medium-high | async fetch modes |
| 4 | Async port of `prefetch_related`, `aq()` adapter | High | |
| 5 | Writes (`acreate`/`asave`/`aupdate`/`adelete`), async `Collector`, `async_atomic`, `Signal.asend` integration | High | |
| 6 | Benchmarks, docs, first public release | Medium | README comparison table |

Tracking: each phase is a GitHub milestone and each roadmap item an issue -
[milestones](https://github.com/devgyurak/asyncopation/milestones).

> Phases 0-1 spend **most of their time on the test harness**. Phases 2-5 then become a loop of "add cases to the harness and make them pass", so the time invested here sets the pace for everything after.

### Phase 0 checklist (test harness)

- [x] Test model set (FK, O2O, M2M, reverse FK, GenericForeignKey, composite pk, self-referential FK, multi-table inheritance, many field types) - `harness/catalog`
- [x] Differential test runner: run the same QuerySet sync / async and compare results (instance fields, order, types) - `tests/support/differential.py`
- [x] Hypothesis QuerySet strategies (filter / exclude / order_by / select_related / slicing / annotate / reverse-FK editions / only() and defer() / values() and values_list() projections over Book, FieldZoo and expressions) - `tests/support/strategies.py`
- [x] Async query capture utility (async `assertNumQueries`, executed SQL log) - built on the driver instrumentation hook from Phase 1 (#9, PR #79; the hook is #4, PR #74 / #76): `asyncopation.testing.capture_queries()` / `assert_num_queries(n)`, and every differential compares query counts (except the driver-level comparisons, which run below the executors, and the compile-only differentials, which run no query); verified on PostgreSQL, MySQL and MariaDB, with the ADR-0005 savepoint parity check run through `async_atomic`
- [x] CI matrix: PostgreSQL / MySQL / MariaDB x supported Django versions (+ Django main canary)
- [x] E2E harness (uvicorn + harness site) and benchmark harness (micro + k6)

### Phase 1 checklist (first spike)

- [x] `alist` working with `as_sql()` + the async driver: `aq(qs).alist()` on PostgreSQL (#6, PR #65; on MySQL/MariaDB with the MySQL wrapper, #6, PR #68, and the asyncmy driver, #7a, PR #70)
- [x] Port `ModelIterable` logic (converters -> `Model.from_db`), plus the values / values_list / flat / named iterables (`engine.materialize`, #6, PR #65)
- [x] Detect paths that open a sync connection during `as_sql()` (record where `SynchronousOnlyOperation` is raised) - spike results in ADR-0008 (#29, ADR-0008 Accepted)
- [x] Compile-only `DatabaseWrapper` (PostgreSQL) + synchronous `compile_scope` swap (#3, ADR-0008); MySQL/MariaDB composed wrapper (`compile.mysql`, #6, PR #68; asyncmy driver, probe and engine registration #7a, ADR-0001 D8, ADR-0003)
- [x] Preload server info asynchronously -> inject into the compile-only connection (PostgreSQL; #5, ADR-0004; MySQL/MariaDB: the asyncmy driver's `open()` runs Django's `mysql_server_data` `SELECT` once and the pure probe reads it, #7a)
- [x] asyncmy driver (`drivers/mysql`): pool wrapper with acquire timeout and waiting counter, decoder shim, `FOUND_ROWS`, unbuffered streams, transactions and savepoints, driver-owned `execute_many`, Django's error mapping (#7a, ADR-0001 D8, ADR-0003); the read differential (`aq`, manager-level `aobjects`, the harness self-check with the field-zoo types) and e2e `/aopt` run on MySQL/MariaDB in #7a
- [x] Executors and connection ownership: `BorrowedExecutor` / `PinnedExecutor`, `ConcurrentQueryError`, broken-transaction state, `close()` waiting for pins and streams (#5, ADR-0001; `async_atomic` -> #19, pool sizing -> #8 (done: `max_size=10` stays, `docs/benchmarks.md`), hooks -> #4)
- [x] Driver query instrumentation hook (#4, ADR-0005): observers - `QueryEvent`, `asyncopation.observe()` scoped to a task tree, `add_observer()` / `remove_observer()`, fired at the executors' `_run`, zero-subscriber micro-bench (`hooks.*`) - PR #74; interceptors (`asyncopation.intercept()`, `add_interceptor()` / `remove_interceptor()`) and the bounded-queue `QueueObserver` - PR #76
- [x] hstore/citext type registration in the PostgreSQL driver when `django.contrib.postgres` is installed (#43, ADR-0003 Decision 2); `harness.pgcatalog`
- [x] Pin the asgiref version and `Local(thread_critical=True)` semantics `compile_scope` relies on in the drift suite (ledger `[[dependency]]` row, `asgiref>=3.13`; #49, ADR-0008)
- [x] First differential test passing (`tests/integration/test_harness_selfcheck.py::test_asyncopation_list_matches_sync`) on PostgreSQL, with `aget` / `afirst` / `acount` / `aexists` / `async for`, the `aobjects` descriptor and the sans-I/O runner with the `get_aggregation` / `has_results` cores (#6, PR #67; MySQL/MariaDB with the MySQL wrapper, #6, PR #68, and the asyncmy driver, #7a, PR #70)
- [x] Manager-level `aobjects` (ADR-0009): manager-only methods proxied and re-wrapped, async manager methods on an `AsyncObjects` subclass, coroutines a manager defines refused (#72)
- [x] Reproduce the same flow on asyncmy (#7a); acceptance (#7): the server-info probe builds `MySQLServerInfo` by keyword from the driver's `MySQLServerData`, the row of the exact `SELECT` Django's `mysql_server_data` runs, mapped by `_django.mysql.mysql_server_data_from_row` (ADR-0008 Decision 5, amended 2026-11-26; the source drift test pins the row indexes and the field order)
- [x] MySQL/MariaDB test and harness parity (#7b, PR #96): the executor, observer and interceptor integration tests run on every backend (`tests/integration/connection/test_executor_live.py`, `test_hooks_live.py`, `test_hooks_intercept_live.py` over `tests/support/live_backend.py`; ADR-0001 and ADR-0004 Validation amendments); every PostgreSQL-only driver and lifecycle test was classified as having a MySQL/MariaDB twin, being PostgreSQL-specific, or a gap, and the gaps are ported (the table is in the PR) (`tests/integration/mysql/`, `test_lifecycle_mysql.py`); `LifespanApp` wraps the harness site on every backend, with the e2e lifespan tests (a per-server database user counts the MySQL/MariaDB sessions) and CI's e2e job on PostgreSQL, MySQL and MariaDB; the k6 `asyncopation` config is no longer reported unavailable on MySQL/MariaDB (served with `--lifespan on`)
- [ ] MySQL/MariaDB follow-ups (#7b): the quiet-machine perf re-measurement of `mysqldriver.*` (#8; measured, but on a busy machine: `docs/benchmarks.md`); the cancelled-statement limit (maintainer decision 2026-11-30): the asyncmy driver does not stop a cancelled statement on the server (no `KILL`), accepted in 7a as a documented limit (ADR-0003 Decision 7); the opt-in `kill_on_cancel` (PR #109) stops it with a `KILL CONNECTION` sent by a background task of the driver on a connection of its own, after comparing the server's identity (behind proxies: #89), and ADR-0003 documents how many sessions a cancel leaves on the server; the stream item before `aiterator` makes streams public (#15) is decided and done in #7b PR 2a (PR #99, maintainer decisions 2026-12-01, 2026-12-05 and 2026-12-06): the outermost ROLLBACK with an unbuffered stream open discards the connection instead of draining it (one ROLLBACK event, as on PostgreSQL), a drain inside a transaction has no total bound unless the task is being cancelled (5 s then), the outermost ROLLBACK does not wait for another task's stream close and a COMMIT or savepoint waits for it with a guard (at most 5 s while cancelling), a broken pinned transaction is reported before a busy one on every backend, and after a body error only the statement time limit or `KILL QUERY` ending the drain keeps the connection (any other error loses a `begin()` transaction, whatever the cursor) (ADR-0001 Decisions 7 and 10b, ADR-0003 Decisions 2, 5 and 7, ADR-0005 Decisions 1 and 7, ADR-0011 Decisions 3, 4, 7, 8, 11 and 12 amendments); the reference cycle the drivers' error translation created (maintainer decision 2026-12-08) is fixed in #7b PR 2b (PR #101), with live tests on every backend and Python 3.12 and 3.14 with the cyclic GC off (ADR-0003 Decision 4 amendment)
- [x] Connection proxies and poolers validated, supported modes decided (#89): PgBouncer session and transaction mode measured - compose services (profile `proxy`, version-pinned `docker/pgbouncer/`), `ASYNCOPATION_DB_PROXY`, `make proxy-up` / `make test-proxy`, measurements in `tests/integration/proxy/` recorded in [`docs/proxy-measurements.md`](../proxy-measurements.md), stream cursor names with a per-process random token (PR 1); ProxySQL in front of MySQL and MariaDB measured the same way, with the `async_atomic` cases, which now also run behind PgBouncer: `make proxysql-up` / `make test-proxysql`, no driver change needed (PR 2); the supported modes and settings ([ADR-0015](../adr/0015-connection-proxies.md)), the README table and the CI job `proxy` (PR 2); RDS Proxy is not tested, a manual checklist says what to try

### Phase 2 checklist (select_related and values)

- [x] `values()` / `values_list()` / `flat` / `named` rows match the sync ORM on PostgreSQL, MySQL and MariaDB (MySQL/MariaDB since #7, PR #70; the iterables were ported in #6, PR #65): differential coverage of every FieldZoo column (PgFieldZoo hstore / citext on PostgreSQL), JSON key transforms, expressions (arithmetic, `Cast`, `TruncDate` / `TruncMonth`, aggregates per group), nullable join paths, re-chained projections, empty results, the argument `TypeError`s and the Django 6.1 `values_list(flat=True)`-without-a-field deprecation; snapshots now tell apart values that compare equal but read differently (Decimal exponent, float sign, tzinfo, dict key order); Hypothesis `zoo_projection_specs()` / `expression_projection_specs()` (#13) - `tests/integration/test_values_differential.py`, `test_values_before_io.py`
- [x] `select_related` instances match the sync ORM on PostgreSQL, MySQL and MariaDB (MySQL/MariaDB since #7, PR #70; `RelatedPopulator` is reused since #6, PR #65): differential coverage of other root models, reverse one-to-ones, NULL FKs, two branches, three levels over the composite-pk `BookEdition`, `Comment.content_type`, `FilteredRelation`, annotate / distinct / union, `select_related(None)`, the `FieldError` of unknown, many-to-many and reverse-FK names and the Django 6.1 deprecation of `select_related()` without arguments; new harness models `Category` (self-referential FK, NULL at the first or second level) and `Place` -> `Restaurant` (multi-table inheritance: the child, the child from its parent, the parent's FK from the child); `aobjects` on a multi-table child, the `NotSupportedError` / `TypeError` of select_related after a union / `values()`; Hypothesis `rooted_select_related_specs()` (#12) - `tests/integration/test_select_related_differential.py`, `test_select_related_before_io.py`
- [x] Location of Django deprecation warnings raised through `aq()` / `aobjects` decided: they point at an Asyncopation frame (the proxy for `select_related()` without arguments and a `%` alias, the compile step for JSONField `exact=None`, the `from_db()` binding for an override without `fetch_mode`), which is accepted and documented (ADR-0006 Decision 2 amendment, README); the file is pinned per path; patching Django's location helpers is deferred to #84; the instances of a `from_db()` override without `fetch_mode` now keep the raising fetch mode (#81) - `tests/unit/query/test_warning_location.py`, `tests/integration/test_warning_location.py`, `tests/integration/test_legacy_from_db_fetch_mode.py`

### Phase 3 checklist (async fetch modes)

- [x] Research Django 6.1 fetch-mode internals (four fetchers, single-level prefetch path, two spikes) and decide the `afetch()` shape, the `FETCH_RAISE_PEERS` default, the reuse/port split and the pinning consequences (#14, [ADR-0010](../adr/0010-async-fetch-modes-afetch.md))
- [x] `afetch()` / `AsyncFetch` with `AFETCH_ONE` / `AFETCH_PEERS`, `FETCH_RAISE_PEERS` by default, forward FK / O2O, reverse O2O, GenericForeignKey and deferred fields, the single-level prefetch core and `Evaluate` (#15); the MySQL/MariaDB stream item `aiterator` depends on is settled by #7b PR 2a (drop at the outermost ROLLBACK, unbounded drain while the transaction goes on; `aiterator` should close its stream in the task that iterates it, e.g. with `contextlib.aclosing`)
- [x] N+1 benchmark: `afetch` peers vs `prefetch_related` (#16): two queries each, against one per book for the loads one by one

### Phase 4 checklist (async prefetch_related)

- [x] Async port of `prefetch_related` (`Prefetch` objects, `to_attr`, nested lookups, every relation, GenericForeignKey through the ContentType cache halves of `_django.contenttypes`), run by every evaluation (#17)
- [x] `aq()` of related managers matches the sync managers on PostgreSQL, MySQL and MariaDB: reverse FK, many-to-many both ways, composite-pk reverse FK, empty and generic relations, every evaluator and filter chaining, unsaved instances, prefetched M2M and generic caches read without a statement; `aprime_content_types()` fills Django's ContentType cache on our executor, the cold-cache limits pinned (#18, [ADR-0012](../adr/0012-content-type-cache-priming.md))
- [x] `aprefetch_related_objects()` for objects that are loaded already (#131)
- [x] `raw()`: an `AsyncRawQuerySet` with `alist()`, `async for`, `prefetch_related()` and `using()` (#130, [ADR-0022](../adr/0022-raw-queries.md))
- [x] The rest of the read API: `aiterator` (streamed, a peers list and a prefetch per chunk), `alast`, `aearliest`, `alatest`, `acontains`, `aaggregate`, `ain_bulk`, `aexplain` (PR #103)

### Phase 5 checklist (writes and transactions)

- [x] `async_atomic` (nested savepoints, `durable`, rollback marking) and awaitable `on_commit` (sync or async callbacks, run after the pin returned its connection), cancellation rolling back and releasing the connection (#19, [ADR-0011](../adr/0011-async-atomic.md), Accepted; MySQL / MariaDB validated in #7, PR #70, where the integration suite runs unmarked; the MySQL/MariaDB behaviour of a statement cancelled inside a raw `pin()` with no transaction is a documented limit, ADR-0001 Decision 6c amended in #7, PR #70: the pinned asyncmy connection is closed, later statements raise `InterfaceError` and a later `begin()` breaks the executor; #19 landed with `pin()` internal, so the revisit condition carries over to any later public API that pins outside a transaction)
- [x] Async `Collector`: `aq(qs).adelete()` and `adelete(obj)` with every built-in `on_delete` rule, multi-table inheritance, `GenericRelation` and `pre_delete` / `post_delete` (#22, [ADR-0013](../adr/0013-async-collector-and-adelete.md))
- [x] Django's own writes inside an open block raise, its reads warn, `allow_django_connection()` lets them pass ([ADR-0016](../adr/0016-django-connection-guard.md))
- [x] `asave(obj)`, `acreate()` and `abulk_create()`, with `pre_save` / `post_save` and the async twin of a model's own `save()` (#20, #23, [ADR-0014](../adr/0014-async-writes.md))
- [x] `AsyncModel` (`obj.asave()`, `obj.adelete()`, `obj.arefresh_from_db()` on our connection) and `arefresh_from_db(obj)` (#120, [ADR-0019](../adr/0019-async-model.md))
- [x] `aupdate()`, `abulk_update()`, `aget_or_create()` and `aupdate_or_create()` with Django's race handling (#21, [ADR-0014](../adr/0014-async-writes.md) Decision 12)
- [x] `aadd()`, `aremove()`, `aclear()` and `aset()` of related managers, and `acreate()` and its relatives through a many-to-many manager, with `m2m_changed` (#129, [ADR-0021](../adr/0021-related-manager-writes.md))
- [x] Declared async versions of a project's own `save()`, `delete()`, QuerySet and manager methods, `SET(function)` and `on_delete` handlers (#132, [ADR-0023](../adr/0023-declared-async-overrides.md))

### Phase 6 checklist (benchmarks, docs, first release)

- [x] Release pipeline (#26): tag-driven workflow, version from the tag, versioning policy and CHANGELOG process (`docs/workflow.md` section 8), release-note categories
- [x] First release `0.1.0` (#26), 2026-12-26, on PyPI and GitHub
- [x] First PostgreSQL benchmark baseline (#8; from a busy machine, a quiet one is still missing), benchmark report (`docs/benchmarks.md`) and README comparison table (#24)
- [x] Relation loads build the `IN` list of a one-column key directly, with Django's SQL (#117)
- [x] Instances of a plain model are built without `Model.__init__` (#118, [ADR-0017](../adr/0017-plain-model-instances.md))
- [x] ASGI handler and Django's middlewares without a thread per request (#119, [ADR-0018](../adr/0018-asgi-handler.md))
- [x] `declare()` and `Param`: a query compiled once and evaluated with other values (#121, [ADR-0020](../adr/0020-declared-queries.md))
- [x] MySQL/MariaDB: borrows get a pooled connection in the order they asked (#115, ADR-0001 Decision 8)
- [x] Integration examples and adapters for django-modern-rest, django-ninja, django-bolt and adrf: `examples/api_frameworks`, `docs/guide/api-frameworks.md`; JWT authentication is still open (#127)
- [x] Free-threaded Python measured (`docs/free-threading.md`); not a supported version yet
- [x] User documentation (#25), MySQL setup notes (#37): the user guide in `docs/guide/` (English and Korean), a short README, tests that compile the examples and check links and public names

### 0.2.0 checklist

- [x] Oracle through python-oracledb (#157, [ADR-0024](../adr/0024-oracle-driver.md)): the compile-only wrapper (PR #163), the driver (PR #164), the reads (PR #165), the writes (PR #166), and E2E, the nightly run on Oracle 21, the guide and a benchmark (PR #167)
- [x] Tests that roll back: `RollbackTestCase` and `rolled_back()` (#158, PR #168, [ADR-0025](../adr/0025-test-rollback.md))
- [x] Authentication and database sessions on Asyncopation's connections (#159, [ADR-0026](../adr/0026-authentication-and-sessions.md)): sessions and their middleware in PR #171, the backend and `alogin()` in PR #173
- [x] Database passwords that change (#160, [ADR-0027](../adr/0027-changing-database-passwords.md))

---

## 7. Code to read first

| File | What to look at | Why |
|---|---|---|
| `django/db/models/sql/compiler.py` | `as_sql`, `execute_sql`, `results_iter`, `get_converters`, Insert/Update/Delete compilers | Where SQL generation and execution split |
| `django/db/models/query.py` | `ModelIterable.__iter__`, `_fetch_all`, `RelatedPopulator`, `prefetch_related_objects`, `prefetch_one_level` | Instance construction, eager loading |
| `django/db/models/fetch_modes.py` | Everything | Structure of Django 6.1 fetch modes |
| `django/db/models/fields/related_descriptors.py` | `fetch_one`, `fetch_many`, `get_prefetch_querysets` | Entry points for lazy/eager loading |
| `django/db/backends/base/base.py`, `postgresql/base.py`, `mysql/base.py` | `DatabaseWrapper`, `async_unsafe`, server info queries | Connection lifecycle, hidden I/O |
| `django/db/transaction.py` | `Atomic` | savepoints, `on_commit` |
| `django/db/models/deletion.py` | `Collector` | Cascade-delete orchestration |

Also read: the django-async-backend source and its `UPSTREAMING.md`, and the core patch for ticket #35629.

---

## 8. References

- Django ticket #35629 - Implement async cursors: https://code.djangoproject.com/ticket/35629
- Django ticket #37218 - Document that lazy relation access is synchronous only: https://code.djangoproject.com/ticket/37218
- Django 6.1 fetch modes docs: https://docs.djangoproject.com/en/6.1/topics/db/fetch-modes/
- Django 6.1 release notes: https://docs.djangoproject.com/en/dev/releases/6.1/
- django-async-backend: https://github.com/Arfey/django-async-backend
- django-turbo-orm: https://pypi.org/project/django-turbo-orm/
- django-async-orm (wrapper family): https://github.com/rednaks/django-async-orm
- Django forum - Asynchronous ORM discussion: https://forum.djangoproject.com/t/asynchronous-orm/5925
