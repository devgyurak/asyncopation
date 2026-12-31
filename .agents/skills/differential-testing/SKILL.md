---
name: differential-testing
description: Sync-vs-async differential testing harness - snapshots, the differential fixture, Hypothesis QuerySet strategies and how to extend them for new QuerySet features. Use when adding read APIs or debugging result mismatches.
---
# Differential testing

The correctness oracle is Django's own sync ORM: the same QuerySet evaluated sync and through
Asyncopation must give identical snapshots on every backend.

## Pieces (tests/support/)
- `snapshot.py` - `snapshot(obj)` turns a model instance into a hashable tuple
  `(app_label.Model, ((attname, type_name, value)...), ((annotation, type_name, value)...),
  ((cache_name, related_snapshot | None)...))`;
  a field deferred by `only()`/`defer()` is never read and is recorded as
  `(attname, "<deferred>", None)`;
  annotations are the instance's public non-field attributes (`annotation_names()` lists them).
  The 4th element holds objects cached in `_state.fields_cache` (`select_related`, single-valued
  prefetch), recursively and sorted by cache name: a relation that was not loaded has no entry,
  one loaded as `None` is `(name, None)`,
  and an object already on the recursion path (1:1 cycle) becomes `("<ref>", label, pk)`.
  `_prefetched_objects_cache` (multi-valued prefetch: reverse FK, M2M, GenericRelation) follows as
  `(cache_name, ("<prefetched>", rows))`, `rows` being `None` for a QuerySet that is not evaluated.
  `snapshot_result(rows)` keeps order; `field_snapshot(snap, attname, *relation_path)` returns
  `(type_name, value)` of one field (`LookupError` when the relation was loaded as None or the path
  ends on a `<ref>` marker, `KeyError` for a relation that was not loaded or an unknown field).
  Types are part of the snapshot on purpose: drivers differ (Decimal vs float, naive vs aware
  datetime, `memoryview` vs `bytes`, JSON decoding). Values that compare equal but read
  differently are recorded canonically and so differ too: a Decimal keeps its exponent, a float
  its sign (`hex()`), a datetime / time its tzinfo, a `values()` dict its key order.
- `differential.py` - `Outcome(snapshot, error, queries)` (`.rows` for list results),
  `run_differential(build, evaluator)` and `outcome_of(run)` (one counted async outcome, e.g.
  inside a `gather` child). `build` is a zero-arg callable returning a **fresh** QuerySet (never
  share a QuerySet between the two sides: result caches would leak). Exceptions are captured by
  type, so `DoesNotExist` on one side and a row on the other is a mismatch.
- **Query counts are compared by default** (#9): `Outcome.queries` (and `Reading.queries` in
  `read_api.py`) is `((alias, n), ...)` per configured alias, so `async_outcome == sync_outcome`
  also compares how many queries each side ran, on error paths too. The sync side is counted
  with Django's `CaptureQueriesContext` in its worker thread, asyncopation with
  `asyncopation.testing.capture_queries` in the evaluating task, Django core async (`REFERENCE`,
  `counted_in_thread`) in the thread-sensitive worker thread (`tests/support/capture/counts.py`).
  Both sides count BEGIN / COMMIT / ROLLBACK and savepoints (Django 6.1 logs them), so the async
  side of an `atomic()` comparison runs `async_atomic` (`read_api.compare_in_transaction`). A count
  mismatch is a finding: investigate it, never drop the count from the comparison. The afetch
  (`afetch_differential.py`), cores (`core_trio.py`, `fetch_trio.py`, `prefetch_trio.py`, the
  control trace of `transaction/live_cores.py`), peers (`peers.py`), prefetched-manager /
  combination-cache (`alist_cases.py`) and filled-result-cache (`read_api.py`) comparisons count
  each side too (`SyncCounter` / `AsyncCounter`, `counted_sync` / `counted_async`); driver-level
  comparisons run below the executors and have no such count, and compile-only differentials run no
  query. Documented differences (ADR-0005 Decisions 2 and 7): a statement, stream or savepoint call
  the `async_atomic` rollback gate refuses is counted by Django only; in a broken transaction (a
  statement, stream or savepoint call of the block lost the connection or was cancelled) Django also
  counts the ROLLBACK, or COMMIT and ROLLBACK, it still tries, and on MySQL / MariaDB more (the
  later calls, the reconnection's setup statement; counts per backend in Decision 7); an outermost
  COMMIT or ROLLBACK that is the first to find the loss is counted on both sides, Django adding the
  ROLLBACK after a failed COMMIT and, on MySQL / MariaDB, its reconnection's setup statement; inside
  a `TestCase` a rolled-back sync `atomic()` is a savepoint (4 queries against 3); Oracle differs after a
  failed COMMIT and in the release of a savepoint (Decision 7, amended 2026-12-27). Counts only,
  never SQL text (placeholders and savepoint text differ).
- `evaluators.py` - `ASYNCOPATION` (the subject) and `REFERENCE` (Django core async API; used
  for the harness self-check; `counted_in_thread=True`).
- `strategies.py` - Hypothesis strategies producing `QuerySetSpec`s (filters, excludes,
  ordering, slicing, select_related, annotations picked by name from `ANNOTATIONS` and usable in
  the ordering, the `Book.editions` reverse FK - `Count("editions")` without `distinct` because
  `BookEdition` has a composite pk - and an `editions__released__isnull` filter, and one
  `only()` or `defer()` over Book fields and `author__*` paths of the chosen select_related) and
  `build_queryset(spec)` (order: select_related, annotate, only/defer, order_by, slice);
  `annotated_spec()`, `filtered_spec()` and `deferred_spec()` build example-based specs.
  `QuerySetSpec` also has `distinct`, `extra`, `projection` and `none`, drawn only by
  `read_queryset_specs()` (the count / first / exists / get properties); `get_queryset_specs()`
  is the same without slicing (`aget` on a sliced QuerySet is always a `TypeError`);
  `queryset_specs()` keeps its original shape for the `alist` and snapshot properties.
  `projected_specs()` ends a `queryset_specs()` shape in values() / values_list() / flat / named
  rows over Book fields; `expression_projection_specs()` projects expressions
  (`PROJECTION_EXPRESSIONS`: arithmetic, a cast, date truncation, string functions - one over
  a join - and a JSON key as text) and
  `zoo_projection_specs()` every FieldZoo column type and two JSON key transforms (their own spec
  types, `build_expression_projection` / `build_zoo_queryset`, so `QuerySetSpec` keeps its shape).
  `rooted_select_related_specs()` draws select_related over the other root models (`ROOTS`:
  reverse one-to-ones, the self-referential `Category.parent` chain, the multi-table
  `Place` / `Restaurant`, the composite-pk `BookEdition`, `Comment.content_type`, the constraint-less
  `Review.book` whose dangling keys drop their rows from the join, and `Passport.author`, a
  one-to-one to a non-pk `to_field="email"`), with `build_rooted_queryset`.
  `tests/support/afetch_differential.py` compares `await afetch(obj, name)` with Django's
  `getattr(obj, name)` (`FETCH_PEERS`, and `FETCH_ONE`'s dispatch in a peers-tracking `FetchOne`):
  outcome, the state of every parent and peer, statements; `tests/support/fetch_trio.py` runs the
  fetch cores on both runners against Django's `fetch_one` / `fetch_many`.
  `tests/support/deprecations.py` (`differential_allowing_warnings`) builds each side with its
  warnings recorded instead of raised, for deprecated QuerySet calls; `build_locations` /
  `evaluation_locations` record the file each deprecation warning points at instead (the #81
  location pins, `test_warning_location.py` in `tests/unit/query/` and `tests/integration/`).
  Invalid deferrals (defer() of a select_related-traversed FK, or only() that never reaches one)
  make Django raise `FieldError` at compile time; the generator builds one in 20 when select_related is
  not empty, `is_valid_deferral()` classifies a spec, and the random differential test expects
  exactly `expected_error(spec)` (`FieldError` or none) on the sync side and the same outcome on
  the async side (same exception type). `valid_deferred_specs()` yields only valid
  deferrals for properties that need rows (e.g. a snapshot runs no extra query).

## Driver-level comparison (no QuerySet)
Driver tests compare the async driver with Django's sync backend directly:
`compare_with_sync(sql, params, case=..., options=...)` in `tests/support/drivers/reference.py` runs the
same SQL through the opened async driver and through a sync Django `DatabaseWrapper` built from
the same settings and `OPTIONS` (in a worker thread - tests only, never `src/`), normalises both
result sets to `(type name, repr)` pairs and returns a `RowsComparison`; the test asserts the two
sides are equal, so value *and* type drift both fail. Use it for type conversion, `TIME_ZONE` /
`USE_TZ` matrices and `OPTIONS` such as `server_side_binding`.

MySQL/MariaDB has the same helpers against mysqlclient (Django's real sync backend, `mysql-sync`
group; run pytest with `uv run --no-sync`): `compare_with_sync(sql, params, options=...)` and
`compare_outcomes(...)` (rows or the exception class name of each side) in
`tests/support/mysql_reference.py`, `compare_server_data`, `compare_transaction_isolation`,
`compare_open_failure` (`mysql_scenarios.py`), a typed-table column comparison
(`mysql_values.py`) and an errno sweep through a stored procedure (`mysql_errno.py`). Their
fixtures (`scratch`, `typed`, `binary_table`, `signal_procedure`, `two_result_calls`,
`single_no_cursor_driver`) are in
`tests/integration/mysql/conftest.py`; a test that uses mysqlclient needs `readonly_db` (it unblocks
Django's database access).

## Write paths (`adelete()`, `asave()` and the other writes, the engine write cores)
A write is compared on the same seed, so neither side may leave its changes for the other:
Django's side runs first in a worker thread (`in_sync`) inside `transaction.atomic()` that is
rolled back once its result, the rows of every table the case touches (`values_list()` in pk
order) and its signals were recorded; our side then runs either committed in autocommit (rows read
back through the sync ORM, `writable_db` re-seeds after the test) or inside an `async_atomic`
block that reads the rows through our own connection and is rolled back by raising (nothing is
committed, so a Hypothesis property can run many examples in one test). Compare the result with
its type, the rows, the error (type, message, protected / restricted objects), the signals
(origin by type, model and where clause, never identity; receivers for every sender, for some
senders only, or connected while the delete runs: `Receivers`) and, with both sides inside a
block, the statements one by one by verb and table (`statement_shape`;
`tests/support/deletion/live.py`, `tests/support/engine/live_writes.py`). A save, a create or a bulk
write is one line in the case tables of `tests/support/writes/live.py` (updates and
`*_or_create`: `updates.py` beside it), which every comparison of `tests/integration/writes` then
runs; new pks differ between the sides and are compared by rank. The collect core is
compared without a database too: Django's `Collector.collect` and ours run over the same in-memory
rows (`tests/support/deletion/store.py`, `scripted.py`; test-only models such as proxies, a
`to_field` FK or PROTECT behind a CASCADE live in `tests/support/deletion/models.py`), and the
requests (with each QuerySet's alias), the plan and the errors must match; the one divergence,
PROTECT / RESTRICT rows loaded whole, is applied to Django's trace by `expected_trace`. The delete
core is compared with Django's `Collector.delete` over the same collect
(`tests/support/deletion/delete_oracle.py`): transaction requests, statements and signals in one
event list, under several receiver scenarios.

The update core is compared the same way with Django's own `QuerySet.update`:
`tests/support/engine/update_oracle.py` runs Django's real `update` and `execute_sql` through a
recording cursor on the PostgreSQL and MySQL compile-only wrappers and compares statements and
params with the requests the core yields. An ORM shape the harness lacks (an MTI ancestor off the
pk chain) uses throwaway models in a private `Apps()` registry whose tables a fixture creates and
drops (`tests/support/engine/mti_models.py`, `mti_tables`; see the testing rule).

## Adding coverage for a new QuerySet feature
1. Extend `QuerySetSpec` + `queryset_specs()` with the new dimension (keep generation
   deterministic and bounded: small lists, fields from the catalog models only).
2. Teach `build_queryset` to apply it.
3. Add targeted example-based tests for edge cases Hypothesis is unlikely to hit.
4. Run `uv run pytest tests/integration -k differential` on every backend (Oracle in CI).

## Debugging a mismatch
- Re-run with `--hypothesis-seed=<seed>` from the failure output; the shrunk spec is printed.
- `str(build().query)` shows the SQL Django generates; compare with the captured async SQL.
- Type-only mismatch -> driver conversion issue: check `get_converters` and the driver's
  type adapters before touching query code.
