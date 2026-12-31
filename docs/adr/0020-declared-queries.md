# ADR-0020: Declared queries, compiled once and evaluated with other values

- Status: Accepted
- Date: 2026-12-24
- Deciders: maintainer (@devgyurak) - decided on 2026-12-24 that reusable queries go into 0.1.0 (#121). Acceptance of this
  text was given by the maintainer on 2026-12-25
- Architect review: not run; reviewed with the code in the PR
- Clarifies: [ADR-0002](0002-pipeline-contracts.md) Decision 2 (the statement of a declared query is compiled once for many
  evaluations, not once for each) and Decision 5 (`declare()` is the later caching it announces, for declared queries only), and [ADR-0006](0006-public-api-attachment.md) (a third way to evaluate a QuerySet, beside
  `aq()` and `aobjects`). The marks in those ADRs were added when this one was accepted (2026-12-25).
- Amended: 2026-12-26 (#147, PR #150) - Decision 8 (a QuerySet or manager class with a `get()` or `first()` of its own is refused); decided by [ADR-0023](0023-declared-async-overrides.md) Decision 11; approved by: maintainer (@devgyurak), 2026-12-26 (approval of the texts of PR #149 and PR #150 before the merge of #150); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-26, required changes applied)
- Amended: 2026-12-27 (#157, PR #163) - Decision 4, Consequences and Validation (`""` on Oracle, where it is NULL); decided by [ADR-0024](0024-oracle-driver.md) Decision 10; approved by: maintainer (@devgyurak), 2026-12-27 (acceptance of ADR-0024), and 2026-12-27 (only plain queries follow `""` in a negated filter and for a relation that may be missing; asked for in the session that wrote PR #163); architect verdict: APPROVE (architect review 2026-12-27 of the final text, after APPROVE WITH CHANGES at 05ded762, required changes applied)
- Amended: 2026-12-27 (#157, PR #165) - Validation (an Oracle server runs the statements of Decision 4 for `""`); decided by [ADR-0024](0024-oracle-driver.md) (Validation); approved by: maintainer (@devgyurak), 2026-12-27 (confirmed in the session that wrote PR #165); architect verdict: not asked for, no decision changes

## Context
Building a QuerySet and compiling it is most of the CPU time of a small read: for `aget(pk=...)` more than the driver and the
model instance together. A view runs the same few queries for every request, and only the values differ.

The SQL cannot simply be kept. In Django the text depends on the value: `None` becomes `IS NULL`, a number outside the range of
the column empties the query, a boolean column drops the comparison. It also depends on things that are no value at all: the
server version, the active time zone, whether a transaction is open.

## Options
### Option A - nothing
+ No new API. - The cost stays, on the hottest path of every view.

### Option B - an automatic cache of compiled statements
+ No change in the project. - The key must describe the whole QuerySet, and computing it walks the same tree that compiling walks.
A key that misses one input returns wrong rows silently.

### Option C - the project declares the query and names its values
+ The structure is fixed by construction, so nothing has to be compared. The values are named, so each can be checked.
- A second way to write a query, worth it only for the ones that run often.

## Decision
Option C.

1. **API.** `declare(queryset)` takes a QuerySet, a manager or what `aq()` / `aobjects` give, with `Param("name")` in the place of
   values in `filter()` / `exclude()`. It returns a `DeclaredQuery` with `await q.alist(**values)`, `q.aget(**values)` and
   `q.afirst(**values)`, one keyword argument per `Param`. Each gives what the method of the same name gives for the
   QuerySet with those values. The `DeclaredQuery` is meant for a module or a class attribute and may be used by any number of
   tasks, threads and event loops at the same time.
2. **Django writes the SQL.** The first evaluation puts the values in the place of the `Param`s, with the lookup classes Django
   chose for the keywords of `filter()`, and compiles as every evaluation does. It notes which parameters came from which filter. Later
   evaluations run the same lookup's `process_rhs()` on the new value: Django's preparation of the value, its range check
   and its field, not a copy of them. When that gives other SQL than before, or says that the filter matches nothing or
   everything, the query is compiled as a whole for this value.
3. **Where a `Param` can be.** Compared with a column (of any joined table) by Django's `exact`, `gt`, `gte`, `lt` or `lte`. The SQL of
   these reads the value in `process_rhs()` only, except for a boolean column. Everything else raises `NotImplementedError`, when it
   is declared, or when it is first evaluated for the places that only compiling finds (`extra()`, the parameters of `RawSQL`, the
   condition of a `FilteredRelation`, a part of a composite key). Where Django itself refuses an expression, its own error comes first. Not supported are lists (`__in`),
   patterns (`__contains`), boolean columns, JSON, transforms (`__year`), expressions, aggregates, annotations, the ordering,
   subqueries, any part of a union, the QuerySet of a `Prefetch` and slices. A comparison written as an expression
   (`filter(GreaterThanOrEqual(F("pages"), Param("pages")))`) is refused too: Django sends its value as it is, where the keyword
   `pages__gte` prepares it for the column (64.5 becomes 65), and the two cannot be told apart once the value is in.
4. **Values.** `None` raises `ValueError`, also when the field's own preparation gives it: `= NULL` is never what was meant and
   `IS NULL` is another query. An expression, a QuerySet or a model instance raises `TypeError` (pass its key). A missing or an
   unknown name raises `TypeError`.
   *Amended 2026-12-27 (#157, PR #163): on Oracle an empty string is NULL, and `filter(name="")` compiles to `IS NULL`. A declared query
   does the same for `exact`. Django's `Query.build_lookup()` decides, by the features of the `default` alias, whatever alias the query
   runs on. That statement is not kept for later evaluations.*

   *`filter()` builds more than another lookup there, and the declared QuerySet has the conditions and joins of a comparison. So two
   things follow the value, on the copy that is compiled:*
   - *A negated filter. Django adds `IS NOT NULL` to a negated comparison, but not to `IS NULL`. The added condition is taken out; with
     both, the filter would match every row.*
   - *A relation that may be missing (a nullable or a reverse one), or the key of a nullable one. Django uses an outer join for `IS NULL`
     and an inner join for a comparison, which would lose the rows without the related object. Django's `Query.promote_joins()` makes the
     joins on the way outer ones. A filter on the key has no join of its own, but `select_related()` or the ordering may use the one it left.*

   *A filter that is not negated, on relations that are always there, follows `""` in every query, because nothing but the lookup changes. The two
   cases above were read and tested for plain queries only. In any other query they raise `ValueError`, which tells to use `filter()` for this value:*
   - *A negated filter: no `annotate()`, `alias()`, aggregate or `FilteredRelation`, neither in the query nor in the one the filter was written in. A filter on an alias of a
     column looks like one on the column, but Django adds nothing to it. `qs1 & qs2` keeps that filter of `qs2` without its alias, so `Param`
     notes what the query had when the filter was built.*
   - *A relation that may be missing: the same, and*
     - *no `select_for_update()`: the outer join would lock other rows;*
     - *no XOR, and only conditions that compare a column with a value. On other relations a transform or another column may be compared too;*
     - *no relation in the query but a `ForeignKey` or a `OneToOneField` of Django with a constraint in the database. This is checked after the
       compilation, which adds the joins of `select_related()` and of the ordering;*
     - *no condition on that relation, or on its key, that depends on the kind of the join. Refused are a whole number or a key compared by size
       (`__gt`, `__gte`, `__lt`, `__lte`), because Django leaves out a number that the column cannot hold, and every negated comparison with a
       column that is never NULL (a number, a date, a boolean), because Django adds `IS NOT NULL` only if the join is an outer one at that moment.
       Followed are the other comparisons, patterns, ranges and lists, also of numbers, and the negated ones of a column that may be NULL.*

   *The rows are those of `filter()`. The SQL may have another kind of join where that makes no difference to the rows, mostly an outer
   join for an inner one, which costs time, and an expression in `Meta.ordering` or `order_by()` may have an `IS NOT NULL` more. It is
   assumed that a key with a constraint has its row, and that a model with `managed = False` has the constraints its fields name.*

   *A comparison built by hand with a column of `Field.get_col()` stays `= ''` on Oracle, as with `filter()`: Django makes `IS NULL`
   only of a filter with a keyword.*

   *Rejected: naming what is refused and following everything else (a version of PR #163). The reviews found six kinds of query
   with wrong rows and no error in it. A query that is refused without need can be allowed later. Also rejected: refusing `""` in every negated
   filter and for every relation that may be missing (the first version), which broke ordinary searches with an empty input; and copying the join
   counts of Django's `JoinPromoter`.*
5. **When a statement is used again.** For the same alias, the same compile-only wrapper (one per server) and the same answer to
   "is a transaction open" (`select_for_update()` reads it). The routers run for every evaluation.
6. **What is compiled every time.** A query is evaluated correctly but gains nothing when its SQL may change without a `Param`
   changing: an expression with a time zone (the active one is in the SQL or in the parameters), an expression or a lookup that is
   not Django's, a query with an inner one (a subquery, a union, a filter on a window function), because the expressions in it
   are not seen, and a query that can run code of the project while it is compiled. Code of the project may read anything, so the
   class decides, not the methods it overrides:
   - a field class of the project as the type of an expression (`Value`, `Cast`, a function) or of a column that is compared with
     a constant, also behind a relation (from either side, at any depth) or in an array, and a JSON field with an encoder of the project;
   - a relation class of the project that is joined (`get_extra_restriction()`), in both directions;
   - a compiler or a `Query` class of the project, which packages for common table expressions use.

   Three uses of a project's field stay cheap: a column that is only selected, unless the field has a `select_format()` of its own, a
   column the rows are ordered by, and the column of a `Param`, whose code runs for every value in any case. Not looked at are
   `db_type()` and `get_internal_type()`, which decide about casts: they describe the column and must not depend on the request.
7. **No cache of results.** Only the SQL and the state that belongs to it are kept, one statement per alias and transaction state,
   without the values it was compiled with.
8. **Methods.** The QuerySets of `aget()` and `afirst()` are built at their first call: Django refuses `first()` for some that it
   evaluates (a slice without an ordering).
   *Amended 2026-12-26 (#147, PR #150): so is the refusal of a QuerySet class, or of the manager class that was given, with a `get()` / `aget()` or `first()` / `afirst()` of its own, which one compiled statement cannot run ([ADR-0023](0023-declared-async-overrides.md) Decision 11).*

## Consequences
+ In-process, on a busy machine: `aget(pk=...)` takes about 0.6 times and a filtered list of 20 rows about 0.5 times the CPU time.
- The QuerySet is frozen when it is declared. A manager whose `get_queryset()` filters by the current tenant does so once,
  at import. Such a filter must be a `Param` of its own.
- A constant in the QuerySet is frozen too: `published_at__lt=timezone.now()` is the time of the declaration. This is Python, and
  the same as for a QuerySet kept in a module, but easier to run into.
- An expression of Django's that starts to read something else at compile time would go unnoticed. The lookups, the time-zone mixin
  and the compiler methods this rests on are pinned by AST and must be read again at every upgrade.
- A project whose own field classes appear in constants or expressions gains nothing for those queries, also when the field reads
  nothing. A wrong row would be worse than a slow query.
- *Added 2026-12-27 (#157, PR #163): with Oracle as the `default` database, a negated filter, or one on a relation that may be
  missing, raises `ValueError` for `""` in a query that is not a plain one (Decision 4), while it works on the other databases. Other queries may be slower for `""` than with `filter()`, by an outer join.
  The rule rests on what `filter()` builds; the functions of Django that decide it are pinned.*
- One more public API to keep. Support for lists is the first candidate to add.

## Validation
- `tests/integration/test_declared_differential.py`, on PostgreSQL, MySQL and MariaDB: for some 40 QuerySets and every type of
  column a `Param` can be compared with, the rows, the errors, the SQL and the parameters equal those of a QuerySet with the values, and the number of evaluations
  that used an earlier statement is the expected one.
- `tests/unit/query/test_declared.py`: what is refused, what is kept for what, the active time zone in every part of a query, every way
  of Decision 6 in which code of the project reads the context, eight threads that compile the same query, what is left in memory.
- `tests/unit/django_drift`: the AST of what Decisions 2, 3, 4 and 6 rest on.
- *Added 2026-12-27 (#157, PR #163):* `tests/unit/compile/test_oracle_empty_strings.py`: `""` on Oracle against `filter()`: the SQL of each kind of filter, what is refused, and the
  rows of random queries (the statements run on SQLite, on data with NULL for `""`): plain ones, which may not be refused, and others,
  which may be, but may not find other rows.
- *Added 2026-12-27 (#157, PR #165):* `tests/integration/oracle/test_reads_live.py`: eight kinds of filter with `""` on an Oracle server, against the rows of `filter()`, and two that are refused.
- `make bench-micro`, cases `declared_aget` and `declared_list20`.
