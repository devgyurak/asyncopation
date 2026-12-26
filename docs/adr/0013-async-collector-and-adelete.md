# ADR-0013: Async `Collector`, `aq(qs).adelete()` and the engine write requests

- Status: Accepted
- Date: 2026-12-01
- Deciders: maintainer (@devgyurak) - directions 1-6 of #22 agreed 2026-11-30 (signals through
  `Signal.asend` in #22, a free function `adelete(obj)`, engine write primitives decided in #22,
  the harness `on_delete` models, the ContentType loader of PR #83 reused, this ADR first);
  accepted by: maintainer (@devgyurak), 2026-12-01 in the PR #90 review, with every amendment,
  supersession and clarification it makes (ADR-0001, 0002, 0005, 0006, 0007, 0009, 0011)
- Architect review: review of the draft 2026-12-01: APPROVE WITH CHANGES (16 required changes
  applied; no verdict differs from the approved directions); final wording 2026-12-01: APPROVE
  (3 wording fixes applied); supersession review 2026-12-01 (ADR-0009 in part, ADR-0006
  clarified, Decisions 1 and 4 after the implementation review): APPROVE WITH CHANGES (6 fixes
  applied); final: APPROVE; after the independent review of the stack 2026-12-01 (M1-M3, m1-m4,
  m8-m10, m17): APPROVE WITH CHANGES (5 fixes applied); final text after the third independent
  review of the stack 2026-12-01 (D1, D2, c1-c4, d1, d2, n3, n4), Decision 10 and Validation
  checked against PR #93 at bd395b4 (the Context-keyed owner table, a sibling's pin returned and
  refused, an inherited pin kept across a send, the pre-send repair of the caller's Context pins
  (c1), the owner's own pin preferred (c2)) and PR #94 (the `_raw_delete` refusal,
  `test_another_wrapper_over_the_same_queryset_reads_*`): APPROVE (no required change to this ADR; the
  changes of the same review are recorded on ADR-0001's #22 Amended line); final text after the
  fourth independent review of the stack 2026-12-01 (a1-a3, e2), Decision 10 checked against
  Django 6.1's `ASGIHandler.handle` / `Signal._run_parallel` and PR #93's `pin()` /
  `_forget_pin`: APPROVE WITH CHANGES (1 wording fix applied: the revived pin fails the
  request's queries on the alias until the request's task opens a block on it); final: APPROVE;
  amendment verdicts on their own Amended lines
- Supersedes in part: [ADR-0009](0009-async-manager-level-aobjects.md) Decision 3 step 4, question 5
  and the Validation item "sync evaluators raise `SyncEvaluationError` and unimplemented `a*` names
  `NotImplementedError` as on `aq()`", for the names Django marks `queryset_only` (`delete`,
  `adelete`): they raise `AttributeError` on `Model.aobjects` (Decision 1)
- Clarifies: [ADR-0006](0006-public-api-attachment.md) Decision 1 (the wrapper of a Manager itself
  has no `adelete()`)
- Depends on amendments made in the same PR: ADR-0001 Decision 3, ADR-0002 Decision 2, ADR-0007 Decisions 1 and 3,
  ADR-0011 Decisions 1, 7 and 8. Depends on PR #83 (`_django/contenttypes.py`; ADR-0012 arrives with it, merged) for
  #22's last PR; PR #70 (asyncmy) is merged.
- Amended: 2026-12-22 (#22, PR #94) - Decision 1 (the collect core also refuses a lazy field update,
  `SET_NULL` or `SET(value)`, whose QuerySet class overrides `update()`), Decision 10 (the same
  refusal in the divergence list; which failures of an `adelete()` caught inside a block leave it
  marked) and the Validation item on refused overrides; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-22, 4 changes applied)
- Amended: 2026-12-22 (#97, PR #108) - Decision 10 (a pointer: the write-back limit of the scoped hooks is resolved, ADR-0005 Decision 6); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE
- Amended: 2026-12-22 (#22, PR #104) - Decision 1 (`adelete(obj)`: its checks and alias, and the
  refusal of a model that overrides `delete()` or `adelete()`, which was left open), Decision 4 (the
  deferred fields of the caller's instance are read on the instance's own alias), Decision 9 (the
  temporary refusals are lifted; how the MTI parents and the generic relations are collected; what
  stays refused), Decision 10 (the divergences of all this; the caller's instance keeps its fetch
  mode), the list of ported code in Consequences, and one added Validation item; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-22,
  8 changes applied)
- Amended: 2026-12-22 (#20, PR #106) - Decision 7 (`get_or_create` does not use `Atomic`; `mark_for_rollback_on_error` stays internal); decided by [ADR-0014](0014-async-writes.md) Decisions 9 and 12; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0014, 2026-12-22, required changes applied)
- Amended: 2026-12-25 (#132, PR #137) - Decision 1 (declared versions of `delete()` and `update()` run), Decisions 4 and 5 (code of the project in the two phases), Decision 6 (`SET(callable)` and custom handlers run), Decision 7 (`Await`) and Decision 10; decided by [ADR-0023](0023-declared-async-overrides.md); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0023, 2026-12-25, required changes applied)
- Amended: 2026-12-26 (#105, PR #149) - the text on receivers of one send says that it describes Django 6.1, and what its next minor does; no decision changes; approved by: maintainer (@devgyurak), 2026-12-26 (approval of the texts of PR #149 and PR #150 before the merge of #150); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-26, required changes applied)
- Amended: 2026-12-26 (#147, PR #150) - Decision 9 (deferred keys of a class with its own `get()` are refused); decided by [ADR-0023](0023-declared-async-overrides.md) Decision 11; approved by: maintainer (@devgyurak), 2026-12-26 (approval of the texts of PR #149 and PR #150 before the merge of #150); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-26, required changes applied)

## Context
Plan §4.4 lists `Collector.collect` among the Django code that runs queries while it builds its
result. Issue #22 ports it, with `QuerySet.delete` and `Model.delete`, as sans-I/O cores
([ADR-0007](0007-sans-io-ports-and-django-boundary.md)). ADR-0007 Decision 3 already fixes the
outline: the `Collector` core produces an inspectable plan before execution, built-in handlers are
recognised and implemented inside the core, unknown callables and `SET(callable)` raise
`NotImplementedError`.

Facts from Django 6.1.3 (`django/db/models/deletion.py` unless named; `D/` below is `django/`):

- **Hidden I/O in `collect`.** `Collector.add` starts with `if not objs` (an unevaluated QuerySet
  is fetched, `:141-163`); every handler without `lazy_sub_objs` (CASCADE, PROTECT, RESTRICT,
  `SET(callable)`, SET_DEFAULT) is called only after `bool(sub_objs)` evaluated the related
  QuerySet, once per `get_del_batches` batch (`:378`); CASCADE calls `collector.collect`
  recursively (`:22-31`); `get_del_batches` reads `connections[using].ops.bulk_batch_size`
  (`:256-269`; it is `len(objs)` on MySQL, and on PostgreSQL unless `server_side_binding`); the
  top-level RESTRICT check runs `set(qs.filter(pk__in=...))` for every fast-delete QuerySet of a
  model holding restricted objects (`clear_restricted_objects_from_queryset`, `:192-203`); the MTI
  parent pointer `getattr(obj, ptr.name)` (`:322`) goes through the fetch mode when a parent field
  is deferred, which is the normal case for children reached by CASCADE (loaded with
  `.only(referenced_fields)`); `GenericRelation.bulk_related_objects` calls
  `ContentType.objects.get_for_model` (`D/contrib/contenttypes/fields.py:574-586`); `SET(callable)`
  calls `value()` and SET_DEFAULT calls `field.get_default()` (user code). CASCADE reads
  `connections[using].features.can_defer_constraint_checks` (`:30`, a class attribute: `True` on
  PostgreSQL, `False` on MySQL / MariaDB, where a nullable CASCADE FK also queues a `None` update).
- **Handlers.** `CASCADE`, `PROTECT`, `RESTRICT`, `SET_NULL`, `SET_DEFAULT` and `DO_NOTHING` are
  module functions. `SET(value)` returns a new closure per call (`:52-66`): the non-callable variant
  carries `lazy_sub_objs = True`; both carry `deconstruct = lambda: ("django.db.models.SET",
  (value,), {})`; the qualified name is `SET.<locals>.set_on_delete`. Django 6.1 adds
  `DB_CASCADE`, `DB_SET_NULL`, `DB_SET_DEFAULT`, instances of `DatabaseOnDelete` (not exported)
  whose `__call__` is `DO_NOTHING`, and `SKIP_COLLECTION = frozenset([DO_NOTHING, DB_CASCADE,
  DB_SET_DEFAULT, DB_SET_NULL])` (`:84-103`): `collect` skips them (`:345`) and `can_fast_delete`
  treats them as needing no collection (`:244`); only `force_collection` (admin `NestedObjects`,
  `remove_stale_contenttypes`) swaps `DB_CASCADE` for its `forced_collector`.
- **`Collector.delete`** (`:466-552`): sorts every model's instances by pk and the models
  topologically (`sort()`); a single instance of a single model that `can_fast_delete` is deleted
  with one `DeleteQuery.delete_batch` inside `transaction.mark_for_rollback_on_error` and no
  signals (the label is in the dict even for 0 rows); otherwise, inside
  `transaction.atomic(using, savepoint=False)`: `pre_delete` for every instance (pk ascending,
  auto-created models skipped), the fast deletes (`QuerySet._raw_delete`, `ROW_COUNT`, which may
  be `None`), the field updates (lazy QuerySets combined with `reduce(or_)` and updated with
  `QuerySet.update`; evaluated objects with `UpdateQuery.update_batch`, 100 pks per statement),
  the reversed instance lists deleted with `delete_batch` (100 pks per statement, rowcounts
  summed), `post_delete` after each model's batch (pk descending); after the block every pk
  attname is set to `None`. A model whose count is 0 is left out of the dict on this path.
- **`SQLCompiler.execute_sql(ROW_COUNT)`** returns `cursor.rowcount`; for `EmptyResultSet` or
  empty SQL it returns `None` (`D/db/models/sql/compiler.py:1613-1685`).
  `SQLUpdateCompiler.as_sql` calls `pre_sql_setup`, which returns early only when the update has
  no related (MTI ancestor) updates and one active table; otherwise it builds a pk query and runs
  it (`execute_sql(MULTI)`, which yields chunks of rows) when there are related updates or when
  the update spans more than one table on MySQL (`update_can_self_select` is `mysql_is_mariadb`:
  false on MySQL, true on MariaDB), and ends with `reset_refcounts` (`:2185-2248`);
  `SQLUpdateCompiler.execute_sql` then runs one UPDATE per ancestor and never returns `None`
  (`:2132-2151`). `UpdateQuery.update_batch` reuses one query for every 100-pk chunk and runs
  `execute_sql(NO_RESULTS)`. `delete_can_self_reference_subquery` is `False` on MySQL and MariaDB.
  Django's MySQL backend connects with `CLIENT.FOUND_ROWS` (`D/db/backends/mysql/base.py:232-234`):
  an UPDATE counts matched rows, not changed rows.
- **Signals.** `pre_delete` / `post_delete` are `ModelSignal`s. `Signal.asend`
  (`D/dispatch/dispatcher.py:265-320`) returns `[]` early without receivers (no thread, no task);
  otherwise it runs all sync receivers in one `sync_to_async` call, then every async receiver in
  its own task of an `asyncio.TaskGroup`, even a single one; the tasks share ONE copy of the
  caller's context, which is copied back into the caller's context afterwards (`_run_parallel` /
  `_restore_context`, `:27-63`; Decision 10); an exception propagates.
- **Transactions.** `mark_for_rollback_on_error(using)` marks the connection
  (`needs_rollback = True`, `rollback_exc = exc`) when an exception leaves it inside an atomic
  block (`D/db/transaction.py:111-137`). `Atomic(savepoint=False)` nested in a block pushes `None`
  and only marks the outer block on an exception. [ADR-0011](0011-async-atomic.md) left
  `mark_for_rollback_on_error` out of scope (Decision 1, D6).
- **The engine has no write path.** `ResultKind` has `MULTI`, `SINGLE`, `EMPTY`
  ([ADR-0002](0002-pipeline-contracts.md) Decision 2: "`ROWCOUNT` arrives with updates"); the
  requests are `Compile`, `Execute`, `Convert` (served by `run_core`) and `Evaluate`, `BatchSize`
  (served by `run_scopeless_core`); ADR-0007 Decision 1 names `Atomic` / `Savepoint` and
  `SendSignal` and leaves their shape to their first consumer. #21 (`aupdate()`) needs the same
  UPDATE path, and #20 / #21 the same rollback marking. The write compilers do not reliably set
  `col_count` / `has_extra_select`, which `compile_statement` reads: only `setup_query` does, which
  the delete compiler never runs and the update compiler skips on its early return.
- **Public surface.** `QuerySet.delete` is `queryset_only` (`D/db/models/query.py:1388`), so a
  manager has no `delete()`; `aobjects` follows the manager (ADR-0009). Django's
  `QuerySet.adelete` and `Model.adelete` are `sync_to_async` of the sync methods.
  `QuerySet.delete` keeps `_prefetch_related_lookups`, so a sync delete of a QuerySet with
  `prefetch_related` runs the prefetch queries while collecting; `evaluate_list` refuses them
  (*clarified 2026-12-22 (#17, PR #102): it runs them now; the deletion still ignores them, as decided
  below*).

## Options
### A - `async def` port of `Collector`
+ shortest path. - mixes I/O into the ported logic against ADR-0007, needs a database for every
test, and leaves no point where an unsupported handler is refused before the first write.

### B - One core that collects and deletes as it goes
+ one generator. - the collect phase runs user code outside `compile_scope` and the delete phase
compiles inside it, so the core would need both runners' requests, which ADR-0007 forbids mixing;
an error found late in the collect phase could come after writes.

### C - Two cores and an immutable plan
`collect_core` (driven by `run_scopeless_core`, requests `Evaluate` / `BatchSize`) builds a frozen
`DeletionPlan`; `delete_core` (driven by `run_core`) executes it with new write requests.
+ every refusal and every Django error of the collect phase comes before any write; the plan is
inspectable in unit tests; each core runs under the scope rule it needs. - more request types
in the engine, and one more `await` boundary between collecting and deleting than Django has.

## Decision
**C.**

1. **Public API.** `aq(qs).adelete()` returns `(int, dict[str, int])`, as `QuerySet.delete`. It
   runs Django's checks first and in Django's order: `_not_support_combined_queries("delete")`
   (`NotSupportedError`), a sliced query, `distinct(*fields)` and `values()` / `values_list()`
   (each `TypeError` with Django's message); then the delete query is `_chain()` with
   `_for_write = True`, `select_for_update = False`, `select_related = False` and
   `clear_ordering(force=True)`, the alias is its `.db` (the write router), the collector's
   `origin` is the wrapped Django QuerySet, and the QuerySet's `_result_cache` is reset after the
   delete. Before any of this, a QuerySet whose class overrides `delete()`, `adelete()` or
   `_raw_delete()` (a `delete` / `adelete` / `_raw_delete` that is not Django's own function
   object, e.g. a soft delete that only sets a flag, an async one that Django's `qs.adelete()`
   would call, or a `_raw_delete` that Django's delete calls for a fast delete) is refused with
   `NotImplementedError` when `adelete()` is called: running the ported `QuerySet.delete` would
   ignore the override and hard-delete with cascades, irreversibly, where `qs.delete()` and
   Django's `qs.adelete()` call it. The collect core refuses in the same way a fast-delete
   QuerySet of a related model (its base manager's QuerySet class) that overrides `_raw_delete`,
   before any write. *Amended 2026-12-22 (#22, PR #94): and, before any write too, a `SET_NULL` or
   `SET(value)` relation whose related QuerySet class overrides `update()`: Django's
   `Collector.delete` updates those rows with `update()` on that QuerySet, unevaluated, so it calls
   the override, which the ported UPDATE would bypass. The refusal does not depend on whether a row
   references the deleted ones: once its collect phase succeeds, Django calls `update()` in either
   case. `SET_DEFAULT`, and the NULL update of a nullable CASCADE where constraint checks cannot be deferred, are not refused:
   Django evaluates those rows and updates them with `UpdateQuery.update_batch`, never with
   `update()`.* The instance form has the same hazard when the model class overrides `Model.delete()`
   (Django's `Model.adelete` calls the override); whether `adelete(obj)` refuses it the same way is
   decided in #22's last PR. *Amended 2026-12-22 (#22, PR #104): it does: a model whose `delete` or
   `adelete` is not Django's own function object (its own override, or one inherited from an
   abstract base, a mixin or an MTI parent) is refused with `NotImplementedError` when
   `adelete(obj)` is called, before it returns its coroutine; the caller calls the model's own
   method. Inside such a method, `aq(Model.objects.filter(pk=self.pk)).adelete()` deletes the row
   (Django's `QuerySet.delete` does not call `Model.delete` either).*
   *Clarified 2026-12-25 by [ADR-0019](0019-async-model.md) (#120, PR #125): the `adelete()` of the mixin
   `AsyncModel` is not such an override.*
   *Amended 2026-12-25 (#132, PR #137): each of these overrides may have a declared async version, which is then called; `adelete_base(self)` and
   `aq_base(self).adelete()` are what Django's `super().delete()` is. Without one the refusals stand, and a `_raw_delete()` that a cascade reaches has no way out ([ADR-0023](0023-declared-async-overrides.md) Decisions 1 to 4, 8, 9).*
   Instances reached by cascade are deleted without calling
   `Model.delete`, as in Django. The delete query also drops its `prefetch_related` lookups, and so does every QuerySet
   the collect core evaluates (related objects, `GenericRelation` targets, deferred MTI parents):
   the collected instances do not need them (a divergence in query count, and the receivers' instances carry no prefetched
   caches). It also loads every field (its deferred loading is cleared: the collector may read a
   deferred field, a foreign key's `to_field` target, which Django loads with one query per
   instance) and is in `FETCH_RAISE_PEERS`. `adelete` is queryset-only, as in Django:
   `Model.aobjects.filter(...).adelete()` works, while `Model.aobjects.adelete` and
   `Model.aobjects.delete` raise `AttributeError` (a name that is `queryset_only` on the bound
   manager's QuerySet class and that the bound Django manager's class does not define - a lookup
   on the class, so a manager property of that name never runs (an `AsyncObjects` subclass's own
   attribute still wins at step 2; a Django manager class that defines `delete` keeps the
   blocking table, one that defines its own `adelete` gets the coroutine refusal of ADR-0009
   Decision 3), checked before the blocking tables; this
   supersedes in part ADR-0009 Decision 3 step 4), and so does `adelete()` on the wrapper of a
   manager itself (`aq(Model.objects)`, `aq(author.books)`: Django's managers have no `delete()`,
   so the whole table is never deleted without `.all()` or a filter; this clarifies ADR-0006
   Decision 1; `adelete` checks this when it is called, before it returns its coroutine); `delete` on that wrapper still raises `SyncEvaluationError` (ADR-0006 Decision 2). The instance form is the free function
   `asyncopation.deletion.adelete(obj, *, using=None, keep_parents=False)`, re-exported lazily from
   the package root like `afetch` (implemented in #22's last PR). *Amended 2026-12-22 (#22, PR #104):
   anything but a model instance raises `TypeError` and an instance without a pk Django's
   `ValueError`, both when it is called; the alias is `using`, or the write router's answer for the instance; the
   collector's `origin` is the instance. A field the instance defers and the relations read (a
   foreign key's `to_field` target, the link to an MTI parent) is loaded first with one query, on
   the alias the instance was loaded from, where Django loads it through the instance's fetch mode
   (on the same alias).* Django's own
   `QuerySet.adelete` and `Model.adelete` (`sync_to_async`) are not touched and keep running the
   sync ORM in a thread; the README says so.

2. **Two phases.** `asyncopation.deletion` holds `collect_core`, `delete_core` and the entry
   functions. `DeletionPlan` is a frozen dataclass, internal in #22 and shallow-frozen (the
   instances in it are the caller's, and their pks become `None`): `using`, `origin`, `data`
   (model -> instances, sorted by pk and in `sort()` order), the pk list of every model,
   `fast_deletes` (QuerySets), `field_updates` (`(field, value)` -> the combined lazy QuerySet,
   built with `reduce(or_)` in the collect phase because `QuerySet.__or__` may call the model's
   `_base_manager`, and the pks of evaluated objects) and `dependencies`. `collect_core` is driven
   by `run_scopeless_core` because its synchronous stretches build QuerySets through
   `_base_manager`, run routers, `field.get_default()` and model code (reading `pk` included).
   `delete_core` is driven by `run_core(core, plan.using)` and reads only the plan, model `_meta`
   and the signal registry; the entry function resets the pk attnames after `run_core` returned,
   outside `compile_scope`. Everything `collect` decides (`ProtectedError`, `RestrictedError`, an
   unsupported handler, a refused model) is raised before the first write. The reads of the
   collect phase run outside the delete's transaction, as in Django when no outer block is open
   (`Collector.collect` runs before `atomic()`); inside an `async_atomic` block they run on its
   pinned connection.

3. **The pure half.** `_django/deletion.py` ports the parts of `Collector` without I/O with their
   names and branch order: `add` (its `if not objs` is evaluated by the core first), `add_dependency`,
   `add_field_update`, `add_restricted_objects`, `clear_restricted_objects_from_set`,
   `can_fast_delete`, `_has_signal_listeners`, `related_objects`, `sort`,
   `get_candidate_relations_to_delete` (reused as it is), the error messages of `ProtectedError` /
   `RestrictedError` (Django's classes are raised), and the handler classification of Decision 6.
   `instances_with_model` is inlined in the delete core, which iterates the plan. The generators
   in `asyncopation/deletion/` port `collect`, `delete`, the `QuerySet.delete`
   preamble and, in #22's last PR, `Model.delete`; the write cores of Decision 8 live in the
   engine (`engine/write.py`), so #21 reuses them without depending on `deletion`. Each Django
   function they port carries a `# Ported from` header, a `ported = true` ledger row and an AST pin
   (`tests/support/ported_drift.py`). ADR-0007 Decision 5's #6 sentence ("the model for
   `pre_sql_setup` and the Collector") already covers this layout.

4. **The collect core.** Every QuerySet truthiness or iteration of `collect` becomes an
   `Evaluate(queryset)` (the result cache is filled, so `add` and the handlers see the cached rows
   as in Django); `get_del_batches` asks `BatchSize(using, fields, len(objs))` (`max(..., 1)` kept);
   `clear_restricted_objects_from_queryset` evaluates its filtered QuerySet with `Evaluate`;
   CASCADE recurses with `yield from`. The non-referenced fields of a related model are deferred
   (`.only(...)`) as in Django, except when building an instance may read one (`post_init` has a
   receiver for the model, or a class in its MRO below `Model` overrides `__init__` or
   `from_db`): such a read would fail (a synchronous load during `__init__` / `post_init`, before
   `from_db` sets the fetch mode; `FieldFetchBlocked` after it), where Django runs one query per
   instance, so every field is loaded (a divergence in the SELECT's columns only). Nor are the
   related objects of a PROTECT or RESTRICT relation deferred: they end up in
   `ProtectedError.protected_objects` / `RestrictedError.restricted_objects`, which the caller
   reads after the error (`str(obj)`), where Django lazy-loads a deferred field; the delete's
   statement count is Django's (Django's later lazy loads in `str(obj)` are not part of it), only
   the SELECT's columns differ. A collect run uses one alias (every sub-QuerySet is
   `.using(using)`), so `can_defer_constraint_checks` is read once by the `asyncopation.deletion`
   entry function from the compile-only wrapper of the alias after `ensure_driver` (a `_django`
   accessor, as `supports_select_for_update_with_limit` is read) and passed to the core: no new
   scopeless request, and the core never sees a wrapper. No `Batch`: the statements run
   sequentially in Django's order. *Amended 2026-12-22 (#22, PR #104): the deferred fields of
   the caller's own instance (Decision 1) are the exception to the one alias: they are read on
   `obj._state.db`, as Django reads them, which may differ from `using`. The feature flag is still
   that of `using`, where every other statement runs.*

5. **The delete core.** `delete_core(plan)` follows `Collector.delete`: the single-object fast path
   is `MarkForRollbackOnError(delete_batch core)`; otherwise one `Atomic(core, savepoint=False)`
   whose core sends `pre_delete` (`SendSignal`, yielded only while `pre_delete.has_listeners(model)`
   is true, checked for each instance, which is what `Signal.asend` does with no live receivers
   for the sender (it starts no thread and no task); a receiver connected by an earlier receiver is
   honoured for the later instances, and a deletion without receivers sends no request at all), runs the fast deletes (`_raw_delete`: `Compile` +
   `Execute` of a `DeleteQuery`, `ROWCOUNT`), the field updates (the minimal UPDATE of Decision 8
   under `MarkForRollbackOnError` for a lazy QuerySet, as `QuerySet.update` does; `update_batch`
   for objects), runs `delete_batch` per model over the reversed pk lists (`GET_ITERATOR_CHUNK_SIZE`
   chunks, rowcounts summed, `None` added as Django adds it) and sends `post_delete` after each
   model (reversed instance order, the same per-instance listener check). The pk attnames are set to `None` by the entry function once
   the run returned (Decision 2), not after a failed or cancelled run. The count dict is built as
   Django builds it (the fast path keeps a 0 count, the atomic path drops it). The plan is not
   mutated.

6. **`on_delete` recognition.** By identity with Django's objects: `CASCADE`, `PROTECT`,
   `RESTRICT`, `SET_NULL`, `SET_DEFAULT`, `DO_NOTHING`, `DB_CASCADE`, `DB_SET_NULL`,
   `DB_SET_DEFAULT` (the last four through Django's `SKIP_COLLECTION`, read through `_django`, so a
   new member is a drift-test failure, not a silent skip). `SET(...)` is a closure, so it is
   recognised by its shape: `__module__ == "django.db.models.deletion"`, a `__qualname__` of
   `SET.<locals>.set_on_delete` and a `deconstruct()` that returns
   `("django.db.models.SET", (value,), {})`; the value comes from `deconstruct()`, the handler is
   never called. A drift test pins `SET(1).__module__`, `__qualname__`, `deconstruct()` and the
   members of `SKIP_COLLECTION`. A non-callable value is `SET(value)` and implemented in the core
   (`lazy_sub_objs` kept); a callable value is `SET(callable)`. `SET(callable)` and any other
   callable raise `NotImplementedError` naming the model, the field and #22. The refusal happens
   when `collect` reaches the relation, right after the `SKIP_COLLECTION` check and before
   `can_fast_delete(related_model, ...)` and `BatchSize`, so at a relation it does not depend on
   related rows existing (Django would succeed when no row references the deleted objects,
   because it never calls the handler then); which relations are reached still depends on the data
   (collect descends only through rows it found). Django's documented idiom
   `on_delete=SET(get_sentinel_user)` therefore makes every `adelete()` that reaches it fail; the
   README names it. DB_* relations are skipped as in Django (the database applies them);
   `force_collection` is not ported.
   *Amended 2026-12-25 (#132, PR #137): `SET(callable)`, the function of a `SET_DEFAULT` default and custom handlers are supported: the collect core
   (Decision 4) calls them between two reads, outside any scope, or awaits their declared async version through the request `Await` (Decision 7); a handler gets loaded rows with every field and a
   collector that records. They are called only for rows that exist, as in Django. The delete core (Decision 5) awaits the version of a related `update()` inside its transaction ([ADR-0023](0023-declared-async-overrides.md)).*

7. **Engine write requests** (the ADR-0007 Decision 1 amendment). All are served by `run_core`;
   `run_scopeless_core` refuses them with `TypeError` (the existing `_require` rule).
   - `ResultKind.ROWCOUNT` (the ADR-0002 Decision 2 amendment): `Compile(query, ROWCOUNT)`
     compiles a `DeleteQuery` or `UpdateQuery`; a ROWCOUNT `CompiledQuery` does not read
     `col_count` / `has_extra_select` (write compilers do not reliably set them); `Execute` of it is
     answered by `ExecResult.rowcount` of `executor.execute()`, and by `None` for an EMPTY query
     (no statement I/O, no event), as `execute_sql(ROW_COUNT)`.
   - `Atomic(core, savepoint=True)`: answered by the result of `core`, run by a nested
     `run_core(core, alias)` inside `async_atomic(alias, savepoint=...)` on the run's alias. The
     nested run re-resolves the executor (now pinned) and the compile `autocommit` flag inside the
     block, as ADR-0007 Decision 1 requires. Any `Exception` leaving the nested run leaves the
     block first (rollback or mark, ADR-0011) and is then thrown into the outer core at its
     `yield`: the nested core's own error, the nested runner's `_require` `TypeError`, and
     ADR-0011 Decision 7's `TransactionManagementError` when the nested core swallowed an error
     and returned. A cancellation closes the nested core, exits the block and ends the outer run
     with `close()`. `durable` is added when a core needs it. #21's `get_or_create` uses
     `savepoint=True`, so the separate `Savepoint` request of ADR-0007 is added only if a core
     needs a savepoint without a block. Paired enter / exit requests were rejected: a core cannot
     yield an exit request from a `finally` during `GeneratorExit`, so the runner would have to
     track open blocks and exit them itself, duplicating ADR-0011's exit handling (Decisions 5
     and 6).
     *Amended 2026-12-22 (#20, PR #106): `get_or_create` is an `async def` function over `async_atomic`, not a core
     ([ADR-0014](0014-async-writes.md) Decision 12).*
   - `MarkForRollbackOnError(core)`: answered by the result of `core`, run by a nested `run_core`
     inside the transaction layer's port of `mark_for_rollback_on_error(using)`: when an
     `Exception` leaves it, the current executor of `using` is pinned with a transaction state and
     the current task owns it (`check_owner()` passes), the state is marked
     (`needs_rollback = True`, `rollback_exc = exc`, ADR-0011 Decision 8); otherwise nothing is
     marked (a child task's `ConcurrentQueryError` never marks its parent's transaction); the
     exception propagates either way. Any `Exception` marks, as in Django, whose
     `mark_for_rollback_on_error` marks on every exception inside an atomic block: also an error
     raised before anything reached the server, such as the owner task's own `ConcurrentQueryError`
     (a stream still in flight on the pin) or a compile error. It lives in
     `asyncopation.transaction.atomic` (that module's `__all__` lists it for the engine's import);
     it is not exported from `asyncopation.transaction` (whose `__all__` is unchanged) and becomes
     public API only if #20 / #21 decide so. Engine imports transaction downward.
     *Amended 2026-12-22 (#20, PR #106): it stays internal (ADR-0014 Decision 9).*
   - `SendSignal(signal, sender, named)`: answered by `await signal.asend(sender=sender, **named)`,
     served outside `compile_scope`, like `Convert`, because receivers are user code that must see
     Django's real connection registry. An exception from a receiver is thrown into the core; the
     delete core does not catch it, so it leaves the `Atomic` block, which rolls back. The
     receivers' limits follow from direction 1 and are listed in Decision 10.

8. **Minimal UPDATE** (`_django/update.py` + `engine/write.py`). `QuerySet.update`'s execution part
   and `SQLUpdateCompiler.pre_sql_setup` / `execute_sql` are split at their I/O. The pure halves
   prepare the `UpdateQuery` (`chain(UpdateQuery)`, `add_update_values`, the inlined ordering
   annotations, `clear_select_clause`) and decide whether `pre_sql_setup`'s pk `SELECT` does I/O
   (related updates, or `must_pre_select`: more than one table without `update_can_self_select`).
   Only then is it split out: the core yields `Compile` + `Execute` (MULTI) for it (its rows are
   one chunk), applies Django's `pk__in` filter and `related_ids`, and compiles the UPDATE from a
   copy of the prepared query on which `pre_sql_setup`'s early return holds (no `related_updates`
   and one active table: the `pk__in` filter replaces the where clause and only the base alias
   keeps a reference count), so compiling it does no I/O; the ancestor updates come from
   `get_related_updates()` as in Django. Otherwise Django's `pre_sql_setup` runs unchanged at
   compile time. The core yields `Compile` + `Execute` (ROWCOUNT) for the UPDATE and then for each
   ancestor update, with `execute_sql`'s count rule (never `None`). `update_batch` prepares each
   chunk from its own copy and uses ROWCOUNT, discarding the count (Django uses `NO_RESULTS`; no
   new `ResultKind`); `delete_batch` and `_raw_delete` are cores over the same requests. MySQL /
   MariaDB features (`update_can_self_select`, `delete_can_self_reference_subquery`) are read
   from the compile-only wrapper inside `compile_scope`, which carries the server data after
   `ensure_driver` (ADR-0008). `update_core(query, using)` takes the alias its compiler is built
   for (Django's `get_compiler(using)`) and refuses, with `RuntimeError`, a `using` whose
   `connections[using]` is not the compile-only wrapper of the scope it runs in (Django's real
   wrapper, whose MySQL features may query the server): the core checks the compiler's
   `connection` against `compile.wrapper.CompileOnlyMixin`, an `engine -> compile` import the
   layering allows; the UPDATE rowcount is the matched-row count because the asyncmy
   driver connects with `FOUND_ROWS` as Django's backend does (ADR-0003). `aupdate()` stays "not
   implemented" until #21 reuses this.

9. **Temporary refusals until #22's last PR** (`NotImplementedError` naming #22, raised in the
   collect phase before any write): a model with a concrete parent reached by `collect` (the MTI
   parent pointer of `:322`), and a private field with `bulk_related_objects` (`GenericRelation`;
   its port warms the ContentType cache with the loader of PR #83 first). In that PR the parent
   pointer is never read through its descriptor (under `FETCH_RAISE_PEERS` it raises even when
   no query is needed, and on an instance loaded by the sync ORM it would do sync I/O): a parent
   whose fields are all loaded is built as `ForwardOneToOneDescriptor.get_object`'s parent-link
   branch builds it (ported, no query); deferred parents are loaded with one `pk__in` `Evaluate`
   per batch on `using`, instead of Django's one query per object under `FETCH_ONE` (a divergence
   in query count only). `keep_parents` arrives with the instance `adelete()`.
   *Amended 2026-12-22 (#22, PR #104): both refusals are lifted, as described above. The children of
   one batch whose parent field is deferred get their parents from one `Evaluate`; a link that is
   not the child's primary key and is deferred itself is loaded before, with one query for the
   children; a parent already cached on the child is used as it is; a missing parent row raises the
   parent model's `DoesNotExist`, as Django's query does. The parents are read on `using`, where
   Django asks the read router with the child as its hint. A `GenericRelation`'s rows are
   collected with the ContentType looked up on `using` (one `Evaluate` on a cold cache). When that
   row is missing the collect phase raises `ContentType.DoesNotExist`, as the loads of
   [ADR-0010](0010-async-fetch-modes-afetch.md) Decision 7 and
   [ADR-0012](0012-content-type-cache-priming.md) Decision 5 do, where Django creates the row. A
   private field whose `bulk_related_objects` is not Django's own stays refused in the collect phase
   (`NotImplementedError`): it is user code that may query synchronously. The parent links and the
   deferred keys go through the ports of ADR-0010 and share their refusals and limits (Decisions 2
   and 4 there): a parent-link descriptor or a deferred field's descriptor that is not Django's
   own, and for the deferred keys a base manager that locks its rows, raise `NotImplementedError`,
   and a `refresh_from_db()` override is not called.* *Amended 2026-12-26 (#147, PR #150): so does, for the deferred keys, a base manager
   whose QuerySet class has its own `get()` or a declared `aget()` ([ADR-0023](0023-declared-async-overrides.md) Decision 11).*

10. **Divergences and limits** (documented in the README):
    - one more `await` boundary between the collect reads and the delete transaction (with no
      outer block the collect reads were not in the delete's transaction in Django either);
    - `SET(callable)` and custom handlers are refused; a SET_DEFAULT default that does sync I/O
      raises `SynchronousOnlyOperation`; the Decision 6 refusal timing;
    - `prefetch_related` lookups are dropped from the delete query (Decision 1): fewer queries, and
      the receivers' instances carry no prefetched caches; its deferred fields are loaded, and a
      related model whose instances may read a deferred field while they are built is loaded
      whole (Decision 4): different SELECT columns, fewer queries;
    - `adelete()` on `aq(manager)` and `Model.aobjects.delete` / `adelete` raise `AttributeError`
      (Decision 1); a QuerySet whose class overrides `delete()`, `adelete()` or `_raw_delete()`
      is refused with `NotImplementedError` (Decision 1) - a `_raw_delete()` override also when
      the QuerySet is not fast-deletable and Django would not call it; *amended 2026-12-22 (#22,
      PR #94): a related QuerySet class that overrides `update()` is refused as soon as `collect`
      reaches it through a `SET_NULL` or `SET(value)` relation (Decision 1), also when Django's
      `collect` would go on to raise `ProtectedError` or `RestrictedError` and never call
      `update()`;*
    - the `prefetch_related` lookups of a related model's `_base_manager` are dropped too
      (Decision 1), and PROTECT / RESTRICT objects are loaded whole (Decision 4);
    - `delete_core` decides the single-object fast path (`can_fast_delete(instance)`, which reads
      the signal registry) after the `await` between the two phases: a receiver connected in
      between makes it take the atomic path and send signals, where Django, with no `await`
      between `collect` and `delete`, decides on the registry as it was at `collect`;
    - the delete query is `FETCH_RAISE_PEERS` even when the caller set another fetch mode on the
      QuerySet it passed: deliberate, the collected instances never lazy-load (receivers below;
      *amended 2026-12-22 (#22, PR #104): the instance passed to `adelete(obj)`, and a parent
      already cached on it, are the caller's own objects and keep their fetch mode*);
      a wrapper over a QuerySet whose cache was filled (wrapped as it is, ADR-0006 Decision 1)
      reads through a raising clone after its own `adelete()`, but another wrapper over the same
      QuerySet object, whose cache that delete emptied, evaluates it in the caller's fetch mode
      (a lazy access then raises `SynchronousOnlyOperation` instead of `FieldFetchBlocked`; the
      rows are Django's);
    - *Clarified 2026-12-25 by [ADR-0016](0016-django-connection-guard.md) (PR #114): what a sync receiver writes on Django's connection inside the
      delete's transaction is refused (`TransactionEscapeError`, which rolls the delete back) and what it reads there warns,
      unless `allow_django_connection()` is open; the item below describes that case;*
    - receivers (direction 1, [ADR-0001](0001-connection-ownership.md) Decision 9): sync receivers
      run in a thread on Django's sync connection, outside the delete's transaction, so their
      writes are not rolled back with it, Django's `transaction.on_commit` runs immediately there,
      and they can wait on row locks the transaction holds (indefinitely on PostgreSQL by default;
      set `lock_timeout` / `innodb_lock_wait_timeout`). Async receivers run in child tasks of
      Django's `TaskGroup`, so inside the delete's transaction they cannot query the deleting
      alias through asyncopation or call `on_commit` (`ConcurrentQueryError`, the owner rule,
      ADR-0001 Decision 3; ADR-0011 Decision 10); a receiver using Django's native `a*` methods
      runs on Django's sync connection with the sync receivers' caveats. Collected instances use
      `FETCH_RAISE_PEERS` ([ADR-0010](0010-async-fetch-modes-afetch.md) Decision 1), so a receiver
      loads relations with `afetch()` and cannot lazy-load (*amended 2026-12-22 (#22, PR #104): on
      the instance passed to `adelete(obj)`, when the sync ORM or another fetch mode loaded it, a
      lazy access raises `SynchronousOnlyOperation` in an async receiver and runs a query on Django's
      connection in a sync one*). Without receivers `asend` returns
      without a thread or a task. (*Amended 2026-12-26 (#105, PR #149): what this item says about async receivers, above and below, is Django 6.1. Its development version (5af01c5) awaits them
      one after the other in the caller's task and Context, so none of them has a sibling and a receiver may use the caller's
      block. The repairs below stay for `sync_to_async` and for tasks that share a Context.*) All async receivers of one send run in **one shared Context**,
      which Django copies back into the caller's: one receiver's `async_atomic` pin is visible to
      its sibling receivers on any alias, so a sibling's query on that alias raises
      `ConcurrentQueryError` (the owner rule) where the sync ORM runs both. A receiver keeps its
      own block's connection and transaction even when a sibling's nested `Signal.asend` or
      `sync_to_async` (every Django native `a*` method) writes a stale copy of the shared Context
      back, and a sibling opening a block on the same alias is refused (`ConcurrentQueryError`)
      instead of replacing the first, also after such a write-back (ADR-0001 Decision 3). Such a
      write-back can put a receiver's closed pin back into the shared Context, where a sibling's
      later query on that alias raises `ConcurrentQueryError`. Before each send `adelete()` puts
      the open pins of the caller's Context back into its mapping, so the receivers see the
      caller's block even when a sibling's write-back dropped its entry (they are refused instead
      of borrowing or opening an independent transaction); when the send returns it removes from
      the caller's Context the pins of that Context whose blocks closed during the send and keeps
      the open ones, including a pin that a task sharing the caller's Context opened during the
      send (merged, not overwritten: the caller's Context may itself be shared), and keeps a pin
      of the caller's Context that was already closed before the send and a pin inherited from
      another Context, closed before or during the send (their later use still raises for any
      task but their owner, ADR-0001 Decision 5). A pin of the caller's Context whose block closed during the send through an
      exit run in another Context (a finalizer) is dropped, so a query that would have raised
      borrows. A receiver's pin left open after the send (a suspended async generator holding
      it) stays visible to the caller, whose next query on that alias raises
      `ConcurrentQueryError`. A task a receiver creates between a write-back and the receiver's
      next statement inherits no pin. Outside `adelete()`'s sends nothing cleans up: after a
      `Signal.asend` or `sync_to_async` the user awaits, or one of Django's own - the ASGI handler
      awaits `request_started.asend` in the task that then runs the request, so a receiver's closed
      pin revived there fails the request's queries on the alias until the request's task opens a block on
      that alias (the block replaces the entry and its exit removes it) - a revived closed pin
      makes the next query on its alias raise (README receiver limits, ADR-0001 Decision 3). The
      ADR-0005 scoped hooks (`observe()`, `intercept()`, and with them `capture_queries` /
      `assert_num_queries`) live in a contextvar too and are exposed to the same write-backs inside
      one send (a sibling's registration dropped; one put back after its block exited is ignored,
      since `active()` skips exited registrations); not addressed by #22, tracked in
      #97 (ADR-0005 Decisions 6 and 7 point there) - *amended 2026-12-22 (#97, PR #108): resolved, the
      hooks keep their registrations per Context (ADR-0005 Decision 6)*;
    - an `adelete()` failure caught inside `async_atomic` leaves the transaction marked, so the
      block raises at its exit (ADR-0011 Decision 7), where Django's block rolls back silently;
      *amended 2026-12-22 (#22, PR #94): this holds for a failure of the delete phase (a database
      error, a receiver's exception) in the task that owns the block. A failure of the collect phase
      comes before the delete's `async_atomic` and marks nothing: after a `ProtectedError`, a
      `RestrictedError` (as in Django) or a refusal the block goes on and commits. A database error
      of a collect read does not mark it either, but leaves the transaction as the database left it
      (PostgreSQL refuses further statements and rolls back at COMMIT, as under Django), and a lost
      connection breaks the block (ADR-0011 Decision 7);*
    - no parallel `Batch` in the collect phase; no `force_collection`; the deferred MTI parents in
      one query (Decision 9);
    - *Amended 2026-12-25 (#132, PR #137): `SET(callable)` and custom handlers run (Decision 6); what a handler cannot do with
      the recording collector is in [ADR-0023](0023-declared-async-overrides.md) Decision 5;*
    - *added 2026-12-22 (#22, PR #104): `adelete(obj)` refuses a model that overrides `delete()` or
      `adelete()` (Decision 1); a private field with its own `bulk_related_objects` and the
      overrides ADR-0010's ports refuse are refused, a missing ContentType row raises instead of being
      created, and the MTI parents are read on the deleting alias, not the read router's
      (Decision 9). The parents loaded in one query are matched to their children in Python, so a
      string key that differs from the parent's only by case or trailing spaces, which a MySQL /
      MariaDB collation accepts, raises `DoesNotExist` (as Django's own `prefetch_related` misses
      it). What the delete has to read of the instance (its parents, a deferred key) is loaded whatever
      its fetch mode: under `FETCH_RAISE`, where `obj.delete()` of a multi-table child, or of an
      instance deferring a key a relation reads, raises `FieldFetchBlocked` and deletes nothing, `adelete(obj)` deletes.*

## Consequences
+ The collect phase is unit-testable over a recording driver and inspectable as a plan; every
  Django error of the collect phase and every refusal comes before a write.
+ #21 gets `ROWCOUNT`, the minimal UPDATE, `Atomic` and `MarkForRollbackOnError` ready-made.
- `run_core` grows three request branches; the read path must not slow down (bench-micro on the
  PR that adds them).
- Receivers are limited as Decision 10 lists: async receivers cannot query the deleting alias or
  call `on_commit` inside the delete's transaction, and sync receivers work outside it. A future
  ADR may serve model signals in the owner task if these limits turn out to be unacceptable.
- More ported Django code under drift pins: `Collector` (`collect`, `delete`, the pure methods),
  `get_candidate_relations_to_delete`, `SKIP_COLLECTION` and the `SET` closure shape,
  `DeleteQuery.delete_batch` / `do_query`, `UpdateQuery.update_batch`, `QuerySet.update`,
  `QuerySet._raw_delete`, `SQLUpdateCompiler.pre_sql_setup` / `execute_sql`, the `Query`
  attributes `related_updates` / `related_ids` / `alias_refcount` and the methods
  `count_active_tables` / `reset_refcounts`, `GET_ITERATOR_CHUNK_SIZE`,
  `mark_for_rollback_on_error` and the parent-link branch of
  `ForwardOneToOneDescriptor.get_object`; *added 2026-12-22 (#22, PR #104): `Model.delete` and
  `GenericRelation.bulk_related_objects`.*

## Validation
This makes the collector items of ADR-0007 Validation concrete:
- unit: over a recording driver, `collect_core` yields `Evaluate` / `BatchSize` in Django's order
  and returns the expected plan (data order, pk lists, fast deletes, field updates,
  dependencies), including batches split at a `bulk_batch_size` boundary; `delete_core` yields
  the fast path (`MarkForRollbackOnError` + one ROWCOUNT DELETE) or `Atomic` with `SendSignal` /
  `Compile` / `Execute` in Django's order; an unsupported handler and a refused model raise
  `NotImplementedError` before any write request; the `on_delete` classifier recognises every
  built-in handler, `SET(value)` and `SET(callable)`, and rejects a look-alike from another
  module.
- unit: a QuerySet class overriding `delete()`, `adelete()` or `_raw_delete()` raises
  `NotImplementedError` when `adelete()` is called, before any request; a related model's
  fast-delete QuerySet overriding `_raw_delete()` is refused by the collect core before any write
  *(amended 2026-12-22 (#22, PR #94): and so is a `SET_NULL` / `SET(value)` relation whose QuerySet
  class overrides `update()`)*;
  no `SendSignal` request without listeners, and a receiver connected by an earlier receiver is
  sent the later instances.
- differential: PROTECT / RESTRICT error objects are fully loaded with Django's statement count;
  a `_base_manager` with `prefetch_related` issues no prefetch query.
- unit (fake driver): two async receivers of one send pinning different aliases both keep their
  pins and run in their own transactions; with one receiver awaiting a nested `Signal.asend` and,
  separately, `sync_to_async`, a sibling receiver's open block keeps its executor and its
  statements run on its pinned connection, at pin level and through `SendSignal`; after the send
  the caller's mapping holds no pin of its Context closed during it and still holds its own, also
  when the caller shares its Context with a task that opens or closes a pin during the send, and
  it still holds a pin of its Context closed before the send and a pin inherited from another
  Context, closed before or during the send (their use raises), also when a receiver raises
  after a reviving write-back or the send is cancelled (the merge runs in a `finally`); a delete
  run inside a receiver keeps its own receivers refused after a sibling's write-back dropped its
  entry (the open pins are put back before the send); a weak receiver that dies during one send is
  not called by the next; the documented limits (a receiver's pin left open after the send stays
  visible to the caller; a task created in the drop window borrows; a sibling's query on a
  revived closed pin raises; another wrapper over the same cached QuerySet reads in the caller's
  fetch mode) are characterization tests (`test_limit_*` in the connection and engine suites,
  `test_another_wrapper_over_the_same_queryset_reads_*` in the deletion suites); a sibling querying
  the other's pinned alias gets `ConcurrentQueryError`, and so does a sibling opening a block on
  the same alias, also after a write-back (the first block keeps its pin; the refused pin returns
  its connection - the fake driver's release record - and ends its in-flight unit); a sync
  receiver next to an async one changes nothing.
- unit: `Model.aobjects.delete` / `adelete` and `aq(manager).adelete()` raise `AttributeError`,
  `aq(manager).delete` raises `SyncEvaluationError`; the delete query has no deferred fields and no
  prefetch lookups; a related model with a `post_init` receiver, and one with an `__init__` or
  `from_db` override, is not deferred.
- unit: `run_core` serves the new requests (ROWCOUNT, EMPTY -> `None` with no event, nested
  `Atomic` / `MarkForRollbackOnError`, `SendSignal` outside the scope) and `run_scopeless_core`
  refuses them; the shared throw / close / note contract table covers the nested runs;
  `mark_for_rollback_on_error` marks only for the owner task; the sync runner in `tests/support/`
  serves the new requests over Django's own cursor and transaction.
- unit: the prepared UPDATE compiles with no I/O on the compile-only wrapper for an MTI related
  update, a MySQL multi-table update (`must_pre_select`) and a PostgreSQL multi-table update (the
  subquery path); `update_batch` across two chunks keeps the related updates.
- integration (`writable_db`): the raw delete and update cores match `_raw_delete` / `update` /
  `update_batch` in rowcount and remaining rows, in autocommit and inside `async_atomic`; a
  failure inside an `async_atomic` block leaves the same rollback mark as Django; `gather` of two
  deletes inside a block: the child gets `ConcurrentQueryError` and the parent is not marked.
- differential (`writable_db`, against the sync ORM): the return value (total and per-model dict),
  remaining rows per table, `ProtectedError` / `RestrictedError` (message and object sets),
  `pk = None` after the delete, signal order and arguments (`origin` compared by type, model and
  SQL, not identity), query counts with BEGIN / COMMIT counted (the #9 decision; Decision 9's MTI
  divergence and Decision 1's prefetch divergence excepted), a delete inside `async_atomic` and
  its rollback, a delete across the `GET_ITERATOR_CHUNK_SIZE` boundary; the harness models cover
  PROTECT, RESTRICT (including a diamond where a CASCADE path resolves it), SET_NULL, SET_DEFAULT,
  `SET(value)`, DO_NOTHING, the DB_* handlers and an MTI child that is a cascade target.
- integration: a cancellation during the atomic path rolls back, sends no `post_delete` after the
  cancel, leaves the pks as they were and returns the pool to its baseline.
- MySQL / MariaDB (run unmarked since PR #70 merged the asyncmy driver; no `XFAIL_UNTIL_ASYNCMY`): UPDATE
  rowcount (matched rows); MySQL's `update_can_self_select = False` path; the
  `delete_can_self_reference_subquery = False` path (MySQL and MariaDB); the nullable-CASCADE
  `None` update and `sort()` order.
- e2e (#22's last PR, with the instance `adelete()`): an async view deletes a cascade with and
  without `@async_atomic`; a receiver scenario.
- *Added 2026-12-22 (#22, PR #104):* differential: MTI children deleted by QuerySet, by cascade and
  as an instance, `keep_parents`, generic relations (on a cold ContentType cache too), and
  `adelete(obj)` beside `obj.delete()`: counts, rows, errors, signals with the instance as `origin`, the
  statements and the instance's fields afterwards. Unit, over Django's `Collector` and the same
  in-memory rows: deferred parents and links in one query per batch, a cached and a missing parent,
  `keep_parents`, the deferred targets of an instance, a missing ContentType row and the refusals.
- benchmark: `make bench-micro` shows no regression of the read path after the `run_core`
  branches; a write-path micro-benchmark (e.g. `deletion.cascade_120`) is recorded as the
  baseline.
