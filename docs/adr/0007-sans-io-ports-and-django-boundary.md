# ADR-0007: Sans-I/O cores for ported orchestration and the `_django` boundary

- Status: Accepted
- Date: 2026-11-24
- Deciders: maintainer (@devgyurak)
- Architect review: APPROVE WITH CHANGES (2026-11-24); required changes incorporated
- Amended: 2026-11-25 (#5, PR #61) - Decision 5 (`_django.transaction` re-exports `TransactionManagementError`, the one name of the banned `django.db.transaction` that guard A101 lets through, only in `_django/transaction.py`); approved by: maintainer (@devgyurak), 2026-11-25 in the PR #61 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-11-25, changes applied)
- Amended: 2026-11-25 (#47, PR #63) - Validation (the `_django` drift test also runs in the `django-main` canary job, minus the `django_pin` tests); approved by: maintainer (@devgyurak), 2026-11-25 in the PR #63 review; architect verdict: AMEND OK (architect review 2026-11-25)
- Amended: 2026-11-25 (#6, PR #67) - Decisions 1 and 5 (the first sans-I/O requests are `Compile`, `Execute` and `Convert` and `run_core` owns the connection side; ported functions are split at the I/O seam into `_django/<topic>.py` and `engine/cores.py`; the pure rewrite runs inside `compile_scope`, the conversion of fetched rows outside it; the `close()` of a failed or cancelled run runs inside `compile_scope`, and an `Exception` it raises, such as a `finally` that raises or a core that ignores `GeneratorExit`, is attached to the original exception with `add_note` and never replaces it); approved by: maintainer (@devgyurak), 2026-11-26 in the PR #67 review; architect verdict: APPROVE (architect review 2026-11-26 of the final wording, including the D1 close/note text)
- Amended: 2026-11-30 (#14, PR #77) - Decisions 1, 4 and 5 (`Evaluate(queryset)` arrives in Phase 3 with the `afetch()` cores of #15 instead of Phase 4: it is served by `evaluate_list` on the queryset's own alias and answered by the materialized result, instances or `values_list()` rows, and `alist` keeps calling `evaluate_list` directly; a `BatchSize` request answers `bulk_batch_size` from the compile-only wrapper of a named alias; a core that yields only `Evaluate` / `BatchSize` requests is driven by `run_scopeless_core(core)`, which runs its synchronous stretches and its `close()` outside `compile_scope`, because they run user code, and rejects `Compile` / `Execute` / `Convert`; the ContentType cache is warmed by the async port before the GFK `afetch()` too; the per-feature cores of `afetch()` live in `asyncopation.fetch` and the single-level prefetch core in `asyncopation.engine`, with their pure halves in `_django/fetch_modes.py`, `fetch.py`, `prefetch.py` and `contenttypes.py`; decided by [ADR-0010](0010-async-fetch-modes-afetch.md)); approved by: maintainer (@devgyurak), 2026-11-30 in the PR #77 review; architect verdict: APPROVE (architect review 2026-11-30; two rounds of APPROVE WITH CHANGES, all changes applied)
- Amended: 2026-11-30 (#19, PR #78) - Option D (one contract, three loops), Decision 1 (query cores are driven by `engine.runner.run_core`; the `async_atomic` control cores of ADR-0011 are driven by `asyncopation.transaction`'s own loop with the same throw / close / note contract; the engine's future `Atomic` / `Savepoint` requests are served through `asyncopation.transaction`, their shape decided with that core), Decision 5 (the `async_atomic` generators live in `transaction/core.py`, with no `_django` half), Consequences (the runner bullet covers both loops) and a new Validation item (one shared contract table for the three loops); approved by: maintainer (@devgyurak), 2026-11-30 in the PR #78 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-11-30, changes applied)
- Amended: 2026-12-01 (#22, PR #90) - Decision 1 (the shape of the engine's write requests is decided by #22, not #21: `ResultKind.ROWCOUNT` for `Execute`, `Atomic(core, savepoint)` and `MarkForRollbackOnError(core)` as requests that carry a nested core run by a nested `run_core` inside the block, and `SendSignal` served outside `compile_scope`; `run_scopeless_core` refuses all of them; decided by [ADR-0013](0013-async-collector-and-adelete.md) Decision 7) and Decision 3 (the Django 6.1 `DB_CASCADE` / `DB_SET_NULL` / `DB_SET_DEFAULT` handlers are recognised through Django's `SKIP_COLLECTION` and skipped as in Django; `SET(...)` is a closure, recognised by its module, qualified name and `deconstruct()`, not by identity, with a drift pin; ADR-0013 Decision 6); approved by: maintainer (@devgyurak), 2026-12-01 in the PR #90 review; architect verdict: APPROVE (architect review 2026-12-01 of the final wording; the draft review's APPROVE WITH CHANGES, 16 changes, applied)
- Amended: 2026-12-22 (#17, PR #102) - Decision 1 (a third scopeless request, `InScope(alias, call)`; an `Evaluate` runs the `prefetch_related` lookups of its QuerySet) and Decision 5 (the prefetch core stays in `asyncopation.engine`; the package `asyncopation.prefetch` is removed); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE (architect review 2026-12-22)
- Amended: 2026-12-22 (#20, PR #106) - Decision 1 (`Returning(query, fields)`, a request that compiles, executes and converts one statement; `Scopeless(core)`, a nested scopeless core; #21's `get_or_create` is an `async def` function, not a core) and Validation (the same); decided by [ADR-0014](0014-async-writes.md) Decisions 5, 6 and 12; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0014, 2026-12-22, required changes applied)
- Amended: 2026-12-25 (#129, PR #134) - Decision 1 (the writes of related managers are `async def` functions over `async_atomic`, not cores); decided by [ADR-0021](0021-related-manager-writes.md) Decision 2; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0021, 2026-12-25, required changes applied)
- Amended: 2026-12-25 (#132, PR #137) - Decision 1 (the request `Await(call)`, served by both runners), Decision 3 and Consequences (`SET(function)` and custom handlers run); decided by [ADR-0023](0023-declared-async-overrides.md); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0023, 2026-12-25, required changes applied)
- Amended: 2026-12-28 (#159, PR #PRNUM) - Decision 1 (the async methods of the session store are `async def` functions over `aq()`, `asave()`, `adelete()` and `async_atomic`, not cores) and Decision 4 (`SessionMiddleware.process_response` is ported for our session store); decided by [ADR-0026](0026-authentication-and-sessions.md) Decisions 1 and 7; approved by: maintainer (@devgyurak), 2026-12-28 (approval of ADR-0026 in the session that wrote PR #PRNUM); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0026, 2026-12-28, required changes applied)

## Context
Plan §4.4 requires rewriting Django code that interleaves I/O and logic as async:
`prefetch_related_objects` / `prefetch_one_level`, the deletion `Collector`, `get_or_create` /
`update_or_create`. Writing `async def` copies mixes our I/O into ported logic, makes them testable
only against a database, and makes upstream diffs hard to follow.

Facts that shape the core protocol: `prefetch_one_level` needs materialized instances, not rows;
`get_or_create` needs savepoints and must observe `IntegrityError`; `Collector.delete` sends
`pre_delete` / `post_delete`; Django's `CASCADE` calls `collector.collect(...)` synchronously
(`django/db/models/deletion.py`) and `SET(callable)` may run sync queries; "pure" helpers can hide
I/O - `GenericForeignKey.get_prefetch_querysets` calls `ContentType.objects.get_for_id` /
`get_for_model` (`django/contrib/contenttypes/fields.py`), which query on a cache miss.

Non-public Django imports are inventoried in `docs/django-api-ledger.toml` (guard A201) but may
appear anywhere in `src/`. import-linter cannot forbid subpackages of an external package such as
`django.db.models.sql`. `django.db.backends.postgresql.*` imports psycopg and
`django.db.backends.mysql.base` imports MySQLdb.

Prior art: psycopg 3 protocol generators driven by `wait()` / `wait_async()`; Ecto.Multi
(transaction as inspectable data); Hibernate Reactive's ~309 forked `Reactive*` classes and
django-async-backend's whole-module codegen (both release-pinned); ormar's drift test over private
SQLAlchemy attributes; SQLAlchemy's greenlet bridge.

## Options
### A - `async def` copies of Django functions
+ direct. - I/O and logic mixed; DB needed for every test; large diffs against upstream.

### B - greenlet bridge running Django's sync code
+ no port. - hidden I/O in sync frames (against non-negotiable 1), C-extension risk, Django's
`async_unsafe` and thread-local connection machinery still in the way.

### C - Whole-module code generation (django-async-backend)
+ mechanical. - large generated surface, hard to review, release-pinned.

### D - Sans-I/O generator cores + one async runner
*Amended 2026-11-30 (#19, PR #78): one contract, three loops: `engine.runner.run_core` and
`engine.runner.run_scopeless_core` (#14 amendment) for the engine's cores, and
`asyncopation.transaction`'s control loop for the `async_atomic` cores (Decision 1).*
+ logic written once, no `await`, unit-testable with a recording driver; a sync runner enables
differential tests of the core itself. - generator protocol is less familiar.

## Decision
**D**, plus a single boundary for Django internals.

1. **Core protocol.** Ported orchestration is written as generators that yield requests and
   receive results: `Execute(CompiledQuery)`, `Evaluate(queryset)` (materialized instances),
   `Batch([...])` (independent requests), `Savepoint` / `Atomic`, `SendSignal`. Errors (e.g.
   `IntegrityError`) are delivered with `generator.throw()`. One async runner in
   `asyncopation.engine` drives them against the current executor (ADR-0001).
   *Amended 2026-11-25 (#6, PR #67): the first requests are `Compile(query, kind, elide_empty)`, `Execute(compiled)` and `Convert(compiled, outer_query, row, empty_set_result)`. `Compile` carries a Django `Query` (not a QuerySet) and is answered by a `CompiledQuery`; `Execute` is answered by the rows (MULTI) or the first row or `None` (SINGLE); `Convert` is answered by the converted `{alias: value}` dict of an aggregation row (converters and user `from_db_value` code). `asyncopation.engine.runner.run_core(core, alias)` owns the connection side: it opens the alias (`ensure_driver`), resolves the current executor (ADR-0001) and the compile-only wrapper once, and compiles with `autocommit = not executor.pinned`; a core never sees an executor, a wrapper or a driver. Every synchronous stretch of a core and every `Compile` run inside `compile_scope` (never across an `await`), and so does the final `close()`, which exists for failed or cancelled runs only (a core that returned or raised is finished); `Convert` runs outside any scope, because `from_db_value` is user code that must see Django's real connection registry, as in the materializer (ADR-0008 Validation). An exception raised while serving a request is delivered with `generator.throw()`; `CancelledError` is not: the runner ends the run with `close()`, which raises `GeneratorExit` in the core, so a core must not catch `GeneratorExit` (an `except BaseException` must re-raise); a `finally` may run cleanup, but an error it raises (or a core that ignores `GeneratorExit`) never replaces the original exception: the runner attaches an `Exception` from `close()` to the original as a note (async-correctness rule 4; the note is formatted defensively, a broken `__repr__` falls back to the type name); a `compile_scope` enter or exit error (`ScopeContextError`, a programming error) is not suppressed and propagates chained to the original, and a `BaseException` raised while closing (a nested cancellation, `KeyboardInterrupt`) propagates instead of being noted. `CompiledQuery.compiler` is an opaque handle a core may pass back to `_django` converters. `alist` still runs `engine.evaluate.evaluate_list` directly; it moves behind an `Evaluate` request when the first core needs materialized instances (prefetch, Phase 4); `Batch`, `Savepoint` and `SendSignal` arrive with their consumers.*
   *Amended 2026-11-30 (#14, PR #77): the first core that needs materialized instances is the `afetch()` core (#15,
   Phase 3; [ADR-0010](0010-async-fetch-modes-afetch.md)), so `Evaluate(queryset)` arrives there. The
   runner serves it with `engine.evaluate.evaluate_list` on the queryset's own alias (resolved once
   per request with `queryset.db`, as `evaluate_list` does), because one `afetch()` may read several
   aliases (a GFK reads ContentType and its targets), and answers with the materialized result
   (instances, or the rows of a `values_list()` QuerySet, as the materializer builds them); `alist`
   keeps calling `evaluate_list` directly. A second new request, `BatchSize(alias, fields, count)`, is
   answered with `bulk_batch_size` of that alias's compile-only wrapper `ops` after `ensure_driver`
   (through a `_django` accessor, as `supports_select_for_update_with_limit` is read), so a core never
   sees a wrapper. A core that yields only `Evaluate` / `BatchSize` (the `afetch()` cores) is driven
   by `engine.runner.run_scopeless_core(core)`, which takes no alias and runs its synchronous
   stretches, and the `close()` of a failed or cancelled run (the note rules above unchanged),
   **outside** `compile_scope`, and rejects a `Compile`, `Execute` or `Convert` request with
   `TypeError` (a programming error), so the two kinds of core cannot be mixed unnoticed: they build
   QuerySets through user managers and routers and run model `__init__`, descriptor `__set__` and
   `to_python`, which must see Django's real connection registry (ADR-0008 Decision 2), and each
   `Evaluate` compiles inside its own scope. `Batch` is still not needed: the `afetch()` statements
   run sequentially in Django's order.*
   *Amended 2026-11-30 (#19, PR #78): the engine's runners (`run_core`, and `run_scopeless_core` from
   the #14 amendment above) drive the engine's cores. The `async_atomic` enter and exit cores ([ADR-0011](0011-async-atomic.md)) live
   in `asyncopation.transaction`, which sits below `engine`, and are driven by that layer's own
   loop over private control requests (BEGIN, COMMIT, ROLLBACK, SAVEPOINT, RELEASE SAVEPOINT,
   ROLLBACK TO SAVEPOINT) with `run_core`'s contract: only an `Exception` is thrown into a core,
   a `BaseException` ends the run with `close()`, and an `Exception` from `close()` becomes a note
   on the original. That loop opens no `compile_scope`, because those cores run no Django code
   and read no connection. The `Savepoint` / `Atomic` requests a future engine core yields
   (`get_or_create`) are served by the engine runner through `asyncopation.transaction` (a
   downward import). Their shape is decided with that core (#21) (*amended 2026-12-01, #22:
   decided by ADR-0013 instead, see below*). A request that opens a block
   must re-resolve the executor and the compile `autocommit` flag inside it.*
   *Clarified 2026-11-30 by [ADR-0012](0012-content-type-cache-priming.md) (#18, PR #83): no core yields
   for `aprime_content_types()` yet; its plan and fill are pure `_django.contenttypes` halves and
   it awaits `evaluate_list` directly, as `alist` does, until #15 moves it onto
   `run_scopeless_core`.*
   *Amended 2026-12-22 (#17, PR #102): a third scopeless request, `InScope(alias, call)`: the runner
   opens the alias, enters its `compile_scope` with the executor's current `autocommit` flag and
   answers `call(wrapper)`. It is for the pure functions of the prefetch that read the connection while they build a
   query or a match value ([ADR-0010](0010-async-fetch-modes-afetch.md) Decision 5's mark): Django's
   `_filter_prefetch_queryset` for a sliced QuerySet, `quote_name` and `get_db_prep_value`. The call
   is synchronous and does no I/O; only its function sees the wrapper, the generator still does not.
   An error of the call is thrown into the core as any other. `run_core` refuses the request as it
   refuses the other two. `Evaluate` runs the `prefetch_related` lookups of its QuerySet too, as
   `alist()` does: `evaluate_list` drives the prefetch core on a nested `run_scopeless_core`.*
   *Amended 2026-12-01 (#22, PR #90): the shape is decided by the deletion cores of #22, not by
   #21 ([ADR-0013](0013-async-collector-and-adelete.md) Decision 7). `Execute` of a `ROWCOUNT`
   `CompiledQuery` is answered by the statement's rowcount (`None` for an EMPTY query).
   `Atomic(core, savepoint=True)` and `MarkForRollbackOnError(core)` carry a nested core: `run_core`
   runs it with a nested `run_core(core, alias)` inside `async_atomic` or the transaction layer's
   `mark_for_rollback_on_error`, so the nested run re-resolves the executor and the `autocommit`
   flag inside the block, and answers with its result; any `Exception` leaving the nested run (the
   nested core's error, the nested runner's `_require` `TypeError`, ADR-0011 Decision 7's
   `TransactionManagementError`) leaves the block first and is then thrown into the outer core; a
   cancellation closes the nested core, exits the block and ends the outer run. Paired enter / exit
   requests were rejected: a core cannot yield an exit request from a `finally` during
   `GeneratorExit`. `SendSignal(signal,
   sender, named)` is answered by `Signal.asend` outside `compile_scope` (receivers are user code).
   `run_scopeless_core` refuses the three new requests. #21's `get_or_create` uses
   `Atomic(savepoint=True)`; a separate `Savepoint` request is added only if a core needs a
   savepoint without a block. `Batch` still has no consumer.*
   *Amended 2026-12-22 (#20, PR #106): `Returning(query, fields)` runs an INSERT, or an UPDATE that returns rows, and is
   answered by its converted rows: compiled in the scope, converted outside it
   ([ADR-0014](0014-async-writes.md) Decision 5). `run_scopeless_core` refuses it. `get_or_create` is not a
   core and does not use `Atomic`: it needs a coroutine of the model between two statements, so #21 writes it
   as an `async def` function over `async_atomic` and the cores (ADR-0014 Decision 12). `Scopeless(core)` lets a
   core of `run_core` load something in the middle: the runner drives the nested core with
   `run_scopeless_core`, outside the scope, and answers its result (ADR-0014 Decision 6). The two kinds of
   core still cannot be mixed unnoticed: the request names the switch, and `run_scopeless_core` refuses it.*
   *Amended 2026-12-25 (#129, PR #134): the writes of related managers are `async def` functions too
   ([ADR-0021](0021-related-manager-writes.md) Decision 2): they contain no statement of their own and compose the coroutines of
   `writes` and `deletion`, one of which may be the application's `asave()`.*
   *Amended 2026-12-28 (#159, PR #PRNUM): so are the async methods of the session store in `sessions/db.py`
   ([ADR-0026](0026-authentication-and-sessions.md)), for the same reason.*
   *Amended 2026-12-25 (#132, PR #137): `Await(call)` awaits code of the project in the task of the run and
   outside any scope; both runners serve it ([ADR-0023](0023-declared-async-overrides.md) Decision 10).*
2. **Fan-out.** The runner executes a `Batch` in parallel only with a borrowed executor, capped at
   a configurable width (default: pool max - 1), and sequentially with a pinned one.
3. **Deletion.** The `Collector` core produces an inspectable plan before execution. Django's
   built-in `on_delete` handlers (`CASCADE`, `PROTECT`, `RESTRICT`, `SET_NULL`, `SET_DEFAULT`,
   `DO_NOTHING`, `SET(value)`) are recognised by identity and implemented inside the core; unknown
   callables and `SET(callable)` raise a clear `NotImplementedError`.
   *Amended 2026-12-01 (#22, PR #90): `SET(value)` returns a new closure per call, so it cannot be
   recognised by identity: it is recognised by its `__module__` (`django.db.models.deletion`), its
   qualified name (`SET.<locals>.set_on_delete`) and its `deconstruct()`
   (`("django.db.models.SET", (value,), {})`), which gives the value without calling the handler,
   and a drift test pins that shape and the members of `SKIP_COLLECTION`; a callable value is
   `SET(callable)`. Django 6.1's `DB_CASCADE`,
   `DB_SET_NULL` and `DB_SET_DEFAULT` (the database applies them) are recognised with `DO_NOTHING`
   through Django's `SKIP_COLLECTION` and skipped as in Django; `force_collection` is not ported.
   The refusal of an unsupported handler happens when the collect core reaches the relation (right
   after the `SKIP_COLLECTION` check, before `can_fast_delete` and `BatchSize`), before any write ([ADR-0013](0013-async-collector-and-adelete.md) Decision 6).*
   *Amended 2026-12-25 (#132, PR #137): `SET(callable)` and unknown callables are not refused any more: they are called on the event loop, or
   their declared async version is awaited ([ADR-0023](0023-declared-async-overrides.md) Decisions 5 to 7).*
4. **Helpers.** Django helpers are reused only after an I/O audit. Known hidden I/O: the
   ContentType cache (warmed by an async port before GFK prefetch).
   *Amended 2026-11-30 (#14, PR #77): and before the GFK `afetch()` (#15): the core loads the missing `ContentType` rows with
   `Evaluate` and fills `ContentTypeManager._cache` with `_add_to_cache`, so the ported GFK code runs
   without I/O ([ADR-0010](0010-async-fetch-modes-afetch.md) Decision 7).*
   *Clarified 2026-11-30 by [ADR-0012](0012-content-type-cache-priming.md) (#18, PR #83): the related
   managers' generic relations are warmed too, by the user-called `aprime_content_types()`, whose
   pure halves live in `_django/contenttypes.py`; until #15 brings `run_scopeless_core` its
   three-line glue is an `async def` that awaits `evaluate_list` (no Django logic in it).*
   *Clarified 2026-12-25 by [ADR-0018](0018-asgi-handler.md) (#119, PR #123): the synchronous methods of Django's middlewares
   are called, not copied; ported are `ASGIHandler.handle`, `MiddlewareMixin.__acall__` and, without its
   signal, `HttpResponseBase.close`.*
   *Amended 2026-12-28 (#159, PR #PRNUM): and `SessionMiddleware.process_response`, for a session of our own store
   ([ADR-0026](0026-authentication-and-sessions.md) Decision 7).*
5. **`asyncopation._django`** (new bottom layer) is the only package that imports non-public Django
   APIs. Private attribute access (`qs._fetch_mode`, `compiler.klass_info`, `obj._state.peers`,
   `_prefetch_related_lookups`, ...) goes through `_django` accessors, and every such attribute is
   registered in the ledger and drift-tested. It is split per backend (`_django.postgresql`, `_django.mysql`, imported lazily) so
   importing `_django` never requires both driver libraries. A drift test asserts every symbol
   still exists with the expected signature on the pinned Django version. Enforced by guard A203
   (#30): a private Django import outside `asyncopation/_django/` is a violation. Direct private
   attribute access cannot be detected without false positives, so arch-guardian reviews it.
   *Amended 2026-11-25 (#5, PR #61): `_django/transaction.py` re-exports Django's
   `TransactionManagementError` (ledger `[[internal]]` entry), which a pinned executor raises for a
   broken transaction (ADR-0001 6c). Guard A101 keeps `django.db.transaction` banned everywhere
   except exactly `from django.db.transaction import TransactionManagementError` in
   `asyncopation/_django/transaction.py`; `atomic` and the rest of that module stay banned.*
   *Amended 2026-11-25 (#6, PR #67): a ported Django function that interleaves logic with one I/O call is split at the I/O seam. The pure halves, which read non-public `Query` attributes, live in `asyncopation/_django/<topic>.py` (here `aggregation.py`: `prepare_aggregation`, `finish_aggregation`, with a `ported = true` ledger entry and header); the generator that yields the requests lives in `asyncopation/engine/cores.py`. `_django` functions contain no request and no `await`. The pure rewrite (`prepare_aggregation`) runs synchronously inside `compile_scope`, so any expression that reads `connections[alias]` sees the compile-only wrapper; the conversion half (`finish_aggregation`) is served by the runner as a `Convert` request outside the scope. This is the model for `pre_sql_setup` and the Collector (Phase 5).*
   *Amended 2026-11-30 (#14, PR #77): the `afetch()` ports follow the same split with more topic modules:
   `_django/fetch_modes.py` (the `FetchRaisePeers` mode, ADR-0010 Decision 1), `_django/fetch.py`
   (the fetchers' pure halves), `_django/prefetch.py` (the `prefetch_related_objects` /
   `prefetch_one_level` / `get_prefetch_querysets` halves) and `_django/contenttypes.py` (the
   ContentType cache, imported lazily and only when `django.contrib.contenttypes` is installed); the
   generators live in `asyncopation/fetch/` (one per fetcher kind) and, for the single-level
   prefetch core that `asyncopation.prefetch` extends in #17, in `asyncopation/engine/`.*
   *Amended 2026-12-22 (#17, PR #102): the whole prefetch core lives in `asyncopation/engine/prefetch.py`,
   because `evaluate_list` runs it for every evaluation; `asyncopation.prefetch` is removed
   ([ADR-0010](0010-async-fetch-modes-afetch.md) Decision 6's mark).*
   *Amended 2026-11-30 (#19, PR #78): the `async_atomic` generators live in
   `asyncopation/transaction/core.py`; they read no non-public Django attribute, so they have no
   `_django` half ([ADR-0011](0011-async-atomic.md) Decision 2).*
6. **Ledger semantics.** Ledger entries keep `used_by` listing the real consumers (not just
   `_django`); A202 flags an `[[internal]]` entry that nothing under `_django` imports (unless it is
   `ported`; a `ported` entry is checked instead for a `used_by` file that exists under
   `src/asyncopation/` and carries a `# Ported from django/<module path>.py` comment) and an
   `[[attribute]]` never accessed in `src/`. The drift-test list is the ledger itself: `[[internal]]` entries (optionally with `signatures`) and
   `[[attribute]]` entries (every private attribute we access directly, inside `_django` or not, with its owner class). Code that
   is ported but never imported (e.g. the MySQL backend) is marked `ported = true`.
   *Amended 2026-11-25 (#50, PR #57): A202 now also checks `ported` entries (each `used_by` file exists under `src/asyncopation/` and carries a `# Ported from django/<module path>.py` comment); approved by: maintainer (@devgyurak), 2026-11-25 in the PR #57 review.*
7. The **sync runner** over Django's own cursor lives in `tests/support/` (`src/` cannot import
   `django.db.connections`).

## Consequences
+ Fork surface stays small and reviewable; Django upgrades fail in one place.
- Contributors must learn the generator protocol; the runner is a critical, well-tested piece.
  *Amended 2026-11-30 (#19, PR #78): this covers all three loops, `run_core`, `run_scopeless_core`
  and the `async_atomic` control loop in `asyncopation.transaction`, tested against one table of contract
  cases.*
- Custom `on_delete` callables are unsupported until an async hook is designed.

## Validation
- unit: each core (prefetch level, collector plan, get_or_create) over a recording driver yields
  the expected requests in order; `IntegrityError` thrown into `get_or_create` leads to the get path.
  *(amended 2026-12-22 (#20, PR #106): `get_or_create` is not a core, ADR-0014 Decision 12; #21 tests that path
  through its function.)*
- differential: the same core run by the sync runner and by the async runner matches Django's
  `prefetch_related_objects` / `Collector` results; CASCADE deletes children; a custom `on_delete`
  callable raises.
- unit: drift test over every `_django` symbol on the pinned Django version.
  *Amended 2026-11-25 (#47, PR #63): the same suite (`tests/unit/django_drift`) also runs in the CI `django-main` canary job against Django main with `-m "not django_pin"`. The two tests marked `django_pin` assert the pinned minor itself and run only on the pinned version. The canary is `continue-on-error`: an early warning of upstream drift, not a gate.*
- unit (*added 2026-11-30 (#19, PR #78)*): the transaction control loop, `run_core` and
  `run_scopeless_core` pass the same throw / close / note contract cases (one shared table in `tests/support/`)
