---
description: Layering, the sync-SQL/async-I/O split and what may live where in src/
paths:
  - "src/**"
---
# Architecture rules

Read `docs/architecture.md` once per session before touching `src/`.

## Core principle
SQL **generation** stays Django's (sync, CPU-only `as_sql()`); only **evaluation** is ours
and it is natively async. Never make `as_sql()` or any expression/lookup method `async`.

## Layers (imports point downwards only - enforced by import-linter)
```
apps           Django AppConfig entry module (ready() -> connection.configure())
testing
auth | sessions   the backend for AUTHENTICATION_BACKENDS and alogin(); the database session store (SESSION_ENGINE = "asyncopation.sessions.db"); composed of the layers below (ADR-0026)
query          public facade: aq(), AsyncObjects (aobjects), evaluation methods
relations      the writes of related managers (aadd, aremove, aclear, aset; #129), composed of the two below
deletion | writes   sans-I/O cores of the Collector; of save, create and bulk_create (neither imports the other)
fetch          afetch() and its cores (#15); aprefetch_related_objects() (#131); the FETCH_RAISE_PEERS mode itself is in _django.fetch_modes
engine         CompiledQuery, materializer (results_iter seam), sans-I/O runners (run_core, run_scopeless_core),
               the prefetch_related core (prefetch) and the deferred-attname loads (deferred), get_core (QuerySet.get as a scopeless core),
               aiterator() (iterate), raw() (raw, #130), the ContentType loads of generic foreign keys (content_types),
               the write requests (ROWCOUNT Execute, Atomic, MarkForRollbackOnError, SendSignal, Returning) and
               the write cores (engine.write, #22, #20)
transaction    async_atomic, savepoints, async on_commit, the internal mark_for_rollback_on_error
connection     executors (borrowed/pinned, `executor.py`), registry (alias, loop), lifecycle, hooks
drivers | compile
_django        sole importer of non-public Django APIs (and the one reader of the app registry, `_django.apps`)
errors         (outside the stack) public exceptions such as ConcurrentQueryError, SyncEvaluationError; imports nothing
```
- `drivers/` is the **only** place that imports `psycopg`, `psycopg_pool`, `asyncmy`, `oracledb`.
  The drivers never import each other; what two of them share is in `drivers/` itself (`pool_options.py`, `errors.py`, `passwords.py`).
- `compile/` never performs I/O: no `async def`, no imports of drivers/connection/transaction.
  Server version/features are injected into it by `connection/` (ADR-0004); how Django's
  compilers reach it is ADR-0008 (Accepted): a synchronous `compile_scope` swap
  of `connections[alias]` implemented in `_django.connections` (single `swapped` context manager, imported only by
  `compile/scope.py`; plus the read-only `configured_databases()`, imported only by
  `connection/lifecycle.py`), the only A102 exceptions.
- Upper layers talk to drivers only through the `AsyncDriver` protocol. Core code never reads
  vendor strings: SQL shape comes from the compile-only wrapper's `features`, runtime facts from
  `Capabilities` (ADR-0003).
- Non-public Django APIs are imported only in `_django/` (per-backend submodules, imported lazily)
  and every private attribute we access, inside `_django` or not, is a ledger `[[attribute]]`
  entry (ADR-0007).
- Ported orchestration is a sans-I/O generator core driven by the `engine` runner - never an
  `async def` copy of a Django function (ADR-0007). Three exceptions compose coroutines and have no statement of their
  own: `get_or_create()` and its relatives (ADR-0014 Decision 12), the writes of related managers (ADR-0021 Decision 2) and the session store (ADR-0026). The `async_atomic` control cores live in
  `transaction` (below `engine`) and are driven by that layer's own loop with the same contract
  (ADR-0007 Decision 1 amendment, ADR-0011).

## Accepted decisions
ADR-0001 ownership, 0002 pipeline contracts, 0003 driver contract, 0004 lifecycle, 0005 hooks,
0006 public API attachment, 0007 sans-I/O ports and `_django`, 0008 compile-only wrapper and
`compile_scope`, 0009 manager-level `aobjects`, 0010 async fetch modes and `afetch()`,
0011 `async_atomic` and awaitable `on_commit`, 0012 ContentType cache priming, 0013 async
`Collector`, `aq(qs).adelete()` and the engine write requests, 0014 async writes (`asave(obj)` and
the write methods of `aq(qs)`), 0015 supported proxies, 0016 the check of Django's own connection
in an open block, 0017 plain model instances, 0018 ASGI handler, 0019 `AsyncModel`, 0020 declared
queries, 0021 writes of related managers, 0022 `raw()`, 0023 declared async versions, 0024 the Oracle driver, 0025 tests that roll back,
0026 authentication and database sessions, 0027 database passwords from a function and `ASYNCOPATION["engine"]`
(`docs/adr/`). Code must follow them;
deviating needs a superseding ADR.

## Forbidden in src/ (tools/guards: A1xx)
- `asgiref.sync` (`sync_to_async`, `async_to_sync`), `threading`, `concurrent.futures`,
  `multiprocessing` - a thread hop is exactly what this project removes. Two exceptions. The first (ADR-0018
  Decision 4, allowed by the maintainer on 2026-12-24): `_django/threads.py` sends what may block in a request to the
  request's thread through Django's `adapt_method_mode`, for `_django.handler`, `_django.middleware` and `_django.passwords` only (import-linter,
  A106). The second (ADR-0026 Decision 3, allowed on 2026-12-28): `_django/passwords.py` hashes passwords in a thread, for
  `auth.backends` only (import-linter); no other module may name a function that hashes (A107). Do not use them for anything else; the list is closed.
- `django.db.connection(s)`, `django.db.transaction`, `django.db.router` sync machinery (the only
  exceptions: the `compile_scope` swap and the read-only `configured_databases()` in
  `_django/connections.py`, ADR-0008, and `from django.db.transaction import
  TransactionManagementError` in `asyncopation/_django/transaction.py`, for the broken-transaction
  error of ADR-0001 6c). The list above is closed: no further exceptions, and guards A101/A102 are never narrowed for one (maintainer decision, 2026-11-25).
- `time.sleep`, `asyncio.run`, `asyncio.get_event_loop`, `run_until_complete`.
- Sync drivers (`psycopg2`, `MySQLdb`, `pymysql`).
- Dynamic imports and code evaluation that bypass the import guards: `importlib` (except
  `from importlib import metadata|resources`), `pkgutil`, `runpy`, `pydoc`, `builtins`,
  `django.utils.module_loading` (`import_string`), `__import__`, `__builtins__`, `eval` / `exec` / `compile`, and the introspection attributes
  `__globals__`, `__closure__`, `__wrapped__`, `__self__`, `__import__`, `__builtins__` (A101 / A103).
- A Django *module* object used as a value (`x = models.base`, `f(models)`, `getattr(models,
  "base")`): it can re-export `connections`; use attribute access only. Django aliases of the
  connection machinery are tracked (A102, `tools/guards/connlint.py`).
- `django.db.backends.mysql.base` and `.introspection` (also the gis MySQL ones) anywhere in
  `src/` (A101): they import `MySQLdb`; port what is needed into `compile/mysql.py` (ADR-0008
  Decision 5).
- `BaseWrapper` (the base class of the compile-only wrapper: Django's real PostgreSQL
  `DatabaseWrapper`, but for MySQL / MariaDB the backend-neutral `BaseDatabaseWrapper`, because
  `mysql.base` imports `MySQLdb`) outside `compile/` and `_django/` (the real `DatabaseWrapper`
  is imported, as `BaseWrapper`, only by `_django/postgresql.py`; `_django/mysql.py` and
  `_django/oracle.py` export `BaseDatabaseWrapper` under the same name; gis backends too);
  `BaseWrapper` is never renamed on import
  (`BaseWrapper as X`) or rebound (`X = BaseWrapper`), subclassed without `CompileOnlyMixin` first
  or called; the private swap `_django.connections.swapped` outside `compile/scope.py`;
  `ConnectionHandler` / `ConnectionRouter` / `load_backend` anywhere (A102).
- The psycopg names Django modules re-export (`psycopg_any`: `adapt`, `sql`, `ClientCursor`,
  `errors`, `Jsonb`, ranges; `postgresql.base.Database`, `sql`, `adapters`, ...; the `.Database`
  attribute) outside `drivers/` (A104, table in `tools/guards/reexports.py`; the same verdict for
  `from M import n`, `M.n` and `getattr(M, "n")`). Django's own helpers there
  (`get_adapters_template`, `register_tzloader`) are imported only by
  `_django/postgresql_adapters.py` (the psycopg driver's `adapters_template`), which only
  `drivers/postgresql` may import; Django's `mogrify` (it renders through a cursor) is used
  nowhere, a driver cursor's own `.mogrify` only in `drivers/`.
- The guards stop code written by accident, not deliberate evasion (introspection, dunders,
  `sys.modules`, run-time strings): ADR-0008 Decision 6, known limits in `archlint`'s docstring.

## Django coupling
Every Django import outside the public modules listed in `docs/django-api-ledger.toml`
must have a ledger entry (A201) and may only be imported inside `asyncopation/_django/` (A203).
Every private Django attribute accessed directly is a ledger `[[attribute]]` entry protected by
the drift test. See the `port-django-internals` skill.

## Public API
`aobjects` (`AsyncObjects` descriptor), `aq()`, `declare()`, `Param` and `DeclaredQuery` (ADR-0020), `afetch()`, `adelete()` (one instance; ADR-0013), `asave()` and `asave_base()` (ADR-0014), `async_override`, `async_version_of`, `adelete_base()` and `aq_base()` (ADR-0023), `AsyncModel` and `arefresh_from_db()` (ADR-0019), `aprime_content_types()` (ADR-0012), `async_atomic` and `on_commit` (ADR-0011), `configure()` / `setup()` /
`close()`, the ASGI lifespan wrapper, `asyncopation.asgi.get_asgi_application()` (ADR-0018), `allow_django_connection()` (ADR-0016), `ConcurrentQueryError`, `SyncEvaluationError`, `TransactionEscapeError` and `TransactionEscapeWarning` (`asyncopation.errors`,
re-exported at the root; imports nothing; `aq` / `AsyncQuerySet` / `AsyncRawQuerySet` load lazily so `import asyncopation` stays light), `observe()` / `intercept()` (with `asyncopation.connection.add_observer` / `remove_observer` / `add_interceptor` / `remove_interceptor` / `QueryEvent` / `QueueObserver`), `asyncopation.connection.pool_stats()` with `PoolStats` (ADR-0004), the fetch API (`afetch()`, the
`AsyncFetch` descriptor, `AFETCH_ONE` / `AFETCH_PEERS`, `aprefetch_related_objects()`; ADR-0010, #15, #131; the `FETCH_RAISE_PEERS` mode object in
`_django.fetch_modes` is not public) and
`asyncopation.testing` (`__all__`: `capture_queries`, `assert_num_queries`, `QueryCapture`,
`CapturedQuery`, `RecordingDriver`, `RecordingConnection`, `Statement`, `NoQueuedResult`,
`Capabilities`, `ExecResult`, `rolled_back`, `RollbackTestCase` and `AsyncClient` (loaded lazily, they import `django.test`); ADR-0025, ADR-0026) and
the session engine `asyncopation.sessions.db`, `asyncopation.auth.alogin()` and `asyncopation.auth.backends.ModelBackend` (ADR-0026). `asyncopation.drivers` is internal and
experimental, not public API.
A public API that pins a connection outside a transaction must first settle ADR-0001 Decision 6c's MySQL/MariaDB limit (maintainer decision 2026-11-30).
Changing a public signature needs an ADR (`write-adr` skill) and a CHANGELOG entry.
