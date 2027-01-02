# Architecture

Status: Phase 1 in progress. The driver layer and the registry/lifecycle (`setup()` / `close()`,
`LifespanApp`, the server-info probe; #5) are implemented for PostgreSQL (psycopg3) together with
the recording driver, and so are the executors (borrowed/pinned connection ownership, #5), the first
read path (`aq(qs)`: `alist`, `aget`, `afirst`, `acount`, `aexists`, `async for`; #6, and
`alast`, `aearliest`, `alatest`, `acontains`, `aaggregate`, `ain_bulk`, `aexplain`, `aiterator`; the
manager-level `aobjects`: the same evaluators except `async for`, #72) and the query observers and
interceptors (`observe`, `intercept`, `QueueObserver`; #4, ADR-0005), the async query capture built
on them (`asyncopation.testing.capture_queries` / `assert_num_queries`; #9, ADR-0005 Decision 7),
transactions (`async_atomic`, `on_commit`; #19, ADR-0011) and deletes (`aq(qs).adelete()`, `adelete(obj)`; #22,
ADR-0013); the MySQL/MariaDB (asyncmy) driver and its server-info probe (#7a) are
implemented as well, and the read path, the manager-level `aobjects`, the transactions, the deletes,
the executors, the observers and interceptors and the ASGI lifespan run on MySQL and MariaDB like
on PostgreSQL (the same differential, integration and e2e suites; #7b).
ADR-0001..0007 are Accepted (ADR-0001, 0002, 0003, 0004, 0005, 0006 and 0007 carry implementation
amendments); ADR-0008 is Accepted (scoped `compile_scope` swap). ADR-0009 (manager-level
`aobjects`, Accepted, implemented in #72) partially supersedes ADR-0006 Decision 3.
ADR-0010 (async fetch modes, Accepted; #14) decides `afetch()`, the `FETCH_RAISE_PEERS` default that
partially supersedes the `FETCH_RAISE` of ADR-0006 Decisions 2 and 4 and of ADR-0009 Decision 4,
which Django fetcher code is called or ported, and amends ADR-0007 (`Evaluate` / `BatchSize` in
Phase 3). #15 implements it in stacked PRs: `aq()`, `aobjects` and the engine-built clones apply
`FETCH_RAISE_PEERS` (`_django.fetch_modes`), so the instances of one evaluation are peers (the mode is set once an
instance is constructed: code in `__init__`, `pre_init` / `post_init` or a `from_db()` override before
`super().from_db()` returns sees `FETCH_ONE`, and a lazy load there raises `SynchronousOnlyOperation`, ADR-0010 Decision 1's
mark), and `afetch()` loads forward
foreign keys / one-to-ones, reverse one-to-ones, generic foreign keys (with the ContentType rows a cold cache misses) and deferred fields (with the nested loads of the keys a relation reads) on PostgreSQL, MySQL, MariaDB and Oracle.
ADR-0019 ([`AsyncModel`](adr/0019-async-model.md), #120): `query.model.AsyncModel` puts Django's names
`asave()`, `adelete()` and `arefresh_from_db()` in front of `Model`'s and hands over to the same functions; `_django.overrides` finds
a model's own methods, `_django.refresh` is the port of `refresh_from_db`, `query.refresh` its entry.
ADR-0015 ([connection proxies](adr/0015-connection-proxies.md), #89) decides which proxies are
supported with which settings; the driver detects none.
ADR-0020 ([declared queries](adr/0020-declared-queries.md), #121): `declare(queryset)` keeps the compiled statement of a
QuerySet for each alias and transaction state and runs only the preparation of the `Param` values again; a query whose SQL may
change for another reason is compiled every time.
ADR-0016 ([Django's own connection inside an open block](adr/0016-django-connection-guard.md)): `configure()` puts a
check in front of every statement of Django's connections (`_django.guard` hooks it in through `connection_created`,
`connection.django_guard` decides, `connection.statements` reads the keywords). Inside an open block of the same alias a write or a row
lock raises `TransactionEscapeError`, a read warns, `allow_django_connection()` lets both pass. In tests an alias that `rolled_back()` holds, and those of a `RollbackTestCase`
class, count like one with an open block, in the whole process (ADR-0025 Decision 8);
there the session store refuses that synchronous code loads or deletes a session (`refuse_session_use()`, ADR-0026 Decision 4). It originates no statement
and reads no `django.db.connections`.
ADR-0017 ([instances of a plain model](adr/0017-plain-model-instances.md), #118): the materializer builds the
instances of a model without `__init__` / `from_db` / `__setattr__` overrides, `pre_init` / `post_init` receivers or special field
descriptors directly (`_django.instances`); every other model goes through Django's `from_db`.
ADR-0018 ([an ASGI handler that starts a thread only when a request needs one](adr/0018-asgi-handler.md), #119):
`asyncopation.asgi.get_asgi_application()` returns `_django.handler.ASGIHandler`. It loads eight of Django's middlewares as subclasses
that run on the event loop (`_django.middleware`) and calls `response.close()` in the request's thread (`_django.threads`, through
Django's own adapter) only when synchronous code ran there or a foreign receiver, a cache or a closer needs it.
ADR-0026 ([authentication and database sessions](adr/0026-authentication-and-sessions.md), #159): `SESSION_ENGINE = "asyncopation.sessions.db"`. `_django.sessions` marks the class and
tells the session middleware of the handler whether a store may be saved on the event loop: only our store itself, with Django's model, manager and serializer and no receiver.
`_django.client` is Django's `AsyncClient` with the middlewares of the handler, for tests that roll back.
`asyncopation.auth` has the backend for `AUTHENTICATION_BACKENDS` and `alogin()`. Hashes are made in a thread by `_django.passwords`; `_django.last_login` takes the place of Django's receiver of `user_logged_in`,
which leaves the write to `alogin()` while that is running; `_django.user_model` serves the system check.
ADR-0027 ([database passwords from a function](adr/0027-changing-database-passwords.md), #160): `DATABASES[alias]["ASYNCOPATION"]["password"]`
is an async function awaited for every connection a driver opens (pool, probe and `kill_on_cancel`), with a per-borrow timeout; its `str` result
wins over `PASSWORD` and over a password in `OPTIONS`. `drivers/passwords.py` is vendor-neutral: it checks the function (only a real `async def` or
async `__call__`, not a synchronous function marked with `inspect.markcoroutinefunction`) and its result (`latin1` on MySQL/MariaDB too), wraps an
error in the private `PasswordCallError` so that no driver library translates it, marks it so `is_disconnect()` returns `False`, and keeps the last
PostgreSQL error without frames as the cause of the pool's `PoolTimeout` (a failed PostgreSQL startup forgets it before cleanup and closes to completion despite cancellation; a startup timeout captures the active
call's timeout as the cause before closing). Password errors are shown by class only in logs (including robust `on_commit()` hooks, the database session store, and a record filter in `connection.password_logs`, installed only when a database has a password function, on Asyncopation's loggers and Django's request/security/dispatch/task loggers, also for `django.security.<class>` child loggers created later; it wraps the process-wide `logging` record factory and `makeLogRecord`, which `configure()` reinstalls if another library replaced them) and in `lifespan.startup.failed`. `ASYNCOPATION["engine"]` names the
canonical engine beside a project backend in `ENGINE`; an invalid value is reported by type only, `AliasConfig.engine_name` stays canonical for the
engine factory, compile wrapper and rollback traits, and `django.contrib.gis` engines stay refused. A `functools.partial` subclass with a synchronous `__call__` and a callable proxy forwarding an async `__code__` are refused; an independently cancelled future or a `CancelledError` the function raises while our task is not cancelled becomes an `OperationalError` with it as cause (on a PostgreSQL pool startup or borrow, as the cause of the `PoolTimeout`). No configuration `repr()` or log shows the
password.
ADR-0011 ([`async_atomic` and `on_commit`](adr/0011-async-atomic.md), #19) is Accepted and implemented
(see [Transactions](#transactions)); it amends ADR-0001 Decisions 7 and 10b, ADR-0003 Decision 7
and ADR-0007 Option D and Decisions 1 and 5.
ADR-0013 ([async `Collector` and `aq(qs).adelete()`](adr/0013-async-collector-and-adelete.md), #22)
is Accepted; it amends ADR-0001 Decision 3, ADR-0002 Decision 2, ADR-0007 Decisions 1 and 3 and
ADR-0011 Decisions 1, 7 and 8, partially supersedes ADR-0009 (Decision 3 step 4, question 5 and a
Validation item, for the queryset-only `delete` / `adelete`), clarifies ADR-0006 Decision 1 and
points ADR-0005 Decisions 6 and 7 to #97 (the scoped hooks in a Context coroutines share; fixed there:
the hooks keep their registrations per Context, as `pin()` does).
ADR-0012 ([ContentType cache priming](adr/0012-content-type-cache-priming.md), #18) is Accepted and
implemented: `aprime_content_types()` fills Django's ContentType cache on our executor so that
`aq()` of a generic relation works in a coroutine.
The plan behind it: [design/plan.md](design/plan.md). Decisions: [adr/](adr/).

## The split

```
QuerySet building (Django, lazy, no I/O)      filter() / order_by() / select_related() ...
            |
            v
SQL generation (Django compiler, sync, CPU)   compiler.as_sql() on a compile-only connection
            |
            v
Evaluation (Asyncopation, async I/O)          driver.execute() -> converters -> Model.from_db
```

`as_sql()` and the expression tree stay synchronous (ecosystem compatibility, no I/O to await).
Everything that touches the network is async and lives in our layers.

## Layers

Imports may only point downwards. Enforced by import-linter (`[tool.importlinter]` in
pyproject.toml) and `tools/guards` (see [.agents/rules/architecture.md](../.agents/rules/architecture.md)).

| Layer | Package | Responsibility | May not |
|---|---|---|---|
| - | `asyncopation.errors` | public exceptions of our own (`ConcurrentQueryError`, `SyncEvaluationError`); imports nothing (an import-linter contract keeps it free of `asyncopation` layers, a subprocess import test of Django and the drivers), so `import asyncopation` stays light; re-exported at the package root | import anything |
| 11 | `asyncopation.apps` | Django `AppConfig` (entry module: nothing imports it; `ready()` calls `connection.configure()`; [ADR-0004](adr/0004-lifecycle-and-registry.md)) | - |
| 11 | `asyncopation.asgi` | `get_asgi_application()`: Django's ASGI entry point with our handler (entry module: nothing imports it; [ADR-0018](adr/0018-asgi-handler.md)) | - |
| 10 | `asyncopation.testing` | `capture_queries()` / `assert_num_queries(n)` built only on the public observer API (a task-tree scope, Django 6.1 counting; [ADR-0005](adr/0005-instrumentation-hooks.md) Decision 7), recording driver (`RecordingDriver`, with `Capabilities` / `ExecResult` re-exported); `AsyncClient` (ADR-0026); `rolled_back()` and `RollbackTestCase` ([ADR-0025](adr/0025-test-rollback.md)): a driver in front of the real one, which holds one connection with an open transaction and turns the borrowers' transactions into savepoints | use executors, drivers or monkeypatching to capture |
| 9 | `asyncopation.auth` | `auth.alogin()`, and `auth.backends.ModelBackend`: Django's backend, whose async methods run the same queries through `aq()` and save a new hash with `asave()` ([ADR-0026](adr/0026-authentication-and-sessions.md)). Beside `asyncopation.sessions`, neither knows the other. The package imports no model, `auth.backends` those of Django's auth app | hold a statement of its own; hash a password |
| 9 | `asyncopation.sessions` | `sessions.db.SessionStore`: Django's database session store, whose async methods compose `aq()`, `asave()`, `adelete()` and `async_atomic` ([ADR-0026](adr/0026-authentication-and-sessions.md), #159). A project names it in `SESSION_ENGINE`; `testing` is above it, `query` below | hold a statement of its own |
| 8 | `asyncopation.query` | public facade: `aq()`, `AsyncObjects` (`aobjects`), `AsyncRawQuerySet` (`raw()`; [ADR-0022](adr/0022-raw-queries.md)), `declare()` / `Param` (`query.declared`; ADR-0020), evaluation methods ([ADR-0006](adr/0006-public-api-attachment.md); the manager-level `aobjects`: [ADR-0009](adr/0009-async-manager-level-aobjects.md)); `query.contenttypes.aprime_content_types` (re-exported lazily by the package root, never imported by `asyncopation.query` itself) plans with `_django.contenttypes`, evaluates with `engine.evaluate.evaluate_list` and fills Django's ContentType cache ([ADR-0012](adr/0012-content-type-cache-priming.md)) | fall through to Django's `sync_to_async` methods |
| 7 | `asyncopation.relations` | the writes of Django's related managers, `aadd()`, `aremove()`, `aclear()`, `aset()` and the many-to-many `acreate()` family (`relations.many`, `relations.reverse`; `relations.api` tells the managers apart), composed of the entry functions of `writes` and `deletion` ([ADR-0021](adr/0021-related-manager-writes.md), #129) | port what `writes` or `deletion` has |
| 6 | `asyncopation.deletion` | async `Collector` as two sans-I/O cores, a collect core that builds an immutable deletion plan and a delete core that executes it with the engine's write requests ([ADR-0013](adr/0013-async-collector-and-adelete.md), #22) | - |
| 6 | `asyncopation.writes` | `asave(obj)`, `acreate()`, `abulk_create()`, `aupdate()`, `abulk_update()`, `aget_or_create()`, `aupdate_or_create()`: the save core, the bulk cores and their entry functions (`writes.api`); beside `deletion`, neither imports the other ([ADR-0014](adr/0014-async-writes.md), #20, #21) | - |
| 5 | `asyncopation.fetch` | `afetch()` and the `AsyncFetch` descriptor (`AFETCH_ONE` / `AFETCH_PEERS`; `fetch.api`), the per-fetcher sans-I/O cores (`fetch.forward`: forward FK / O2O and the MTI parent link, `fetch.reverse`: reverse O2O, `fetch.field`: deferred fields, the `refresh_from_db` subset and the batched `in_bulk`, `fetch.generic`: generic foreign keys) and `aprefetch_related_objects()` (`fetch.related`); the `FETCH_RAISE_PEERS` default itself lives in `_django.fetch_modes`, because `engine` and `query` apply it too ([ADR-0010](adr/0010-async-fetch-modes-afetch.md)) | - |
| 4 | `asyncopation.engine` | `CompiledQuery`, materializer via `results_iter(results=...)`, sans-I/O runners `run_core` and `run_scopeless_core` ([ADR-0002](adr/0002-pipeline-contracts.md), [ADR-0007](adr/0007-sans-io-ports-and-django-boundary.md)); the `Evaluate` / `BatchSize` / `InScope` requests and the `prefetch_related` core (`engine.prefetch`, run by every evaluation and by the many-path of `fetch`, #17), `engine.iterate` (`aiterator()`), `engine.raw` (`raw()`, [ADR-0022](adr/0022-raw-queries.md)), `engine.declared` (a statement kept for other values; `_django.params` puts them in), `engine.deferred` (deferred attnames of several instances in one query), `engine.content_types` (the ContentType rows the generic foreign key loads read on a cold cache) and `engine.cores.get_core` (`QuerySet.get` as a scopeless core) that `fetch` uses ([ADR-0010](adr/0010-async-fetch-modes-afetch.md), #15); the write requests (`ROWCOUNT` `Execute`, `Atomic`, `MarkForRollbackOnError`, `SendSignal`, `Returning`, `Scopeless`) and the write cores of `engine.write` (raw DELETE, `delete_batch`, the minimal UPDATE, `update_batch`) that `deletion` and `writes` use ([ADR-0013](adr/0013-async-collector-and-adelete.md), #22), with `Returning` and the INSERT ([ADR-0014](adr/0014-async-writes.md), #20) | import the public facade |
| 3 | `asyncopation.transaction` | `async_atomic`, savepoints, awaitable `on_commit`: sans-I/O cores (`transaction.core`, ported from `Atomic`) driven by the layer's own loop (`transaction.atomic.drive`) against the pinned executor ([ADR-0011](adr/0011-async-atomic.md)); the internal `mark_for_rollback_on_error` that the engine's `MarkForRollbackOnError` request uses ([ADR-0013](adr/0013-async-collector-and-adelete.md), #22) | - |
| 2 | `asyncopation.connection` | executors (borrowed/pinned), registry keyed by `(alias, loop)`, lifecycle, ASGI lifespan wrapper, hooks, the check on Django's connections ([ADR-0001](adr/0001-connection-ownership.md), [ADR-0004](adr/0004-lifecycle-and-registry.md), [ADR-0005](adr/0005-instrumentation-hooks.md), [ADR-0016](adr/0016-django-connection-guard.md)) | - |
| 1 | `asyncopation.drivers` (internal, experimental) | `AsyncDriver` protocol, `Capabilities`, psycopg3 / asyncmy / python-oracledb implementations, the vendor-neutral password function (`drivers/passwords.py`, ADR-0027) ([ADR-0003](adr/0003-driver-contract.md)) | know about models |
| 1 | `asyncopation.compile` | compile-only `DatabaseWrapper` (`CompileOnlyMixin` + per-backend composition: `compile.postgresql` and `compile.mysql` (MySQL / MariaDB, composed without mysqlclient) and `compile.oracle` (Oracle, #157, [ADR-0024](adr/0024-oracle-driver.md)), imported lazily; frozen `ServerInfo` / `PostgreSQLServerInfo` / `MySQLServerInfo` / `OracleServerInfo`) and the synchronous `compile_scope` that swaps it into `connections[alias]` for one compile call ([ADR-0008](adr/0008-compile-only-wrapper-reachability.md)) | do I/O, contain `async def`, `await` inside a scope |
| 0 | `asyncopation._django` | sole importer of non-public Django APIs, split per backend; `_django.transaction` re-exports only Django's `TransactionManagementError` (the one name of `django.db.transaction` guard A101 lets through); `_django.connections` is the only module allowed to touch `django.db.connections` (the `swapped` context manager only, imported by `compile/scope.py` only; guard A102); `_django.apps` is the one place that asks which apps are installed (`is_installed`; read by `connection.engines` at `configure()` for the contrib.postgres flag, ADR-0003 Decision 2, and by `_django.contenttypes` before its one gated import of `django.contrib.contenttypes.models`); `_django.contenttypes` holds the pure halves of the ContentType cache priming (`manager`, `plan_natural_keys` ported from `get_for_models` without the creation, `plan_all`, `fill` through `_add_to_cache`; ADR-0012, and the by-id / by-model lookups of the generic foreign key loads, ported from `get_for_id` / `get_for_model`, ADR-0010 Decision 7); `_django.generic` holds the pure halves of the generic foreign key fetcher (ADR-0010 Decision 7); `_django.postgresql_adapters` holds Django's adapter helpers for the psycopg driver (imported by `drivers/postgresql` only; guard A104); `_django.oracle` re-exports the Django Oracle pieces `compile/oracle.py` composes (they import `oracledb` through Django); `_django.mysql` re-exports the Django MySQL pieces `compile/mysql.py` composes and also holds what the asyncmy driver ported from `mysql/base.py` (integrity codes, isolation levels, the server-data `SELECT` and its row mapping, version parsing, `typecast_time`), imported by `drivers/mysql`; `_django.managers` tells a QuerySet method Django copied onto a manager from one the manager defines (the shared `manager_method` code object) and reads `_default_manager` for `aobjects` (ADR-0009 Decision 6); `_django.prefetch` holds the pure halves of `prefetch_related`, the ported `get_prefetch_querysets` of every relation included (ADR-0010 Decision 6); `_django.fetch` holds the pure halves of the relation fetchers (the dispatch `resolve`, `live_peers`, each `__get__` split around `fetch()`, the `fetch_one` assignments with ADR-0010 Decision 8's re-checks, `deferred_read` / `LoadAttname`, which turn a deferred attname Django would read into a nested load); `_django.release` reads `django.__version__` for `AFTER_6_1`, which the ports ask that differ on Django's next minor (ADR-0010 Decisions 2, 5 and 9); `_django.deferred` holds the pure halves of the deferred-field fetcher (`DeferredAttribute.__get__` split around `fetch()`, `_check_parent_chain`, the `refresh_from_db(fields=[attname])` subset and the flat `in_bulk` branch, with Decision 8's re-checks) (ADR-0010 Decisions 2, 4 and 8); `_django.fetch_modes` holds `FETCH_RAISE_PEERS`, the `FetchRaise` subclass that tracks peers, `is_raising` and `attribute_name` (the attribute the `afetch()` note names) (ADR-0010 Decision 1) ([ADR-0007](adr/0007-sans-io-ports-and-django-boundary.md)) | import anything from `asyncopation` |

## Evaluation pipeline

```
QuerySet -> compile (sync) CompiledQuery -> execute (async) rows -> materialize (sync)
            engine + compile               connection + drivers      compiler.results_iter(results=...)
```

A `raw()` query has no compile step: `engine.raw` runs the application's SQL with `execute`, whose answer has the column names, and `_django.raw` builds the instances.

Implemented for `alist` (#6, PR #65): `engine.compiled.compile_query` (inside `compile_scope`,
`as_sql()` once on a Query clone, `compile_copy`, so overlapping evaluations of one QuerySet never share it; `ResultKind.MULTI` / `EMPTY`), `engine.execute.execute_multi` (one `fetch_all` on the
current executor, trimmed to `col_count` for `extra(select=...)`; EMPTY does no I/O),
`engine.materialize.materialize` (the ported post-execute iterable code over
`results_iter(results=[rows])`) and `engine.evaluate.evaluate_list`, which resolves the alias once
(`queryset.db` runs the database routers; compile and materialize reuse it through
`CompiledQuery.alias`), opens it first (the compile-only wrapper needs its server info, so a
`.none()` QuerySet still opens the pool) and reads `pinned` just before compiling. The key names of
`values()` rows are read before `as_sql()` (`CompiledQuery.values_names`).
Materialization runs outside `compile_scope`: converters, `from_db_value` and `Model.from_db` must
not see the compile-only wrapper (ADR-0008 Decision 2), which the integration tests check by
counting sync connection attempts. A `from_db()` override that does not accept `fetch_mode`
(deprecated in Django 6.1) is bound without the mode by Django; `_django.query` wraps that binding
(root and `select_related` populators) so its instances still get the QuerySet's fetch mode
(ADR-0006 Decision 4, #81). A None a `from_db()` override returns is passed through without
becoming a peer: the materializer skips it at the root, and the populators of a model that
overrides `from_db()` get a ported `RelatedPopulator.populate` with the same guard (#15).

Beyond `alist` (#6, PR #67): `engine.runner` is the sans-I/O runner (`Compile`, `Execute` and
`Convert` requests, `run_core(core, alias)`: it opens the alias, resolves the executor and the
compile-only wrapper, and runs every synchronous stretch of the core, every `Compile` and the
core's `close()` (failed or cancelled runs only; an error it raises is attached to the original
exception as a note and never replaces it) inside `compile_scope`; `Convert`, the conversion of
an aggregation row, runs outside it like the materializer);
`run_scopeless_core(core)` (#15, ADR-0007 Decision 1 amendment of #14) drives the cores that yield
only `Evaluate(queryset)` (answered by `evaluate_list` on the QuerySet's own alias: its result list,
instances or `values()` rows; the routers run per request, so one run may use several aliases) and
`BatchSize(alias, fields, count)` (answered after `ensure_driver(alias)` with `bulk_batch_size` of
that alias's compile-only wrapper `ops`, read through `_django.query.bulk_batch_size`) and
`InScope(alias, call)` (`call(wrapper)` inside that alias's `compile_scope`, for Django code that
reads the connection while it builds a query, #17); it takes no
alias and runs the core's synchronous stretches and its `close()` outside `compile_scope`, because
they call user managers, routers and model code, which must see Django's real connection registry;
it refuses `Compile` / `Execute` / `Convert` with `TypeError`, and `run_core` refuses `Evaluate` /
`BatchSize` / `InScope` the same way, so the two kinds of core cannot be mixed. Same throw / close / note
contract as `run_core`.

`engine.prefetch.prefetch_core(instances, *lookups, mode=None, refuse_select_for_update=False)` is Django's
`prefetch_related_objects` (#17, ADR-0010 Decision 6): string lookups, `Prefetch` /
`GenericPrefetch`, `to_attr`, nested lookups, forward and reverse foreign keys and one-to-ones,
many-to-many both ways, generic foreign keys and `GenericRelation`, and the lookups the related
managers' QuerySets add (a reverse foreign key's and a one-to-one's run inside the level's
`Evaluate`, before the back pointers are set, as in Django). `evaluate_list` runs it for the lookups of the QuerySet it evaluates, so
`alist()`, `aget()`, `afirst()` and every `Evaluate` prefetch; it fills the QuerySet's result cache only
after the lookups are loaded, so a concurrent `alist()` never sees rows half prefetched and a failed
or cancelled prefetch leaves the QuerySet unevaluated. `afetch()`'s many-path runs the same core for
one relation, and `aprefetch_related_objects()` (`fetch.related`, #131) for instances the caller has. Each level is split at `list(rel_qs)` (one `Evaluate`; a generic foreign key: one per
content type, each after its ContentType's on a cold cache, `_django.generic`); the halves before and
after it are in `_django.prefetch` (the preparation loop, `get_prefetch_querysets` of each relation, the
assignment). Before Django's code would load something instance by instance, the core loads it once
for the level: deferred key attnames (`engine.deferred.load_keys_core`) and the ContentTypes of a
generic relation. The ordering of a sliced `Prefetch` QuerySet and the match values of a many-to-many
need the connection and run as `InScope` requests. The assignment skips an instance whose relation
was cached, or whose key changed, during the await, and the next level then descends to what the
instances hold (ADR-0010 Decision 8). `alist()` and `afetch()`
pass `mode=FETCH_RAISE_PEERS` for every loaded object (Decision 3); without `mode` the core keeps
Django's propagation, which the three-way differential compares. A prefetcher Django does not
define and a descriptor subclass that overrides a ported method raise `NotImplementedError` before
their level's query, and a concrete field named as the last part of a lookup raises Django's
`ValueError` without being loaded.

`engine.iterate.iterate(queryset, chunk_size)` is `aiterator()` (ADR-0002 Decision 4, ADR-0001
Decision 7): it compiles once, opens one executor stream and materializes, then prefetches, one
chunk at a time, so the peers of an instance are its chunk; the result cache is neither read nor
filled. On a pinned executor with `prefetch_related` lookups it opens no stream and fetches every row
first, because the stream would keep the connection the prefetch needs.

The remaining reads are built from the halves in `_django.reads` (`last`, `earliest` / `latest`,
`contains`, `aggregate`, `explain`: the checks and the QuerySet or Query to evaluate) and
`_django.in_bulk` (the whole of `in_bulk`, also used by the deferred-field loads) and run by
`engine.read` over the same evaluation and cores (`explain_core`, `in_bulk_core`).

`fetch.api.afetch(instance, name, /, *, mode=AFETCH_PEERS)` resolves the fetcher on the class
(`_django.fetch.resolve`, `isinstance` against Django's descriptor classes), answers the paths that
need no query (a cached relation, a null key, a value cached on an MTI ancestor, an unsaved parent,
the MTI parent `AFETCH_ONE` builds from the child's columns; a loaded field, the MTI parent chain)
without any core, and otherwise drives one core on `run_scopeless_core`. Where Django's `__get__`
would read a deferred attname (a relation's key, the parent's `to_field` value of a reverse
one-to-one, the parent chain's link), the pure halves return `LoadAttname` instead: `afetch()` loads
that field with the call's mode first and runs `__get__` again from its start (ADR-0010 Decision 2's
nested loads; on the many-path after `prepare_objects`, for the first missing peer whose key is
deferred); after the requester's own key load whose write-back covered the relation's field (its
loop processed it: not concrete, or loaded by that refresh; a parent-chain link's write-back
included), the relation cache entry that write-back left (a `select_related` base manager's or a
`post_init` handler's copy)
is taken off the instance, as Django's single pass never sees it, and put back only when the call
then raises while the relation is uncached and the key unchanged; a write-back that did not cover
the field leaves the cache alone (a relation another task cached meanwhile is kept), and one that
did replaces or clears it, as `refresh_from_db` does, so the relation is loaded again. A deferred field is loaded by `fetch.field`: `fetch_many_core` asks for the batch size
(`BatchSize`) and evaluates one `values_list("pk", attname)` QuerySet per batch, `fetch_one_core`
runs the `refresh_from_db` subset's `get()` and its write-back (which replaces or clears the
relation caches it covers even when another task set them during the await, ADR-0010 Decision 8's
exception; the value is then read through the class attribute, so `FileDescriptor` wraps it). For a relation: `fetch_many_core` (the prefetch core over the live
peers whose relation is missing) when `AFETCH_PEERS` finds more than one live peer, else
`fetch_one_core` (one `get_core`; the project's own `aget()` or `ain_bulk()` is an `Await`). The statements run on `current_executor` of the QuerySet's alias.
After the many-path, or a one-path load that assigned, the cache is read as Django's `__get__` reads
it after `fetch()`; when another task changed the instance's key during the await (the load then
left it uncached, or that task cached a relation for the new key), or cached the relation during a
one-path load (which then does not assign), `__get__` runs again with the same mode, and its
pre-checks serve a cached relation, null check included, without a query (Decision 8). The forward
one-path drops the no-row `DoesNotExist` of its `get()` in those two cases instead of raising it for
a key the instance no longer has. Every object it loads is `FETCH_RAISE_PEERS` once constructed (Decision 3). A related
model whose base manager selects for update is refused on both paths wherever a query would load it
(`NotImplementedError`; an MTI parent built from the child's columns runs none and is not refused):
Django's `get()` reads the alias's features there, which no scopeless request answers (Django
itself raises `TransactionManagementError` outside `atomic` and runs inside it); when the relation's
key is deferred, the refusal follows its nested key statement, as Django loads the key before it
evaluates that QuerySet. A base manager's own `prefetch_related` lookups run as in Django (#17). So is a subclass of
Django's relation descriptors that overrides a method the port replaces (`get_object`, `fetch_one`,
`fetch_many`, `get_prefetch_querysets`), which the ported logic would bypass, and a nested load whose
attname's class attribute is no `DeferredAttribute` (Django would call that descriptor; refused
before that nested load's I/O, named after the relation or field asked for, ADR-0010 Decision 2). A deferred field's
one-path and many-path re-check the field and the pk after the await (a value another task wrote is
kept; a re-keyed peer stays deferred, a re-keyed instance is loaded again; the one-path writes back
nothing, as one unit, in those cases) and refuse, before any I/O, a base manager that selects for
update, a `DeferredAttribute` subclass that overrides
`fetch_one`, `fetch_many` or `_check_parent_chain`, and an `ImageField` with dimension fields
(ADR-0010 Decisions 2 and 8). The Django functions it ports or calls
as they are are pinned by their AST (`tests/support/ported_drift.py`).
The write requests (#22, [ADR-0013](adr/0013-async-collector-and-adelete.md) Decision 7) are
served by `run_core` only (`run_scopeless_core` refuses them): `Execute` of a `ROWCOUNT` statement
(`ResultKind.ROWCOUNT`, a `DeleteQuery` or `UpdateQuery`; the compile stage reads no `col_count` /
`has_extra_select` for it) is answered by `ExecResult.rowcount`, `None` for an EMPTY statement;
`Atomic(core, savepoint)` and `MarkForRollbackOnError(core)` carry a nested core, which a nested
`run_core` on the same alias drives inside `async_atomic` or the transaction layer's
`mark_for_rollback_on_error` (it marks the pinned `async_atomic` state only for the task that owns
the pin), so the nested run sees the block's pinned executor and compiles with
`autocommit=False`, and an exception leaving it leaves the block before it is thrown into the
outer core; `SendSignal(signal, sender, named)` is answered by `Signal.asend` outside
`compile_scope`, like `Convert`; `Scopeless(core)` drives a nested scopeless core with
`run_scopeless_core`, outside the scope (ADR-0014 Decision 6). `Await(call)`, which both runners serve, awaits code of the project in the task of
the run, outside the scope (ADR-0023 Decision 10). `engine.write` holds the write cores: `raw_delete_core`
(`QuerySet._raw_delete`), `delete_batch_core` (`DeleteQuery.delete_batch`, 100 pks per
statement), `update_core` (`SQLUpdateCompiler.execute_sql(ROW_COUNT)`: the pk `SELECT` of
`pre_sql_setup` is a request only when it does I/O - MTI ancestor updates, or several tables on
MySQL - and the UPDATE is then compiled from a copy on which Django's `pre_sql_setup` returns
early; the ancestor UPDATEs follow), `update_batch_core` and `update_queryset_core` (the execution
part of `QuerySet.update`, inside `MarkForRollbackOnError`). Their Django halves are in
`_django.update` and `_django.deletion`.

Declared async versions (#132, [ADR-0023](adr/0023-declared-async-overrides.md)): `_django.versions` holds the marks (`async_override` on a method,
`async_version_of` for a function) and finds the version of a method in a list of classes, or raises the refusal that names the way out. `_django.create.version_layer`
gives a write its layers in Django's order (generated related manager, manager class, QuerySet class, port), and `aq_base()`, `asave_base()` and `adelete_base()` go on
behind the class the call is written in, as `super()` does: `versions.next_version` finds the class by the code of the calling frame, or takes the one named with `behind=`, and looks for the next version behind it.
The read methods have the same layers (#147, Decision 11): `_django.own_reads` first compares the methods of the class with Django's, which is all that a plain QuerySet costs, and
asks `version_layer` only when one differs. The deferred keys that a prefetch or a write loads with one query refuse a class with its own `get()`. The calls that Django makes inside a read (`get()` of `earliest()`, `afetch()` and `arefresh_from_db()`, `exists()` of `contains()`,
`in_bulk()` for deferred fields) go through `own_read`; in a core they are an `Await`.
Overrides of `_fetch_all()`, `__iter__()` and the like are skipped for the rows of a query, without an error: `_django.own_iteration` finds them for the system check `asyncopation.W004` (#195).

Saving (#20, [ADR-0014](adr/0014-async-writes.md)): `asave(obj)` first refuses, when called, a model whose
own `save()` or whose override of a step of it the port would skip; a model with an `asave()` marked by
`@async_override` is handed to that method. Otherwise `_django.save.plan` is `Model.save` up to
`save_base` (outside any scope), and `writes.save.save_core`, driven by `run_core` on the alias of the save, is `save_base`: `SendSignal`
(`pre_save`, only while it has receivers), the statements in `Atomic(savepoint=False)` for a multi-table model and in
`MarkForRollbackOnError` otherwise, `SendSignal` (`post_save`). An INSERT, and an UPDATE that returns
rows, is one `Returning(query, fields)` request: compiled in the scope (Django's INSERT compiler calls
`Field.pre_save()` there), executed, and its rows converted outside it (`_django.returning`; on MySQL the
row is `lastrowid`). Any other UPDATE is `update_core`. Before a stretch that reads a deferred
field, a `Scopeless(core)` request loads it (`writes.deferred`). `acreate()` builds the instance as
`QuerySet.create` or the related manager's `create` does (`_django.create.create_target`; the wrapper keeps
the manager it was given) and saves it the same way. `abulk_create()` is `writes.bulk.prepare_core`
(scopeless: the options, the `_order` query) and `insert_all_core` (the batches). `abulk_update()` (#21) has
the same two halves: `prepare_updates_core` (the batch size, the deferred fields it reads, the `CASE`
expressions of `_django.update.bulk_updates`) and `update_all_core` (one `update_queryset_core` per batch in
an `Atomic`); `aupdate()` is that core alone. `aget_or_create()` and `aupdate_or_create()` are no cores: they
run the model's `asave()`, so `writes.api` composes `evaluate_get`, `async_atomic` and the save as Django's
methods do.

Relations (#129, [ADR-0021](adr/0021-related-manager-writes.md)): `aq(book.tags).aadd(...)` asks `relations.api` which of Django's three generated
manager classes it wraps, and gets a checked call that is not started yet. `relations.many` and `relations.reverse` follow Django's methods with
`async_atomic`, `writes.api` (`bulk_create`, `update`, `asave`), `deletion.api` and `SendSignal` for `m2m_changed`; the synchronous stretches between
two statements are in `_django.relations`. Afterwards the wrapper takes a new QuerySet from its manager.

Deletion (#22, [ADR-0013](adr/0013-async-collector-and-adelete.md)):
`AsyncQuerySet.adelete()` first looks, when called, at a QuerySet class that overrides `delete` (a soft delete the port would bypass): its declared
async version is called, and without one, or with a `_raw_delete` of its own, the class is refused (`NotImplementedError`). Otherwise it calls
`deletion.api.delete_queryset`, Django's `QuerySet.delete`: the preamble
(`_django.deletion.delete_query_of`: Django's checks, the write alias, no ordering, no
`prefetch_related` lookups), then two cores around an immutable `deletion.plan.DeletionPlan`.
`deletion.collect.collect_core` (driven by `run_scopeless_core`, because it builds QuerySets
through `_base_manager` and runs routers and model code) is `Collector.collect`: every QuerySet
truthiness is an `Evaluate`, `get_del_batches` a `BatchSize`, the RESTRICT check an `Evaluate`,
CASCADE a `yield from`; the related QuerySets drop the base manager's `prefetch_related` lookups,
the rows of a PROTECT / RESTRICT relation are loaded whole (not `.only()`: they end up in the
error), a fast-delete QuerySet whose class overrides `_raw_delete` is refused, and so is a `SET_NULL` /
`SET(value)` relation whose QuerySet class overrides `update` without a declared async version; the built-in handlers are recognised by `_django.deletion.classify_on_delete`
(identity, `SKIP_COLLECTION`, the `SET(...)` closure's shape) and run inline. The function of `SET(function)`, a function as the default of a
`SET_DEFAULT` field and custom handlers are code of the project: the core calls them between two requests, or yields `Await` for the async version that
`@async_version_of` declared; a handler gets a `RecordingCollector`, whose calls the core carries out afterwards
([ADR-0023](adr/0023-declared-async-overrides.md)). A private field with its own `bulk_related_objects` raises `NotImplementedError`. All of this is before any write. The parents of multi-table children are taken from the children (cached, or
built from their columns) or loaded with one `Evaluate` per batch, never read through the
descriptor; a `GenericRelation`'s ContentType comes from `engine.content_types`.
`collect_instance_core` is the same for one instance (`deletion.adelete(obj)`, which calls a model's own marked `adelete()` and refuses an own
`delete()` without one when it is called), whose deferred key
fields it loads first (`engine.deferred`). `CollectorState` in `_django.deletion` is the
Collector without I/O. `deletion.delete.delete_core` (driven by `run_core` on the plan's alias) is
`Collector.delete`: the single-object fast path in `MarkForRollbackOnError`, otherwise one
`Atomic(savepoint=False)` with `SendSignal` (`pre_delete` / `post_delete`, yielded only while the
signal has live receivers for the model, checked per instance: ADR-0013 Decision 5) and the write cores of
`engine.write`. The entry function resets the pks after the run returned. `Model.aobjects` has no
`delete` / `adelete` (queryset-only, as on Django's managers; `_django.managers.is_queryset_only`,
checked on the manager's class before the blocking tables, so a manager property of a blocked name
never runs; partially superseding ADR-0009 Decision 3 step 4), and
`adelete()` on the wrapper of a manager itself (`aq(Model.objects)`) raises `AttributeError`.
`engine.cores` holds the cores of `Query.get_count` / `has_results` / `get_aggregation`, whose
Django-side halves are ported without their I/O in `_django.aggregation` (split at the I/O seam,
ADR-0007 Decision 5), and `get_core`, `QuerySet.get` as a scopeless core (one `Evaluate`, or an `Await` of the declared `aget()` of the class; with a
`NoRow` as `missing`, no row returns one instead of raising `DoesNotExist`; the pure halves
`get_clone` / `get_limit` / `get_result` / `does_not_exist` in `_django.query`, shared with
`engine.read` and `fetch.forward`);
`engine.read` follows `QuerySet.get` / `first` / `count` / `exists` (result-cache
shortcuts, the `MAX_GET_RESULTS` bound, the `select_for_update` limit read from the compile-only
wrapper's `features`). `asyncopation.query.AsyncObjects` is the `aobjects` descriptor (not a Django
`Manager`); its value is a manager-level object bound to the accessed model's default manager
([ADR-0009](adr/0009-async-manager-level-aobjects.md)): `model` / `name`, then the subclass's own
methods, then the evaluators, then the blocking tables of `query/queryset.py`, then the manager. A
QuerySet method Django copied onto the manager goes straight to `aq(manager)` (recognised by the
shared `manager_method` code object, `_django.managers`); a name the manager defines is proxied,
its QuerySets re-wrapped, a returned manager (any `BaseManager`) re-bound, and coroutines, async generators and
awaitables it defines or returns refused (`NotImplementedError`).

Stage contracts: [ADR-0002](adr/0002-pipeline-contracts.md). Ported orchestration (prefetch,
`Collector`, `get_or_create`) is written as generators that yield requests and is driven by one
async runner in `engine` ([ADR-0007](adr/0007-sans-io-ports-and-django-boundary.md)). The research
behind these decisions: [design/software-architecture.md](design/software-architecture.md).

## Invariants

1. No thread hops: no `sync_to_async`, threads or executors in `src/`. There are two exceptions, allowed by the maintainer.
   The first, of 2026-12-24 (ADR-0018 Decision 4): the ASGI handler sends what may block to the request's thread
   through Django's `adapt_method_mode`, as Django's handler does. Our queries never use it. Only `_django.handler` and `_django.middleware` may use it,
   and `_django.passwords` (import-linter, A106). The second, of 2026-12-28 (ADR-0026 Decision 3): `_django.passwords` checks a password with Django's `acheck_password()`,
   which does so in a thread, and makes an outdated hash again in the request's thread. Only `auth.backends` may import it, and no other module may name a function that hashes (A107).
2. No Django sync connection/transaction machinery in `src/`. There are three exceptions: the
   synchronous `compile_scope` swap of `connections[alias]` in `_django.connections` (ADR-0008; no
   `await` inside), the read-only `configured_databases()` in the same module (ADR-0008 D6, #5a),
   and the re-export of Django's `TransactionManagementError` in `_django/transaction.py`
   (ADR-0007 D5, #5b).
3. Only `drivers/` imports psycopg / asyncmy / oracledb.
4. `compile/` never performs I/O; server info is injected by `connection/`. The compile-only wrapper is
   visible through `connections[alias]` only inside a synchronous `compile_scope` (ADR-0008).
5. Every non-public Django import is recorded in [django-api-ledger.toml](django-api-ledger.toml)
   (A201), lives only in `asyncopation._django` (A203) and is still present in the pinned Django
   (drift test; ADR-0007). Every private Django attribute accessed directly is a ledger
   `[[attribute]]` entry protected by the same drift test. A third-party package whose runtime
   behaviour we rely on without importing it (asgiref `Local`, ADR-0008) is a `[[dependency]]`
   row: the drift test requires the installed version to equal its `verified_against`.
6. Results are identical to the sync ORM on PostgreSQL, MySQL, MariaDB and Oracle (differential tests; what is different on Oracle: ADR-0024 Decision 10).

## Drivers

`drivers/base.py` holds the `AsyncDriver` / `AsyncDbConnection` protocols and the frozen value
types; `drivers/errors.py` ports Django's `DatabaseErrorWrapper` mapping
(its functions drop every reference to the error they raise, so a dropped error frees the caller's
frames at once: ADR-0003 Decision 4). A driver connection
behaves like Django's sync backend connection ([ADR-0003](adr/0003-driver-contract.md)). `discard()` closes one, also
under a statement of another task; only `rolled_back()` needs it:

- **PostgreSQL** (`drivers/postgresql`): `psycopg_pool.AsyncConnectionPool` created `open=False` and
  opened in `open()`; every physical connection gets Django's adapters template (via
  `_django/postgresql_adapters.py`), `client_encoding`,
  isolation level, `TimeZone` and `assume_role`; rows are tuples. Cursor selection mirrors Django:
  by default `AsyncClientCursor` and, for streams, `ClientCursorMixin` + `AsyncServerCursor`; with
  `OPTIONS["server_side_binding"] = True` `AsyncCursor` / psycopg's `AsyncServerCursor`. Named
  cursors are `scrollable=False` and `withhold` outside transactions. Their names
  (`_asyncopation_curs_<process token>_<n>`) carry a per-process token read from `os.urandom` and
  renewed after `fork()`, so two processes behind one transaction-pooling proxy practically never
  share a cursor name (64 random bits; a collision is improbable, not impossible) (issue #89).
  The SQL shape difference stays in the compile-only wrapper's `features.uses_server_side_binding`.
- **Pool options.** `OPTIONS["pool"]` accepts `None`, `True`, `False` or any mapping of
  `psycopg_pool` `AsyncConnectionPool` keyword arguments (`min_size`, `max_size`, `timeout`,
  `max_lifetime`, ...). `None`, `True` and `False` all mean "use the defaults"
  (`min_size=1`, `max_size=10`, ADR-0001 Decision 8): the async side always
  pools, a deliberate divergence from Django, where `pool=False` means no pool, and the driver
  ignores `CONN_MAX_AGE`. Other types, unknown keys, `close_returns` unless it is exactly `False`,
  and the keys `name`, `configure`, `kwargs`, `conninfo` and `open` (the driver passes those itself)
  are rejected with `ImproperlyConfigured`; `OPTIONS["cursor_factory"]` (not a pool key) is still
  rejected by name. `min_size` and `max_size` must be integers (`max_size` may be `None`),
  `max_waiting` an integer >= 0, `num_workers` an integer >= 1, and `timeout`, `max_lifetime`,
  `max_idle` and `reconnect_timeout` an `int` or `float`; a `bool` is never accepted for any of
  them. `connection_class` is allowed only as a subclass of `psycopg.AsyncConnection` - the key must
  be absent otherwise, and `None` is rejected like any other bad value; any other callable value is
  rejected too (sync hooks do not fit an async pool). An explicit `check=None` switches the
  `CONN_HEALTH_CHECKS` check off. A size the user gives is never corrected (a missing `max_size`
  defaults to `max(10, min_size)`), so `min_size > max_size` is not fixed up: `psycopg_pool`'s
  builtin `ValueError` is raised from `open()` before any connection is made (an explicit exception
  to ADR-0003 Decision 4, which covers database errors; this is a configuration error). Side effect: Django's own sync backend reads the same key and would
  also enable *its* sync pool for that alias (`CONN_MAX_AGE` must then stay 0, otherwise Django
  raises `ImproperlyConfigured`). With `CONN_HEALTH_CHECKS` true the driver passes
  `psycopg_pool`'s `check_connection` (one extra round trip per borrow, as in Django's pool).
- **Password functions (all drivers).** `DATABASES[alias]["ASYNCOPATION"]["password"]` holds an async
  function (`async def` or an object whose `__call__` is one) called with the alias for every connection
  a driver tries to open: the probe, pool members and `kill_on_cancel` on MySQL/MariaDB. A synchronous
  function (including one marked with `inspect.markcoroutinefunction`) and a dotted path are refused at
  configuration. `drivers/passwords.py` wraps each call in `asyncio.timeout` with the borrow timeout,
  requires a `str` result that fits in `latin1` on MySQL/MariaDB, and carries an exception in the private
  `PasswordCallError` so a driver library cannot translate it (`asyncmy` turns `OSError` into
  `OperationalError(2003)`, for example); each driver raises the function's own error object, which
  `is_disconnect()` recognises as no lost connection. On MySQL/MariaDB a login deadline
  (`OPTIONS["connect_timeout"]`, default 10 s) bounds each probe and `min_size` connection in `open()` from
  TCP and TLS through the greeting, login, session setup queries and the probe `SELECT`; it also covers
  `init_command`, an intended difference from Django, whose `connect_timeout` stops after the handshake.
  A fresh adapter around the `ASYNCOPATION["password"]` function is used for each login attempt, pauses
  that deadline during the call and clears the deadline afterwards (the pool `timeout` still limits it; an
  `OPTIONS["password_creator"]` call is counted); the pool keeps the original function for later borrows.
  Outer-deadline expiry raises Django's `OperationalError(2013)` with a `Lost connection to MySQL server`
  message, maps through an asyncmy error so `is_disconnect()` is true, and clears the library frames of the
  timeout and the cancellation behind it; asyncmy's own TCP/TLS timeout (2003) and a caller's cancellation or
  enclosing `asyncio.timeout` propagate unchanged. A failed or cancelled attempt aborts the transport of the
  connection it was opening (the probe keeps the aborting close through its `SELECT`, so a cancelled read
  inside asyncmy aborts before it clears `_transport`) and of every connection already in the pool (no 30 s
  TLS close_notify wait), closes the pool and leaves the driver retryable. On PostgreSQL the pool worker calls the function;
  the last error is kept without frames as the cause of the `PoolTimeout` a timed-out borrow maps to
  `OperationalError`, and is cleared by the next success, `close()`, and a failed or cancelled startup
  (which forgets before cleanup, closes despite cancellation, and captures the active call's timeout as the
  cause of a startup timeout before closing). Each opened pool has a `PasswordFunction` of its own; closing the pool stops it, which ends
  the calls under way, so no worker of psycopg_pool logs in after it and the pool of asyncmy can close. A cancellation or deadline that the function catches still counts. A MySQL/MariaDB pool is created empty and warmed up with the
  pool handle in hand, so a failing or cancelled warm-up closes already-opened sessions, also when cancellation
  arrives during its shielded cleanup (waits up to 5 s, then cancels the drain and awaits its cancellation before closing what remains abruptly); a hanging later warm-up is
  `OperationalError` with the named cause. The function wins over `PASSWORD` and over a password in `OPTIONS`;
  `OPTIONS["password_creator"]` (MySQL/MariaDB) and `OPTIONS["access_token"]` or a credential-bearing
  `NAME` connect string and a URL of another scheme than `tcp`/`tcps` (Oracle) are refused beside it. Configurations hide the password from `repr()`,
  a login that fails gives up the local variables of the library's frames, which Django's HTML error report would show,
  and no log carries it; `LifespanApp` reports a password failure by class name only.
- **MySQL / MariaDB** (`drivers/mysql`, asyncmy; one ENGINE, `django.db.backends.mysql`, for
  both): `settings` ports Django's `get_connection_params` (`charset=utf8mb4`,
  `CLIENT.FOUND_ROWS`, isolation level default `read committed`, `OPTIONS` validated against
  `asyncmy.connect`) and the decoder shim (`TIME` -> `typecast_time`, zero dates -> `None`; every
  other value equals mysqlclient's); connections are autocommit, a transaction is `BEGIN` /
  `COMMIT` with autocommit left on (when the server ends it by itself - a deadlock rollback, a DDL
  implicit commit - the driver switches the session to `SET autocommit = 0` until `commit()` /
  `rollback()` / release, like Django's sync backend; after an error reply one `DO 0` refreshes
  asyncmy's stale status flags), session setup rides on a composed `init_command` (the user's,
  then `OPTIONS["sql_mode"]` quoted, then `SET SQL_AUTO_IS_NULL = 0` when the server needs it,
  then the isolation level). Parameters asyncmy cannot escape are converted (`list` -> tuple, a
  set of strings -> one comma-joined string like mysqlclient, `bytearray` / `memoryview` ->
  `bytes`, `int` / `float` / `Decimal` subclasses -> their quoted `str()`, like mysqlclient) and,
  under `NO_BACKSLASH_ESCAPES` and in every charset but UTF-8 and latin1, the driver renders `bytes`, nested strings
  and unknown types itself. Server errors keep mysqlclient's Django classes (`_ERRNO_CLASSES` for the seven errnos
  where asyncmy differs). A failed `COMMIT` / `ROLLBACK` / autocommit restore and errno 2014
  discard the connection (PostgreSQL keeps it after a failed `COMMIT`). In a
  UTF-8 or latin1 session without `NO_BACKSLASH_ESCAPES` a top-level `bytes` parameter is a `_binary'..'` literal
  (nested in a sequence it is a plain literal as with mysqlclient; `_binary X'..'` in every other session), so comparing it with a character column is binary (mysqlclient: plain
  literal); after an introducer the statement already has (`_binary %s`, what Django writes for a
  `BinaryField` value) there is no second one; a true `OPTIONS["binary_prefix"]` is rejected. Every string the caller supplies is
  checked against the connection's charset before any I/O (a lone surrogate, also U+DC80, is a
  `UnicodeEncodeError`), non-finite floats (`-inf` too) are a
  `ProgrammingError`, and only the exact types `tuple`, `list`, `set` and `frozenset` are
  containers, as in mysqlclient. `execute_many` is owned by the driver: it rewrites `INSERT` /
  `REPLACE ... VALUES (...) [ON DUPLICATE ...]` into multi-row statements of at most 64 KiB (the
  rule is adapted from asyncmy, Apache-2.0), runs anything else once per set, and prepares,
  checks, formats and encodes the whole batch before the first statement, so a client error
  applies nothing (mysqlclient's per-row loop applies the rows before it). The intended
  differences from Django's sync path are listed in ADR-0003 Decision 5. asyncmy's pool has no
  acquire timeout or waiter count and does not serve waiting tasks in order, so `driver.py` wraps
  `acquire()` in `asyncio.timeout` (`OperationalError`), puts a first-come-first-served
  `asyncio.Semaphore(max_size)` in front of it (ADR-0001 Decision 8), counts acquires in progress as
  `waiting` and bounds `close()`
  (it ends the waiting borrows, then `wait_closed()`, then `terminate()`). Streams use an unbuffered `SSCursor` (a buffered cursor
  with `DISABLE_SERVER_SIDE_CURSORS`, which reads its result set when it runs; its close reads
  only a call's further results, under the same bounds, and is never discarded at once: past
  its bound it is abandoned too). An early exit drains
  the rest: inside a transaction with no total bound (the transaction needs the connection; one
  WARNING on the `asyncopation.drivers.mysql` logger past 5 s), outside one and while the task is
  being cancelled for at most 5 s, after which the connection is discarded (inside a transaction
  with a disconnect-class `OperationalError`, the transaction lost); a drain that fails with no
  body error raises the error, keeping the connection when the server reported it; after a body
  error only the statement time limit or `KILL QUERY` (3024 / 1969 / 1317) keeps the connection and any
  transaction, and any other error (a deadlock may have ended the transaction; a lock wait
  timeout is lost too) discards the connection and, inside a `begin()` transaction, raises the
  same disconnect-class error, whatever the cursor (a buffered cursor, `DISABLE_SERVER_SIDE_CURSORS`,
  reads a call's further results when it closes; in a transaction opened with SQL the connection is
  discarded without raising) - an
  error-code list, not a status refresh: asyncmy's status flags go stale once the session runs
  with `autocommit = 0`.
  `rollback()` with a stream whose rows may be unread discards the connection instead of
  draining it, so the driver reports
  `Capabilities.rollback_discards_open_streams` when it streams unbuffered and the pinned executor
  passes an `async_atomic` block's outermost ROLLBACK before it closes the streams (ADR-0003
  Decision 5, ADR-0001 Decision 7); streaming buffered it does not, so that ROLLBACK closes the
  streams first and waits for another task's close. A slow consumer can hit the server's `net_write_timeout`. A cancelled
  statement makes asyncmy close the connection (a reconnect; the driver does not stop the
  statement on the server, ADR-0003 Decision 7). With `ASYNCOPATION["kill_on_cancel"]` it does:
  `kill.py` holds a worker task and one connection outside the pool that send `KILL CONNECTION` for
  every borrow that ended with its connection closed, after comparing the server's identity. `atomic_execute_many` is `False`.
  The pool is configured in `DATABASES[alias]["ASYNCOPATION"]["pool"]` (`min_size`, `max_size`,
  `timeout`, `max_waiting`, `max_idle`: idle seconds before a connection is replaced), not in
  `OPTIONS`, because Django's MySQL backend forwards every `OPTIONS` key to `MySQLdb.connect`
  (ADR-0001 Decision 8). `open()` also runs Django's `mysql_server_data` `SELECT` once on its
  first direct connection and exposes the frozen `MySQLServerData` through the optional
  `SupportsServerData` protocol (ADR-0003 Decision 2). Each connection attempt of `open()` (the probe
  and each of the `min_size` connections, the latter constructed directly as an asyncmy `Connection`
  under one deadline each and appended to `Pool._free`, with `Pool._minsize` set to `min_size`) has its
  own `OPTIONS["connect_timeout"]` deadline, raised by the `asyncio.timeout` of the caller's task; the
  probe keeps the aborting `close` override through its `SELECT`. A failed or cancelled login or a failed
  warm-up aborts the asyncmy transports at once (no TLS close_notify wait) and closes what was opened
  through `_close_pool()`.
- **Oracle** (`drivers/oracle`, python-oracledb in Thin mode, [ADR-0024](adr/0024-oracle-driver.md); the integration
  and the E2E tests run on Oracle 23 for every pull request and on 21 every night, #157). `_django/oracle_params.py` holds Django's own cursor class, which prepares statements and parameters and sends nothing;
  `cursor.py` puts it around a cursor of an `AsyncConnection` and fetches LOB columns with their rows, as text and bytes. `session.py` is one
  physical connection and its cancel rule: each call runs in a task of its own, a cancel gets 0.5 s, then the connection is closed. `pool.py` is a
  small pool, because python-oracledb's cannot drop a connection at once. A transaction is autocommit switched off, which sends nothing.
  `RETURNING ... INTO` comes back through variables among the parameters and is given as rows. Reading the configuration refuses Thick mode,
  another minor version of python-oracledb and `OPTIONS["use_returning_into"] = False`, so `setup()` skips such an alias; `open()` checks the first two again. Each new connection resolves the host name with a blocking call of python-oracledb.
- **Open fails fast.** `open()` first connects once directly, so bad credentials or a failing
  `assume_role` raise the same Django exception as the sync backend and leave no pool behind;
  only then is the pool opened (the pool object is built earlier, without I/O, only to validate
  its sizes).
- **Capabilities** (PostgreSQL): the driver owns them. The direct connection of `open()` provides
  `server_version` from its startup parameters (no query) and the driver builds the frozen
  `Capabilities`; `driver.capabilities` is the single owner of runtime facts and is available
  only while the driver is open (`RuntimeError` before `open()` and after `close()`). The
  ADR-0004 probe (once per alias) reads `driver.capabilities` instead of running a second source of
  truth, and the registry builds the alias-level server info from it. For MySQL/MariaDB the
  asyncmy driver's `open()` runs Django's `mysql_server_data` `SELECT` once on its first direct
  connection (ADR-0003 Decision 2), builds `Capabilities` from the same `VERSION()` string and
  exposes the frozen result through the optional `SupportsServerData` protocol; the probe is still a
  pure synchronous function (no query) that reads `driver.server_data` and builds `MySQLServerInfo`.
  The once-per-alias probe takes the first successfully opened driver's
  `driver.capabilities` (`server_version` is loop-independent) and is retried if that open fails.
- Connections are in autocommit outside `begin()`; a connection returned mid-transaction is rolled
  back, and (PostgreSQL) a failed `COMMIT` restores autocommit; on MySQL / MariaDB a failed
  `COMMIT`, `ROLLBACK` or autocommit restore discards the connection (the session may still be
  inside a transaction, and a retry would commit implicitly). Cancellation (PostgreSQL): a statement
  cancelled in autocommit is cancelled on the server and rolled back (the connection is discarded
  when its state is unknown). Inside a transaction (autocommit off) or while a stream is open the
  connection is **discarded**: a held cursor survives a rollback, and a silent rollback would
  continue in a new implicit transaction. On MySQL / MariaDB a cancelled statement discards the
  connection (asyncmy closes the socket and sends no `KILL QUERY`) and, without `kill_on_cancel`,
  keeps running on the server;
  a write outside a transaction may commit (ADR-0003 D7), and inside a `pin()` with no open
  transaction a later statement on the closed pinned connection raises `InterfaceError` (a later
  `begin()` there breaks the executor) (ADR-0001 6c). (PostgreSQL) A stream still open when the
  borrow ends is `CLOSE`d on release (the connection is discarded if `CLOSE` fails); on MySQL /
  MariaDB release closes it by draining its rows, and discards the connection if that fails or takes
  longer than 5 s; while another task is still closing a stream of the connection, whatever the
  cursor (the pin exit's
  wait for that close was cancelled), release aborts the connection at once instead of reading it
  too, so it never goes back to the pool in use (ADR-0003 D5 (e)). (PostgreSQL) A `CLOSE` that fails when a stream ends inside a transaction (e.g.
  its cursor vanished with a savepoint rollback) raises (as Django does), mapped to `django.db` per
  ADR-0003 D4 (Django leaves it unmapped), unless an earlier error is already propagating (the
  failed cursor is forgotten only when the error is `InvalidCursorName` or the cursor is not held; a
  held cursor stays tracked and `reset()` closes it after the rollback); in autocommit it is
  swallowed and release retries it. A disconnected connection is closed so the pool replaces it. A
  released connection wrapper, and any stream iterator it handed out, raise `InterfaceError` when
  used afterwards.
- `connection_created` is **not** sent for driver connections. With `django.contrib.postgres`
  installed (read at `configure()`), `open()` reads the hstore/citext OIDs once on its first
  connection and every connection registers the handlers from them without I/O (ADR-0003
  Decision 2); the OIDs are not refreshed until the next `close()` / `open()`. The recording driver (`asyncopation.testing.RecordingDriver`) implements the same
  protocol with queued results and a statement log for unit tests (its connections also raise
  `InterfaceError` after the borrow ends); `Capabilities` and `ExecResult` are re-exported from
  `asyncopation.testing`.
- `asyncopation.drivers` is **internal and experimental** (no stability promise); the supported
  public surface for driver-level tests is `asyncopation.testing`.

## Connection ownership

Per-query borrowing outside transactions, pinning inside `async_atomic`; use of a pinned
connection from another task raises `ConcurrentQueryError`:
[ADR-0001](adr/0001-connection-ownership.md).

Implementation (`asyncopation.connection.executor`, internal; used by `async_atomic` and the
engine): both executors implement the `Executor` protocol (`alias`, `pinned`, `fetch_all`,
`execute`, `execute_many`, `stream`) on driver-level types only. `BorrowedExecutor` runs
`ensure_driver` -> `statement_started` (no `await` between) -> `driver.connection()` -> statement ->
release -> `statement_finished` (in `finally`, also on cancellation); a stream holds the connection
and the in-flight count until it ends. `pin(alias)` (an async context manager) borrows one connection,
counts as one in-flight unit for its whole lifetime, records the owner task and registers a
`PinnedExecutor` in a contextvar *mapping* (alias -> executor, replaced never mutated, and a block exit removes only its own entry from the
current mapping; no counter lives in a contextvar because gathered children copy the context). The owner also finds its open
pins through `_live_pins` (the `id()` of the owner task's Context -> alias -> a weak reference to the executor, checked against
the executor's weak owner reference, whose task must run in that Context; tasks sharing a Context share an entry), so a coroutine sharing its Context that writes a stale copy back (Django's `Signal.asend` runs every
async receiver of one send in one Context; a nested `asend` or `sync_to_async` copies and restores it) cannot take its pin away:
`current_executor` returns, when the mapping has no open pin of the alias, the open pin `_live_pins` holds for the task's
Context - its own, put back into the mapping, or a sibling's, whose owner check refuses the use - and prefers the task's own
open pin over another task's open mapping entry; `pin()` looks for the task's own pin first. `pin()` refuses an open pin of the alias that `_live_pins` holds for its Context (another task sharing
it) before and after the pool checkout, and a live entry of the alias in the mapping current after it, to which it adds its own. `run_core`'s
`SendSignal` puts the open pins of the caller's Context back into its mapping before `asend` copies it (`pinned_snapshot`) and
merges the caller's mapping back afterwards (`restore_pinned`: pins of the caller's Context closed during the send are dropped,
open ones kept, open pins of the caller's Context that the write-back erased put back, a pin closed before the send or inherited
from another Context - closed before or during the send, ADR-0001 Decision 5 - kept). ADR-0001 Decision 3, amended for #22. A `PinnedExecutor` rejects, with
`ConcurrentQueryError`, use from another task, re-entrant use while a statement or stream is in
flight and any use after the block exited (a stale child task still sees the closed executor through
its copied context; once `close(timeout)` gave up waiting for a pin it marks the pin closed before
it closes the drivers); it marks itself `broken` when a statement is cancelled inside a transaction
(later statements raise Django's `TransactionManagementError`, `rollback()` is a no-op, the driver
has already discarded the connection - ADR-0003); closing a stream is exempt from the owner check
and pin exit closes the streams still open. It passes `begin` / `commit` / `rollback` / savepoint
calls through with no policy; the one flag of `async_atomic`'s policy it enforces is the rollback
gate: while its `transaction` slot (a `TransactionState` protocol with read-only properties and
`forget_rollback_exc()`, set by the outermost block) has `needs_rollback`, statements, streams and savepoint calls raise
`TransactionManagementError` from `rollback_exc`, after the generator-step, closed, owner, suspended-holder,
broken and busy checks (in that order: a broken executor's connection is gone, so a stream close
still running in another task must not hide the broken-transaction error behind
`ConcurrentQueryError`) and before `_run` (no event), while BEGIN / COMMIT / ROLLBACK are not
gated (ADR-0001 Decision 10b amendment). The broken-state `TransactionManagementError` is raised
`from` the failure that broke the transaction. On a driver that reports
`Capabilities.rollback_discards_open_streams` (asyncmy when it streams unbuffered) the outermost
ROLLBACK never waits: it is
passed at once (busy check skipped), before the streams still open are closed, whether or not a
stream close is under way in another task and whether or not the task is cancelled. Before a
savepoint request or the COMMIT, a stream close under way in another task is awaited inside the
transaction with a guard: without a bound, unless the owner is already being cancelled, in which
case for at most `STREAM_CLOSE_WAIT` (5 s); past that bound the transaction is ended by the
ROLLBACK passthrough, the executor is broken and `TransactionManagementError` is raised (a failing
passthrough becomes a note on it), and a cancellation that arrives during the wait ends the
transaction the same way at once and keeps propagating. The pin exit keeps waiting for such a
close without a bound (ADR-0001 Decision 7 (1) and (2), amendment of 2026-12-01). A stream close
that fails after a failed body becomes a note on the body's exception (a `CancelledError`,
`KeyboardInterrupt` or `SystemExit` too: any exception but `GeneratorExit`).
`aclose()` in a cancelling task, or in a task that does not own the pin (the loop's finalizer)
once the transaction is broken, logs the failure at DEBUG on `asyncopation.connection`
and returns; another failure propagates out of that task's `aclose()` (from the loop's finalizer
task asyncio reports it to the loop's exception handler, "Task exception was never retrieved", as
for any failing async-generator finalizer: the failure is not lost). A disconnect recorded that way
breaks the transaction, and the marked-exit error of the broken block keeps no cause but names it
in a note while its pin is open (ADR-0001 Decision 7 (5), ADR-0011 Decision 7).
`check_owner()` (generator-step, closed, owner and suspended-generator checks, not busy) and `close_streams()` are public for
`async_atomic`. `current_executor(alias)` first looks at the async generators on the current stack
while any generator in the process is inside a block (`_generator_pins`: per alias and frame id the
frame's code, a weak reference to the pin and the number of its blocks around the generator; `pin()`
records every generator among its callers): when the innermost recorded one is inside a block that
another task opened, that pin is returned, also before the task's own, and its owner check refuses with
`ConcurrentQueryError`; `pin()` refuses a new block there. A generator whose steps run in different tasks thus
never runs a statement outside the transaction its body is in (ADR-0001 Decision 3, amended for #98; tasks
such a step starts are not covered). Otherwise it returns the contextvar's pinned executor
(even a closed one, so a child's use raises; the owner task gets a borrowed executor again once its
own block ended; another task's open pin is replaced by the task's own open pin from `_live_pins`),
else the open pin `_live_pins` holds for the task's Context (its own, put back, or a sibling's,
whose owner check refuses the use), else the alias's borrowed executor. Every call to a connection - statements,
streams and transaction control - passes one internal function, `_run`, the ADR-0005 hook point.
`ConcurrentQueryError` lives in
`asyncopation.errors`, a module that imports nothing (import-linter contract), and is re-exported at
the package root.

## Transactions

`async_atomic` / `on_commit` ([ADR-0011](adr/0011-async-atomic.md), `asyncopation.transaction`):
`transaction.core` holds `AtomicState` (Django's per-connection `atomic_blocks`, `savepoint_ids`,
`needs_rollback`, `rollback_exc`, `run_on_commit` and savepoint counter, one per transaction) and
the sans-I/O `enter_core` / `exit_core`, ported from `Atomic.__enter__` / `__exit__` with private
control requests (`_Begin`, `_Commit`, `_Rollback`, `_SavepointCreate`, `_SavepointRelease`,
`_SavepointRollback`). `transaction.atomic.drive` serves them on the `PinnedExecutor` with
`run_core`'s throw / close / note contract and no `compile_scope`, closing open streams before
COMMIT, RELEASE and ROLLBACK TO. Every block level enters `pin(alias)`; the outermost one creates
the state and attaches it to the executor's `transaction` slot (removed when the exit ends the
transaction; a state an exit left marked is removed, its error dropped, by the pin exit that
closes the executor, and until then a new block inside that raw `pin()` is refused with
`TransactionManagementError`: ADR-0011 Decision 5). A
broken executor takes Django's `closed_in_transaction` branch (no request); a block that exits
without an exception while marked or broken rolls back and raises `TransactionManagementError`
(after the pin exited at the outermost level). `AsyncAtomic` keeps its open blocks per task (a weak
mapping), so one instance serves concurrent tasks, and an exit leaves the record its own frame
entered (an exit no record matches - `AsyncExitStack`, a helper calling `__aexit__` - leaves the
last record entered inside the exiting side's innermost async generator, else the last record not
entered inside a suspended async generator; an exit of another scope's block run inside such a
generator leaves the generator's record instead and fails loudly, out of nesting order); an exit in
a task without a record (an async generator finalized elsewhere) is served only by an instance
entered once, a shared instance refuses it, and it also refuses an exit whose frame entered another
task's record, or that runs inside an async generator in which another task's record was entered
(closing that task's generator inside a block of this task, directly or through an `AsyncExitStack`
or a helper, leaves this task's block open). For each block entered inside an async generator the instance
also keeps the pin and the generators around it (`_held`) until the block's exit runs: when the owner
task, and with it the record, is gone, later steps are still refused, the exit finds that entry, drops
those generators' rows and raises `RuntimeError` (or lets the body's exception pass), and it never leaves a
block of the task it runs in instead, also when a generator it iterated had entered the block
(`_abandoned_here`). A pin opened inside an async generator (not one driven
by `asynccontextmanager`) serves only that generator's body: while the generator is suspended, its
use from the iterating task raises `ConcurrentQueryError` (ADR-0001 Decision 3 amendment). The exit
core checks that its block is the innermost open one: a block left out of nesting order (a generator
suspended inside it) rolls back or marks the transaction and raises `RuntimeError`. Commit hooks run
after the outermost pin returned its connection, only when the COMMIT returned, FIFO, awaiting
awaitable results; logging uses Django's `django.db.backends.base` logger. `on_commit` decides
through `current_executor`: a pinned executor is owner-checked (`ConcurrentQueryError` for a child
task or an exited block).

## Instrumentation hooks

Query observers ([ADR-0005](adr/0005-instrumentation-hooks.md), `asyncopation.connection.hooks`,
#4): `with asyncopation.observe(fn, params=False):` registers a synchronous `fn(event)` for the
current task and the tasks it starts (an immutable tuple in a contextvar; exiting removes the
registration by identity and marks it exited, so a block exited in another Context or out of
order stops reporting, and a task started inside the block reports only until it exits);
`asyncopation.connection.add_observer` / `remove_observer` register process-wide (an immutable
module-level tuple). When a call starts, the executor snapshots the subscribers (`hooks.active()`:
global, then scoped; two empty-tuple checks and an empty-dict check) and, only if there are any, the time it asked for a
pooled connection. `_run(connection, subscribers, alias, queued_at, kind, *args)` returns the
driver's own awaitable or stream context manager when the snapshot is empty (no extra coroutine
frame); otherwise `hooks.observed_call` emits a `QueryEvent` `query_started` right before the driver
call, or before the interceptor chain when there is one (the connection is already acquired, so a pool timeout emits nothing) and `query_finished`
when it returns, fails or is cancelled, to the same snapshot - for a stream when it closes, with the
rows read as `rowcount` (a plain counting iterator, not an async generator), also when a finalizer
closes it in another task. `EVENT_KINDS` maps each connection call to `query` (statements, streams,
savepoints) or `transaction` (BEGIN / COMMIT / ROLLBACK); transaction control carries a descriptive
`sql`. Events are per executor call on every backend: statements a driver runs internally (the
MySQL/MariaDB `DO 0` status refresh, `SET autocommit` switch and restore, the chunked or per-row
statements of one `execute_many`) are not reported, and `execute_many` reports the summed rowcount.
Observers add no `await` and schedule nothing; one that raises an `Exception` is logged on
`asyncopation.connection` and the query goes on, while a `BaseException` propagates once every
observer got the event. The pinned executor passes a per-call `hooks.Outcome` (whether the call
reached the driver, what the driver raised), so only a failure of the driver itself breaks a
transaction (a cancellation leaving the block of an open pinned stream counts, whatever raised it:
it is thrown into the driver's stream, which discards the connection), and a control call an
observer stopped before the driver changes no transaction state. `params` is in an event only for observers
registered with `params=True`, or for all while `settings.DEBUG` is true. `bench/hooks_micro.py`
(the `hooks.*` cases of `make bench-micro`) times the executors on a `RecordingDriver` with 0 and 1
observers.

Interceptors (`with asyncopation.intercept(fn):`, `add_interceptor` / `remove_interceptor`) share
the subscriber tuples with the observers, so the zero-subscriber path is unchanged. For an
interceptable call (`fetch_all`, `execute`, `execute_many`; not streams or transaction control)
`hooks.observed_call` builds an async chain in Django's `execute_wrapper` shape - global
interceptors outside scoped ones, the first registered outermost - whose innermost `execute`
(`_Chain`) runs the driver method named in `context["method"]`, rejects a concurrent or late call
and records the driver's own failure in the `Outcome`. Observers wrap the chain, so a suppressed
or rewritten query still emits both events with the caller's SQL. An interceptor's exception or
cancellation never breaks a pinned transaction; a driver failure an interceptor swallowed still
does (the pinned executor checks the `Outcome` after a successful return too).
`hooks.QueueObserver` is the bounded-queue observer for async consumers: bound to the loop it was
created in, it drops (and counts) events when full instead of blocking.

## Lifecycle

Configure in `AppConfig.ready()` (`asyncopation.apps.AsyncopationConfig`, an entry module above
every layer; no I/O) -> open drivers per `(alias, loop)` in the ASGI lifespan
(`asyncopation.connection.asgi.LifespanApp(app)`, which consumes the `lifespan` scope; an app with
its own lifespan calls `setup()` / `close()` itself) -> probe server info once per alias (open -> probe:
PostgreSQL reads `driver.capabilities`, MySQL/MariaDB and Oracle read `driver.server_data` instead, which the
driver's `open()` queried once; no probe runs a query) ->
close on shutdown, with a lock-guarded lazy fallback:
[ADR-0004](adr/0004-lifecycle-and-registry.md).

Implementation (`asyncopation.connection`): `configure()` reads Django's *configured* `DATABASES`
through `_django.connections.configured_databases()` (a structure copy: dicts and lists copied, leaves shared; Django fills the defaults in
place) and may be called again until a driver is open or opening (the test runner renames `NAME` after
`ready()`); `engines` maps an ENGINE to its driver factory / probe / injection and imports psycopg
lazily, so `import asyncopation` imports no driver; `engines.resolve_engine` resolves
`ASYNCOPATION["engine"]` to the canonical engine (refusing an unknown or contradicting value and every
`django.contrib.gis.db.backends.*` engine, recorded as that alias's error rather than failing
`configure()`), and `AliasConfig.engine_name` keeps that canonical key for the factory, wrapper and
rollback traits; `registry` holds drivers by `(alias, loop)`,
server info by alias, read-only `PoolStats` (public through `asyncopation.connection.pool_stats()`, ADR-0004 Decision 6) and the in-flight statement counter (used by the
executors, `connection.executor`); `lifecycle.ensure_driver(alias)` is the single open path (build -> `open()` ->
probe -> inject, under a per-`(alias, loop)` lock) shared by `setup()` and the lazy fallback;
`close(timeout)` refuses new opens, waits for in-flight statements, open pin blocks and streams, closes the current loop's
drivers and keeps the server info; for a test, `asyncopation.testing.rolled_back()` exchanges the driver of an entry for its own (`registry.put_in_front()` /
`take_away()`, ADR-0025): `close()` keeps such an entry, and until it is left `ensure_driver` refuses the other configured aliases and other loops, also those that were waiting for a pool to open; an open fails closed when `DATABASES` changed after `configure()`
(the test runner's rename: call `asyncopation.configure()` again); whether
`django.contrib.postgres` is installed is also fixed at `configure()` (a later `INSTALLED_APPS`
change needs `asyncopation.configure()` again, ADR-0003 Decision 2); `setup()` opens only aliases with
a supported engine unless names are given; the entries of closed loops are dropped with an ERROR
log. MySQL and MariaDB share the ENGINE `django.db.backends.mysql`; pool options for them live in
`DATABASES[alias]["ASYNCOPATION"]["pool"]` (ADR-0001 Decision 8).

## Harness

| Path | Purpose |
|---|---|
| `harness/settings.py` | Django settings for tests, e2e and benchmarks (`ASYNCOPATION_DB`; `ASYNCOPATION_DB_PROXY` puts PgBouncer in front of PostgreSQL or ProxySQL in front of MySQL / MariaDB, #89) |
| `harness/catalog/` | test models: every relation kind (including a self-referential FK, `Category`, multi-table inheritance, `Place` -> `Restaurant`, a non-null FK without a database constraint whose seeded keys may dangle, `Review.book`, and a one-to-one to a non-pk unique field, `Passport.author` with `to_field="email"`), a composite-pk model (`BookEdition`) + `FieldZoo` for type conversion; `fields.py`: the JSON and text fields that Oracle can compare; the on_delete coverage models of migration `0006_ondelete_coverage` (#22: `Hub` / `Spoke` / `Rim`, `Guard` PROTECT, `Fallback` SET_NULL / SET_DEFAULT / `SET(value)`, `Loose` DO_NOTHING, the `Artist` / `Album` / `Song` RESTRICT diamond, `GuardNote` / `SongNote` (CASCADE notes on a guard and a song, so Django defers the objects of a `ProtectedError` / `RestrictedError`), `Venue` / `Market` / `Kiosk` (an MTI child reached by CASCADE), `DbHub` / `DbChild` / `DbGrandchild` / `DbNullable` for DB_CASCADE / DB_SET_NULL) |
| `harness/pgcatalog/` | PostgreSQL-only models (`HStoreField`, `citext`; `DbDefaultChild`, DB_SET_DEFAULT, migration `0002`, #22), installed with `django.contrib.postgres` only when `ASYNCOPATION_DB=postgresql` |
| `harness/seed.py` | deterministic dataset |
| `harness/oracle_listener.py` | tells Oracle's listener how many sessions there are, for the tests and `bench.run` |
| `harness/site/` | Django site with `/sync`, `/core`, `/aopt` variants per scenario; the ASGI app is wrapped in `LifespanApp` on every backend, `GET /diag/pool` shows the registry, and `ASYNCOPATION_APP_NAME` tags the server's database sessions (e2e lifecycle tests count them: an `application_name` in `pg_stat_activity` on PostgreSQL, the name of the program in `v$session` on Oracle, the processlist sessions of a per-server user, `ASYNCOPATION_DB_USER`, on MySQL/MariaDB) |
| `examples/api_frameworks/`, `tests/support/api_frameworks/` | the API of `docs/guide/api-frameworks.md` with four frameworks and the adapters for them, served by `tests/e2e/test_api_frameworks.py` and `test_django_bolt.py` from its own database |
| `tests/support/` | differential runner, snapshots, Hypothesis strategies |
| `docker/pgbouncer/`, `docker/proxysql/`, `tests/support/proxy.py`, `tests/support/proxysql.py`, `tests/integration/proxy/` | connection-proxy measurements (PgBouncer session / transaction mode, `make test-proxy`; ProxySQL, `make test-proxysql`), recorded in `docs/proxy-measurements.md` |
| `bench/` | micro-benchmarks, k6 load orchestrator, connections while requests wait (`external_wait.py`), comparison |
| `bench/free_threading/` | threads against processes with and without the GIL, in a container of its own (`make bench-free-threading`, results in `docs/free-threading.md`) |
