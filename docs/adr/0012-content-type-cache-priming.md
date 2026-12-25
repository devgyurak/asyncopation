# ADR-0012: Async ContentType cache priming for generic relations

- Status: Accepted
- Date: 2026-11-30
- Deciders: maintainer (@devgyurak) - a helper the user calls, no priming at driver open, decided
  2026-11-30 in the #12 / #13 / #18 planning; Option B with this name and signature chosen and the
  ADR accepted by: maintainer (@devgyurak), 2026-11-30, by instruction in the #18 session
- Architect review: APPROVE WITH CHANGES (2026-11-30, two rounds: the first on the draft design,
  the second after ADR-0010 was accepted; every change is incorporated below)
- Amended: 2026-12-22 (#15, PR #100) - Decision 7 (names of the by-id half and of the core's
  module); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES
  (2026-12-22)

## Context
Issue #18 makes `aq()` work on related managers (plan §4.6). Since #6, `aq()` already wraps a
related manager's QuerySet (ADR-0006 Decisions 1 and 4), and a PostgreSQL probe of 58 cases
(2026-11-30) matched the sync ORM everywhere except in one case. **Generic relations fail on a cold
ContentType cache**, and they fail inside Django code that runs before `aq()` is called:

- `author.comments` is `ReverseGenericManyToOneDescriptor.__get__`, which builds a
  `GenericRelatedObjectManager` on every access. Its `__init__`
  (`django/contrib/contenttypes/fields.py:618-637`) runs
  `ContentType.objects.db_manager(instance._state.db).get_for_model(instance,
  for_concrete_model=...)`. On a cache miss that is `self.get(...)`, a synchronous query, so in a
  coroutine it raises `SynchronousOnlyOperation`.
- `GenericRelation.get_content_type()` (`fields.py:560-566`) calls
  `ContentType.objects.get_for_model(...)` with no `db_manager`, so it uses the router's default for
  ContentType. Two callers reach it:
  - `get_extra_restriction` (`fields.py:568-572`) is called by `Join.as_sql`
    (`django/db/models/sql/datastructures.py:99`) while SQL is generated for any join through a
    generic relation (`Book.objects.filter(comments__body=...)`, `values("comments__body")`). That
    runs inside `compile_scope`, and a cold cache raises `CompileOnlyConnectionError` there.
  - `Query.split_exclude` (`django/db/models/sql/query.py:2750`) runs while `exclude(comments__...)`
    builds the QuerySet, and raises `SynchronousOnlyOperation`.
  The 2026-11-30 probe on PostgreSQL showed all three errors.

How the cache works (`django/contrib/contenttypes/models.py`, Django 6.1.3):
- `ContentTypeManager._cache` (`:12-16`) is `{alias: {(app_label, model_name): ct, ct.id: ct}}`. It
  is an instance attribute, and `ContentType.objects`, `_default_manager` and every `db_manager()`
  copy share it, because `db_manager()` makes a shallow copy.
- `_add_to_cache(using, ct)` (`:124-131`) writes both keys and does no I/O.
- `get_for_model` and `get_for_models` (`:35-102`) look under `self.db`, the manager's `_db` or else
  `router.db_for_read(ContentType)`.
  - `_get_opts` (`:26-29`) picks the concrete model's or the proxy's own `_meta`.
  - On a miss they query, and they **create** missing rows (`get_or_create` / `create`).
- `clear_cache()` (`:118-122`) empties every alias. Django calls it from the `post_migrate`
  receiver under `flush` (also at `TransactionTestCase` teardown) and from
  `remove_stale_contenttypes`.
- No public API fills the cache without I/O.

Constraints:
- No thread hop. AGENTS.md Non-negotiable 1 rules out `sync_to_async`.
- No new exception to the Django sync-machinery boundary. Guards A101 / A102 stay as they are
  (maintainer decision, 2026-11-25).
- `import asyncopation` must stay light and must work without `django.contrib.contenttypes`.
  Importing `contenttypes.models` without the app installed raises `RuntimeError`.
- ADR-0010 (Accepted, #77) already decides for the GFK `afetch()` of #15 (Phase 3, not started):
  - the `Evaluate` request and `run_scopeless_core` (Decisions 5 and 8);
  - the pure half of the ContentType cache in `_django/contenttypes.py`;
  - loading ContentType rows in Django's default `FETCH_ONE`, because they go into a
    process-global cache that sync code reads (the exception in Decision 3);
  - raising `ContentType.DoesNotExist` instead of creating a missing row (Decision 7).

The maintainer decided on 2026-11-30 (planning session for #12 / #13 / #18):
- Ship only a helper the user calls, and document its limits.
- Do not prime the cache automatically when a driver opens.

## Options
### A - `aget_for_models(*models, using=None, for_concrete_models=True) -> dict`
An async twin of Django's `get_for_models`, minus the creation.
- \+ The shape is familiar and it returns the objects.
- \- The same name would mean something different. Django's version creates missing rows; ours
  cannot (writes are Phase 5, and there is no thread hop). If Django adds
  `ContentTypeManager.aget_for_models`, it would create rows (ADR-0006 Decision 5 keeps our names
  aligned with Django's async work).
- \- With no arguments, Django returns `{}`. That leaves no natural way to prime everything.
- \- It must match Django's keys: the objects passed in, including instances and proxies.

### B - `aprime_content_types(*models, using=None, for_concrete_models=True) -> None`
- **With models:** one query for the models that are not cached yet, and none when all are cached.
- **Without models:** one query for every ContentType row of the alias, which suits a lifespan
  startup hook.
- The function only fills the cache. Afterwards, sync `ContentType.objects.get_for_model(M)` is a
  cache hit with no I/O, and that is the documented way to read the objects.
- \+ The name says what it does and promises no creation.
- \+ It covers both a per-view call and a startup call.
- \- It returns nothing, so a caller who wants the objects makes a second, I/O-free call.

### C - A `ContentType` async manager-level object
A `ContentTypeAsyncObjects(AsyncObjects)` with `aget_for_models` / `aget_for_model` /
`aget_for_id`, attached by the user (`ContentTypeAsyncObjects.attach(ContentType)`) and reached
through `db_manager()` (ADR-0009).
- \+ It is the most Django-shaped option.
- \- It is the largest surface: three methods, each with parity tests, plus an attach step.
- \- It goes beyond the decided "only a helper".

### D - Prime automatically when a driver opens
- \+ Users have nothing to remember.
- \- One query per alias at every open.
- \- It still cannot survive `clear_cache()`.
- \- Rejected by the maintainer on 2026-11-30.

## Decision
**Option B**, with the name and signature the maintainer confirmed on 2026-11-30:

```python
async def aprime_content_types(
    *models: type[Model] | Model,
    using: str | None = None,
    for_concrete_models: bool = True,
) -> None
```

1. **Public API.** The helper is exported as `asyncopation.aprime_content_types`, re-exported
   lazily from the package root (PEP 562), as `aq` is. It is defined in
   `asyncopation.query.contenttypes`, and `asyncopation.query/__init__` does not import that module,
   so neither `import asyncopation` nor `import asyncopation.query` loads
   `django.contrib.contenttypes`. If the app is not installed, the call raises
   `ImproperlyConfigured`. The import never does.

2. **Alias.** The alias is resolved once, as `ContentType.objects.db_manager(using).db`, the same
   value Django's own lookup computes, through `engine.evaluate.resolve_alias`, so an unconfigured
   alias raises `ConnectionDoesNotExist` as Django and `aq()` do. With `using=None` that is the router's default for
   ContentType: the alias that `GenericRelation.get_content_type()` reads during SQL generation,
   and the alias of the descriptor for an instance whose `_state.db` is `None`. For an instance read
   from alias X, the descriptor reads `X`, so call `using=X` (with no routers, both are `default`).
   The helper builds its query on `db_manager(alias)` and writes the cache under that same alias. It
   never calls `_get_from_cache`, which would run the router again (ADR-0006 Decision 2: one routing
   decision per call).

3. **Query.**
   - With models: the keys are `(opts.app_label, opts.model_name)`, with `opts` from Django's
     `_get_opts(model, for_concrete_models)`, so proxies key exactly as Django keys them. Keys
     already in `_cache[alias]` are skipped. The rest are loaded with the condition Django's
     `get_for_models` builds (`Q(app_label=..., model__in=...) | ...`, ported with a
     `# Ported from` header, without the creation). If every key is cached, no statement runs.
   - Without models: `db_manager(alias).all()`, one statement. Nothing is expected, so a missing
     row is **not reported**: the later descriptor access then misses the cache and queries (in a
     coroutine it raises `SynchronousOnlyOperation`). Pass the models to have missing rows
     reported.
   - The plain `ContentTypeManager` QuerySet is evaluated with `engine.evaluate.evaluate_list` on
     the current executor of the alias, so inside `async_atomic` it runs on the pinned connection
     (ADR-0001). It is never evaluated through `aq()`.
   - The rows keep Django's default fetch mode, as `get_for_model` loads them. This is ADR-0010
     Decision 3's ContentType exception: the cache is process-global and sync code reads it.

4. **Cache write.** `_add_to_cache(alias, ct)` runs for every row not cached yet under `alias`,
   which writes both the natural-key entry and the id entry. That makes later `get_for_model` /
   `get_for_models` / `get_for_id` calls under `alias` (GFK reads) cache hits. A row already
   cached keeps its object, as Django's own lookups never replace one (this matters for the
   no-models form and for concurrent primes).

5. **Missing rows.** The rows found are cached first. Then `ContentType.DoesNotExist` is raised,
   naming every missing `app_label.model` and pointing to `migrate` (`create_contenttypes`). The
   helper never creates rows: Django's `get_or_create` would write, and writes arrive in Phase 5.
   This is the same recorded divergence as ADR-0010 Decision 7, and any later change is a deliberate
   behaviour change.

6. **Layers.**
   - `asyncopation/_django/contenttypes.py`, the module ADR-0010 Decision 5 names, holds only pure
     halves:
     - `manager()` contains the one gated, function-level import of
       `django.contrib.contenttypes.models`, after `_django.apps.is_installed(...)`;
     - `plan_natural_keys(content_types, alias, models, for_concrete_models)`, which returns the
       uncached keys and the QuerySet, or nothing to load;
     - `plan_all(content_types, alias)`, the whole-table QuerySet with no expected keys;
     - `fill(content_types, alias, rows, keys)`, which caches each row not cached yet, then raises
       for the keys no row matched.
   - `asyncopation/query/contenttypes.py` is the public helper. It plans, awaits `evaluate_list`,
     then fills. Router and plan code run outside any `compile_scope`, because routers are user
     code (ADR-0008 Decision 2, ADR-0010 Decision 5).
   - There is no import-linter change, no guard change and no new boundary exception.

7. **Reuse by #15 / #17 / Phase 5.** #18 does not build `Evaluate`, `run_scopeless_core` or a load
   core; they stay with #15 as ADR-0010 and the amended ADR-0007 Decision 1 say. #15 does the rest:
   - adds `plan_ids` (by `pk`, for `get_for_id`) next to `plan_natural_keys`;
   - builds the generator core around the same plan / fill halves in
     `asyncopation/engine/contenttypes.py`, below `fetch`, `prefetch` and `deletion`, all of which
     need it;
   - may move this helper onto `run_scopeless_core(core)` without changing its behaviour.

   *Amended 2026-12-22 (#15, PR #100): the by-id half is `by_id` (with `for_model`, `store` and
   `LoadContentType`), not `plan_ids`, and the generator core is
   `asyncopation/engine/content_types.py`. It loads one row per lookup, as Django's `get_for_id` /
   `get_for_model` do; `aprime_content_types()` keeps its own glue.*
   
   The ledger entries #18 adds (below) are the ones ADR-0010 lists for #15; #15 extends them and
   does not duplicate them.

8. **Ledger** (`docs/django-api-ledger.toml`):
   - `[[internal]]` `django.contrib.contenttypes.models` `ContentType`, not `[public]`: an
     `[[internal]]` entry confines the import to `_django`, which is how the gated import stays the
     only one.
   - `[[attribute]]` `ContentTypeManager` `_cache`, `_add_to_cache` and `_get_opts`, with the
     signatures `(self, using, ct)` and `(self, model, for_concrete_model)`.
   - A `ported = true` entry for `ContentTypeManager.get_for_models`.

9. **Documented limits.** The helper cannot prevent:
   - a ContentType row that is missing (Django would create it);
   - `ContentType.objects.clear_cache()` after priming (`flush`, `TransactionTestCase`,
     `remove_stale_contenttypes`);
   - an instance read from an alias other than the one primed;
   - routers whose `db_for_read(ContentType)` answer changes between calls;
   - a `clear_cache()` during the helper's await, which can leave the cache partly filled.

   A cold cache keeps the errors Django's sync code raises in a coroutine, and tests pin them:
   - `SynchronousOnlyOperation` from the descriptor (`author.comments`);
   - `SynchronousOnlyOperation` from `exclude(comments__...)`;
   - `CompileOnlyConnectionError` from a join through a generic relation.

   Two concurrent calls (`gather`) may both query; the rows are equal, and the first to finish keeps
   its objects: the other call finds them cached and does not replace them (Decision 4).

## Consequences
\+ `aq(author.comments)`, `aq(book.comments.filter(...))` and generic-relation joins work in a
  coroutine after one explicit call, with no thread hop.
\+ #15, #17 and the Phase 5 `Collector` reuse the pure halves and the ledger entries; #15 adds the
  generator core around them.
\- Users of generic relations must remember the call (README usage section: once at lifespan
  startup, per alias, or before the access), and they must call it again after `clear_cache()`.
\- About three lines of glue are written as an `async def` now and again as a generator in #15.
\- `_cache`, `_add_to_cache` and `_get_opts` are private Django API, pinned by the ledger and by
  drift tests.

## Validation
- **unit** (`RecordingDriver`, `tests/unit/query/test_content_types.py`):
  - with models, one statement whose condition equals Django's `get_for_models` (parameters
    compared as sets, because Django groups through a `set`);
  - zero statements when every key is cached;
  - with no models, one statement for the whole table, and a row already cached keeps its object;
  - a missing row raises `ContentType.DoesNotExist` naming it, and the rows found are cached;
  - inside a pin, the pinned executor runs the statement;
  - a proxy keys as Django keys it, for both `for_concrete_models` values.
- **unit** (`tests/unit/connection/test_import_light.py`):
  - `import asyncopation`, then accessing `asyncopation.aprime_content_types`, and also
    `import asyncopation.query`, leave `django.contrib.contenttypes.models` out of `sys.modules`;
  - a subprocess without contenttypes in `INSTALLED_APPS` gets `ImproperlyConfigured` from the
    call.
- **drift** (`tests/unit/django_drift/test_contenttypes_drift.py`):
  - after `_add_to_cache(alias, ct)`, `db_manager(alias).get_for_model` and `get_for_id` hit with
    no query;
  - `GenericRelatedObjectManager.__init__` looks up through `db_manager(instance._state.db)`;
  - `GenericRelation.get_content_type` uses the router default;
  - `clear_cache()` empties every alias;
  - the ledger drift test covers the new entries.
- **differential** (`tests/integration`, on PostgreSQL, MySQL and MariaDB; a
  `tests/support` helper puts the process-global cache into a known state
  for each test):
  - the primed cache equals what the sync `get_for_models` caches (pk, natural key, `_state.db`,
    fetch mode);
  - after priming, `aq(manager)` for generic relations on Author and Book (`alist`, `aget`,
    `afirst`, `acount`, `aexists`, filter chaining) matches sync;
  - with a cold cache, the descriptor raises `SynchronousOnlyOperation`, and a generic-relation
    join raises `CompileOnlyConnectionError`; the same join matches sync after
    `aprime_content_types()`;
  - priming opens no sync connection (`tests/support/connect_counter.py`);
  - two primes under `gather` both succeed.
