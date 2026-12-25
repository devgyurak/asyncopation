# ADR-0022: Raw queries - `aq(Model.objects).raw(sql)`

- Status: Proposed
- Date: 2026-12-25
- Deciders: maintainer (@devgyurak) - the feature was asked for on 2026-12-25; the text is written under the maintainer's
  standing instruction of 2026-12-22 and its acceptance is to be confirmed by the maintainer
- Architect review: ARCHITECT_VERDICT
- Amends: [ADR-0003](0003-driver-contract.md) (`ExecResult.columns`), [ADR-0006](0006-public-api-attachment.md) Decision 2 (`raw()` is
  implemented; a `RawQuerySet` is wrapped)

## Context
Issue #130. ADR-0006 refused `raw()`, because the `RawQuerySet` Django returns is no `QuerySet`: it would leave the wrapper and query
synchronously when it is iterated.

Facts from Django 6.1.3:

- `QuerySet.raw(sql, params, translations, using)` makes a `RawQuerySet` with a `RawQuery`. It resolves the alias at once and copies the
  `prefetch_related` lookups and the fetch mode (`db/models/query.py:1532`).
- `RawQuery` executes through `connections[using].cursor()`, adapts each parameter with `ops.adapt_unknown_value`, and reads the column names from
  `cursor.description` (`db/models/sql/query.py`).
- `RawModelIterable` matches the column names with the model's fields: a field without a column is deferred, a column without a field is set as an
  attribute, a missing primary key is `FieldDoesNotExist`. The values pass through the field converters.
- `RawQuerySet` has no asynchronous method; its `__aiter__` runs `_fetch_all` through `sync_to_async`. `RawQuerySet._clone()` drops the fetch mode.
- Our driver contract (ADR-0003) answers rows without the names of their columns.

## Options
### Option A - a wrapper of its own, `AsyncRawQuerySet`
+ It has exactly what a raw query can do: `alist()`, `async for`, `prefetch_related()`, `using()`.
- One more public class.

### Option B - `raw()` returns the list: `await aq(qs).raw(sql)`
+ No class.
- `prefetch_related()` has no place, `RawQuerySet` objects that the application makes itself have no way in, and `raw()` alone would run at once.

### Option C - `AsyncQuerySet` wraps a `RawQuerySet` too
- Most of its methods would have to be refused.

## Decision
Option A.

1. **Public API.** `aq(manager_or_queryset).raw(sql, params=(), translations=None, using=None)` and `Model.aobjects.raw(...)` return an
   `AsyncRawQuerySet`, and so does `aq(raw_queryset)`. A method of the application's own manager or QuerySet that returns a `RawQuerySet` has its
   result wrapped, as ADR-0006 Decision 4 does for a QuerySet.
   - `await alist()` and `async for` run the statement. The rows are kept, so a second `alist()` runs nothing.
   - `prefetch_related()` and `using()` are Django's, and answer a new wrapper.
   - Whatever would run the statement synchronously raises `SyncEvaluationError`: `for`, `len()`, `bool()`, indexing, `iterator()`, `columns`, pickling, copying.
   - A subclass of `RawQuerySet` is refused with `NotImplementedError`: what it overrides would be bypassed.
2. **The driver answers the column names**: `ExecResult.columns`, a tuple of names beside `rows`, `None` for a statement without a result set. A raw query is
   the one read that goes through `execute()`, not `fetch_all()`.
3. **The pipeline.** `engine.raw.evaluate_raw` follows `evaluate_list`: the same rules for a filled cache, concurrent calls and a failed prefetch. `_django/raw.py` ports the
   adaptation of the parameters and `RawModelIterable`. No compile scope is needed: nothing is compiled, and Django's `connections` are not read.
4. **The instances are those of any `aq()` query**: `FETCH_RAISE_PEERS`, peers of one another, built without `Model.__init__` for a plain model (ADR-0017). A column the
   statement left out raises on access and `afetch()` loads it.
5. **The SQL is the application's.** It is sent as it is given. `raw()` is for statements that return rows; one that returns none runs and then raises `TypeError`, as in Django.

## Consequences
- `Model.objects.raw(...)` migrates by adding `aq(...)`.
- Every `execute()` that returns rows builds a tuple of names, also an INSERT with `RETURNING`: one per statement, not per row.
- An interceptor (ADR-0005) that answers a raw query itself has to give `columns`; without them the query raises `TypeError`.
- A driver written by someone else has to fill `columns` for raw queries. The field has a default, so nothing else changes for it.

## Validation
- Differential (`tests/integration/test_raw_differential.py`, PostgreSQL, MySQL, MariaDB), rows, errors and statements: all columns, some, reordered, repeated, annotations, a join, translations,
  every kind of parameters (also dates and decimals), percent signs, every field type, a composite key, a child model, prefetches, no rows, a missing key, invalid SQL, a statement without rows. Also every
  way to a raw query, a block, `using()`, peers, deferred columns, a second and a concurrent evaluation.
- Unit (`tests/unit/query/test_raw.py`): the refusals, subclasses, wrapping twice, the given `RawQuerySet` untouched.
- Drivers: `tests/integration/drivers/test_postgresql_execute.py`, `tests/integration/mysql/test_execute.py` (`columns`).
- Drift: the ported functions have pinned ASTs (`tests/support/ported_drift.py`).
