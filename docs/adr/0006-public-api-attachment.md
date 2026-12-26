# ADR-0006: Public API attachment - `aq()` composition and the `aobjects` descriptor

- Status: Accepted
- Date: 2026-11-24
- Deciders: maintainer (@devgyurak)
- Architect review: APPROVE WITH CHANGES (2026-11-24); required changes incorporated
- Amended: 2026-11-25 (#5, PR #61) - Decision 6 (`ConcurrentQueryError` is public API); approved by: maintainer (@devgyurak), 2026-11-25 in the PR #61 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-11-25, changes applied)
- Amended: 2026-11-25 (#6, PR #65) - Decisions 1, 2, 4 and 6 (`SyncEvaluationError` is public API in `asyncopation.errors`, re-exported at the root; `aq` / `AsyncQuerySet` load lazily from the root; blocked `a*` names are the coroutine methods and async generators Django defines on `QuerySet`; a slice with a step is a sync evaluator; `raw()` raises `NotImplementedError`; the `iterator()` error points to `alist()`; `aq()` keeps a pre-filled result cache by not cloning; `FETCH_RAISE` is set in place only on a real `Manager`'s own fresh QuerySet, every other QuerySet or duck-typed `get_queryset()` result is cloned even if it already is `FETCH_RAISE`, and the clone and `all()` of a manager wrapper keep the pending sticky filter), new Validation items; approved by: maintainer (@devgyurak), 2026-11-26 in the PR #65 review; architect verdict: APPROVE (architect review 2026-11-26 of the final wording at 867ac9f; the 2026-11-25 Decision 6 note on an already-FETCH_RAISE QuerySet is superseded by the 2026-11-26 amendment on the next line)
- Amended: 2026-11-26 (#6, PR #65) - Decisions 2, 4 and 6 (the sync-evaluator list is the full `_SYNC_EVALUATORS` table and `__reduce__` raises `SyncEvaluationError`; wrapper arguments are unwrapped before Django sees them, nested ones are not; a result of a proxied method or operator that is an operand is cloned, and so is every result of a user-defined method, unless its result cache is filled; operators, `all()` and slicing skip the clone only when the method is Django's own; a result whose cache is filled is shared whatever its fetch mode (an unfilled operand or user-method result is still cloned, `FETCH_RAISE` or not), as Django returns it, whether or not it is an operand, and the wrapper it gets is ordinary, so its own `all()` re-queries; `all()` shares only a cache that was filled when the manager was wrapped; copies keep the sticky filter but not the cache; reflected operators: `QuerySet | aq(...)` returns a plain QuerySet, keep the wrapper on the left; `aq()` wraps as it is only a QuerySet whose result cache is filled, which corrects the 2026-11-25 Decision 6 note that an already-`FETCH_RAISE` QuerySet is wrapped uncloned; slicing a filled-cache QuerySet returns a plain list that the wrapper passes through, and a slice with a step is refused unconditionally, a deliberate divergence), new Validation items; approved by: maintainer (@devgyurak), 2026-11-26 in the PR #65 review; architect verdict: APPROVE (architect review 2026-11-26 of the final wording at 867ac9f)
- Amended: 2026-11-26 (#6, PR #67; covers the 2026-11-25 and 2026-11-26 marks in the body) - Decisions 2, 3 and 4 (`aget` / `afirst` / `acount` / `aexists` / `async for` semantics; `AsyncObjects` exported lazily from the root; `AsyncObjects` does not refuse a swapped-out model, unlike Django's manager descriptor, because guard A102 reserves the `swapped` name for `compile/scope.py`; deviation: for a `select_for_update()` QuerySet `aget` asks the database router once where Django's `get()` asks it twice, described under Decision 2; second deviation: Django's `get()` clones with `filter()` and the clone inherits the receiver's fetch mode, whereas the engine-built clones (`aget`, a querying `afirst`) are `FETCH_RAISE` even when the wrapper shares a filled cache (intentional: no sync lazy load); instances read from the cache keep their mode), new Validation items; approved by: maintainer (@devgyurak), 2026-11-26 in the PR #67 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-11-26, changes applied at 4870c5d)
- Partially superseded: 2026-11-26 (#69, PR #73) - Decision 3 (the `aobjects` shape), the Consequences bullet on manager-only methods (its first half) and the last Validation item (the `AsyncQuerySet` return type pinned by `test_aobjects_of_a_swapped_out_model_still_returns_an_async_queryset`) are superseded by [ADR-0009](0009-async-manager-level-aobjects.md); Decisions 1, 2, 4, 5 and 6 and every other Validation item stay Accepted (Decision 4 carries a clarifying mark)
- Partially superseded: 2026-11-30 (#14, PR #77) - Decision 4 and the PR #67 mark of Decision 2 in so far as they name the mode object `FETCH_RAISE` that `aq()`, `aobjects` and the engine-built clones apply (it becomes `FETCH_RAISE_PEERS`, a `FetchRaise` subclass that tracks peers; the raising behaviour stays, and the Decision 4 rule that a shared QuerySet a Manager returns is cloned now covers both raising modes), and the Validation items "copies keep `FETCH_RAISE`" (2026-11-25), "a plain QuerySet that is not in `FETCH_RAISE`" (2026-11-26, PR #65), the `get_clone` / `first_queryset` clones being `FETCH_RAISE` and `test_an_instance_an_engine_built_clone_loads_is_fetch_raise` (2026-11-26, PR #67) are superseded by [ADR-0010](0010-async-fetch-modes-afetch.md); Decisions 1, 3 (as ADR-0009 leaves it), 5 and 6, the rest of Decisions 2 and 4 and every other Validation item stay Accepted
- Amended: 2026-11-30 (#81, PR #87) - Decision 2 (a deprecation warning that Django attributes to the first frame outside Django points at an Asyncopation frame instead of the caller when a proxied Django method builds the QuerySet or the engine compiles or materializes it; the location is accepted, and patching Django's location helpers is deferred to #84) and Decision 4 (the instances of a `from_db()` override that does not accept `fetch_mode` get the QuerySet's fetch mode, which Django's sync ORM leaves at `FETCH_ONE`), a new Consequences bullet and new Validation items; approved by: maintainer (@devgyurak), 2026-11-30 in the PR #87 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-11-30, changes applied)
- Amended: 2026-11-30 (#15, PR #85) - Decision 4 (under `FETCH_RAISE_PEERS`, the mode #15 applies, a None that a `from_db()` override returns is passed through without becoming a peer, at the root and at a `select_related()` level, where Django's `FETCH_PEERS` raises `TypeError`; the populators of a model that overrides `from_db()` get a ported `populate`) and the PR #87 Validation item on `from_db()` overrides without `fetch_mode` (the `FETCH_RAISE_PEERS` cases it announces are added, `afetch()` over legacy peers moves to the PR that adds `afetch()`; the None case is pinned in `FETCH_RAISE` and `FETCH_RAISE_PEERS`; an override that accepts `fetch_mode` and the AST pin of the ported `populate` are added); approved by: maintainer (@devgyurak), 2026-11-30 in the PR #85 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-11-30, changes applied)
- Amended: 2026-11-30 (#7, PR #70) - Validation (the two #81 integration items run on MySQL and MariaDB now that the asyncmy driver exists); approved by: maintainer (@devgyurak), 2026-11-30 in the PR #70 review; architect verdict: APPROVE (architect review 2026-11-30, round 13 of PR #70)
- Amended: 2026-12-01 (#15, PR #91) - Validation (the `afetch()` part of the `from_db()` item, which the PR #85 amendment moved to the PR that adds `afetch()`, is done); approved by: maintainer (@devgyurak), 2026-12-01 in the PR #91 review; architect verdict: APPROVE WITH CHANGES (architect review 2026-12-01, 2 required changes applied); L418 rewrite re-confirmed by maintainer (@devgyurak), 2026-12-01 in the PR #91 review
- Amended: 2026-12-22 (#17, PR #102) - Decision 1 (a filled result cache whose `prefetch_related` lookups have not run gets them run) and Decision 2 (a wrapper given as the queryset of a `Prefetch` or in the list of a `GenericPrefetch` is unwrapped); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE (architect review 2026-12-22)
- Amended: 2026-12-22 (#15, PR #103) - Decision 2 (`aiterator`, `alast`, `aearliest`, `alatest`, `acontains`, `aaggregate`, `ain_bulk` and `aexplain` are implemented, `ain_bulk()` with two named differences; the `iterator()` error names `aiterator()`) and Validation (the item "`aq(qs).aiterator()` raises `NotImplementedError` without a thread hop" is lifted: Decision 2 refuses only names not implemented yet, but the item had no declared end, so the approval must name it); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0; the lifted refusal was named and approved on the same day); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-22, changes applied)
- Amended: 2026-12-22 (#20, PR #106) - Decision 1 (the wrapper keeps the manager it was given, for `acreate()` and `abulk_create()`), Decision 2 (both are implemented; an override of them in the wrapped manager or QuerySet class is refused) and Validation (the `acreate` item); decided by [ADR-0014](0014-async-writes.md) Decisions 2 and 3; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0014, 2026-12-22, required changes applied)
- Amended: 2026-12-22 (#21, PR #107) - Decision 2 (`aupdate`, `abulk_update`, `aget_or_create` and `aupdate_or_create` are implemented, so no coroutine of Django 6.1's QuerySet is refused; one that a later Django adds still is) and Validation (the `acreate` item); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-22, 6 required changes applied)
- Amended: 2026-12-25 (#129, PR #134) - Decision 1 (the wrapper of a related manager takes a new QuerySet after a write) and Decision 2 (`aadd`, `aremove`, `aclear` and `aset` on it); decided by [ADR-0021](0021-related-manager-writes.md), whose architect review covers it; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0021, 2026-12-25, required changes applied)
- Amended: 2026-12-25 (#130, PR #136) - Decisions 1, 2 and 4 and Validation (`raw()` is implemented; a `RawQuerySet` is wrapped, given to `aq()` or returned by a proxied method); decided by [ADR-0022](0022-raw-queries.md); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0022, 2026-12-25, required changes applied)
- Amended: 2026-12-25 (#132, PR #137) - Decisions 1 and 2 (`aq_base(obj)`, an `aq()` whose writes run the base implementation; the write methods call declared versions); decided by [ADR-0023](0023-declared-async-overrides.md); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0023, 2026-12-25, required changes applied)
- Amended: 2026-12-26 (#147, PR #150) - Decisions 1 and 2 (the read methods call declared versions too, and refuse an override without one); decided by [ADR-0023](0023-declared-async-overrides.md) Decision 11; approved by: maintainer (@devgyurak), 2026-12-26 (approval of the texts of PR #149 and PR #150 before the merge of #150); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-26, required changes applied)

## Context
Plan §3 adds `aobjects` next to `objects` and §4.6 introduces `aq(qs)` for related managers. It
does not decide how they attach to user models. Real projects use custom managers and QuerySet
subclasses (`QuerySet.as_manager()`, `Manager.from_queryset()`), whose chaining methods must keep
working before async evaluation.

Django facts (6.1): `ModelBase` registers anything with `contribute_to_class` - a `Manager`
subclass would land in `_meta.managers`, could become `_default_manager` and suppress the implicit
`objects`. Plain descriptors go through `type.__new__` and get `__set_name__`. `QuerySet` already
has `aget`, `acount`, `aiterator`, `__aiter__`, ... built on `sync_to_async`, and `__repr__`
evaluates `self[:21]`. `FETCH_RAISE` (`django/db/models/fetch_modes.py`) raises
`FieldFetchBlocked` for forward FK/O2O, reverse O2O, GenericForeignKey and deferred fields, but
not for reverse FK / M2M managers (those return lazy QuerySets).

Prior art: django-async-backend monkeypatches every `Model` with a fixed manager (custom QuerySet
methods lost, related managers unsupported); django-turbo-orm has a separate `AsyncQuerySet`
(same loss); Ecto `NotLoaded`, Tortoise `NoValuesFetched` and Hibernate Reactive's explicit,
non-recursive `fetch()` (its silent null for unloaded associations is a counter-example).

## Options
### A - Subclass: generate an async subclass of each user QuerySet class at runtime
+ `isinstance` works. - MRO/metaclass surprises, pickling, one generated class per user class.

### B - Fixed async manager / QuerySet (DAB, turbo)
+ simple. - custom QuerySet methods unavailable.

### C - Composition: `aq()` wraps any QuerySet; chaining is proxied and re-wrapped
+ works with any user QuerySet and related manager; no monkeypatching. - careful proxying;
`isinstance(x, QuerySet)` is false for the wrapper.

## Decision
**C.**

1. **`aq(obj)`** accepts a QuerySet or a Manager (including related managers, via
   `get_queryset()`) and returns an `AsyncQuerySet` wrapper. A pre-filled `_result_cache` (e.g. a
   related manager after prefetch) is honoured: evaluation returns it with no I/O. *Amended
   2026-11-25 (#6, PR #65): such a QuerySet is wrapped as it is, not cloned, because cloning drops
   the cache; a result list is always a copy, so changing it never changes the cache.*
   *Amended 2026-12-22 (#17, PR #102): except a filled cache whose `prefetch_related` lookups have
   not run (`_prefetch_done` false, as after a prefetch that failed in Django): they run first, as in
   `_fetch_all`.*
   *Amended 2026-12-22 (#20, PR #106): the wrapper also keeps the Manager itself, because the `create()` of a related manager
   adds the relation; a chained wrapper has none ([ADR-0014](0014-async-writes.md) Decision 3).*
   *Amended 2026-12-25 (#129, PR #134): after a write through a related manager the wrapper takes a new QuerySet from it ([ADR-0021](0021-related-manager-writes.md) Decision 7).*
   *Amended 2026-12-25 (#132, PR #137): `aq_base(obj)` is the same wrapper, whose write methods do not call the version the class declares ([ADR-0023](0023-declared-async-overrides.md) Decision 3).* *Amended 2026-12-26 (#147, PR #150): the same holds for its read methods (Decision 11 there).*
   *Clarified 2026-12-01 by ADR-0013 (#22, PR #90; approved by: maintainer (@devgyurak), 2026-12-01 in the PR #90 review): the wrapper of a Manager itself has no
   `adelete()`: calling it raises `AttributeError`, as Django's managers have no `delete()`
   (`.all()` or a filter first); its `delete` still raises `SyncEvaluationError` (Decision 2).*
   *Clarified 2026-12-25 by [ADR-0020](0020-declared-queries.md) (#121, PR #126): `declare(queryset)` is a third way to evaluate a
   QuerySet, beside `aq()` and `aobjects`.*
2. **Proxying.** Attribute access is proxied and any call returning a `QuerySet` is re-wrapped, so
   user-defined chaining methods work. Evaluation methods are Asyncopation's own; any `a*` name not
   yet implemented raises `NotImplementedError` and **never** falls through to Django's
   `sync_to_async` methods. Sync evaluators (`__iter__`, `__len__`, `__bool__`, integer
   `__getitem__`, `get`, `first`, `count`, `exists`, `iterator`, `aggregate`, `update`, `delete`,
   `create`, `get_or_create`, `in_bulk`) raise `asyncopation.SyncEvaluationError`. `__repr__` never
   evaluates. *Amended 2026-11-25 (#6, PR #65): "any `a*` name" is every coroutine method **and
   async generator** (`aiterator`) Django defines on `QuerySet`, found by scanning the class, minus
   those implemented; a slice with a step (`qs[::2]`, which Django evaluates) is a sync evaluator
   too; `raw()` raises `NotImplementedError` (it returns an unwrapped `RawQuerySet`); the
   `iterator()` error says `aiterator()` is not implemented yet and points to `alist()`.* *Amended 2026-12-25 (#130, PR #136): `raw()` returns an
   `AsyncRawQuerySet`, and `aq()` takes a `RawQuerySet` ([ADR-0022](0022-raw-queries.md)).* *Amended 2026-12-22 (#15, PR #103): `aiterator`,
   `alast`, `aearliest`, `alatest`, `acontains`, `aaggregate`, `ain_bulk` and `aexplain` are
   implemented and follow Django 6.1's methods, except `ain_bulk(field_name=...)`: a field the
   QuerySet defers is selected with the rows (Django loads it with one query per object), and a
   relation as the key raises `FieldFetchBlocked` after the SELECT unless `select_related()` loads
   it (Django loads each lazily); the `iterator()` error names `aiterator()`; the
   unimplemented names are the write methods of #20 and #21.* *Amended 2026-12-22 (#20, PR #106): `acreate` and
   `abulk_create` are implemented. They raise `NotImplementedError` when the wrapped manager or QuerySet
   class overrides what they port ([ADR-0014](0014-async-writes.md) Decision 2).* *Amended 2026-12-22 (#21,
   PR #107): so are `aupdate`, `abulk_update`, `aget_or_create` and `aupdate_or_create`; only a coroutine that
   a later Django adds is refused.* *Amended 2026-12-25 (#129, PR #134): the wrapper of a related manager also has `aadd`, `aremove`,
   `aclear` and `aset` ([ADR-0021](0021-related-manager-writes.md)); another wrapper raises `AttributeError` for them, unless its QuerySet class has
   such a method, or `NotImplementedError` when its manager is a class of another package that has.* *Amended 2026-12-25 (#132, PR #137): the write methods call the
   async versions that a QuerySet or manager class declares, and refuse only an override without one ([ADR-0023](0023-declared-async-overrides.md) Decisions 1 to 4).* *Amended 2026-12-26 (#147, PR #150): so do the read methods (Decision 11 there).* *Amended
   2026-11-26 (#6, PR #65): the sync evaluators are every name of the `_SYNC_EVALUATORS` table:
   the list above plus `last`, `earliest`, `latest`, `contains`, `update_or_create`,
   `bulk_create`, `bulk_update` and `explain`; `pickle` (`__reduce__`) raises
   `SyncEvaluationError` too, because `QuerySet.__getstate__` evaluates. Arguments are unwrapped
   before Django sees them (a wrapper passed to `union()`, `intersection()`, `difference()` or
   any user method reaches Django as its QuerySet), because Django may return an argument itself
   (`none().union(aq_qs)`) and would hand the wrapper back as if it were a QuerySet. Only direct
   arguments are unwrapped: a wrapper nested inside another argument (`Prefetch(queryset=aq(...))`,
   a list, a `Q`) is not, its behaviour is undefined (no error is defined for it), and it is
   unsupported; pass the QuerySet (`.queryset`) there. Slicing a QuerySet with a filled cache
   returns a plain list, not a QuerySet, and the wrapper returns it as it is.*
   *Amended 2026-12-22 (#17, PR #102): a wrapper given as the queryset of a `Prefetch`, or in the list of a
   `GenericPrefetch`, is supported: the prefetch unwraps it. Every other nested wrapper stays
   unsupported.*
   *Amended 2026-11-25 (#6, PR #67): `aget`, `afirst`, `acount` and `aexists` are implemented and
   follow Django 6.1's `get`, `first`, `count` and `exists` (the `MAX_GET_RESULTS` bound, the
   `select_for_update` limit decision read from the compile-only wrapper's `features`, Django's
   error messages, and the result-cache shortcut of `count` / `exists` / `first`). `async for`
   evaluates like `alist()`: it fills the wrapped QuerySet's result cache and then yields from it,
   as Django's `__aiter__` does; chunked iteration is `aiterator()`, still `NotImplementedError`. *Amended 2026-12-22 (#15, PR #103): implemented.*
   For a `select_for_update()` QuerySet `aget` asks the database router once (the alias is
   resolved once and reused by the evaluation), where Django's `get()` asks it for `features` and
   again when it evaluates; the router answers the same alias both times, so this is an
   intentional difference (a router that answered differently on the two calls would make Django's
   `get()` use two aliases, which `aget` cannot: one routing decision serves the whole call).*
   *Amended 2026-11-26 (#6, PR #67): the clone `aget` builds and the `order_by("pk")` clone a
   querying `afirst` builds are `FETCH_RAISE` even when the wrapper shares a QuerySet whose result
   cache is filled in a user fetch mode (a prefetched manager, a synchronously evaluated
   QuerySet), whose own clones would inherit that mode; the instances read from that cache
   (`alist()`, `async for`, an ordered `afirst`) keep the mode they were loaded in, as in Django.
   An ordered `afirst` that queries is `FETCH_RAISE` only through the Decision 4 invariant (an
   unfilled wrapper QuerySet is always `FETCH_RAISE`), not through a clone of its own. Django's
   `get()` clones with `filter()` and the clone keeps the receiver's fetch mode; `aget`
   deliberately returns `FETCH_RAISE` instances (see Decision 4).*
   *Superseded in part 2026-11-30 by [ADR-0010](0010-async-fetch-modes-afetch.md) (#14, PR #77): these clones, and so the instances `aget` and a
   querying `afirst` return, are `FETCH_RAISE_PEERS`; the rest of this mark stands.*
   *Amended 2026-11-30 (#81, PR #87): a deprecation warning that Django attributes to the first
   frame outside Django (`warn_about_external_use(..., skip_name_prefixes=...)` or
   `warnings.warn(..., skip_file_prefixes=django_file_prefixes())`) points at an Asyncopation frame,
   not at the caller, when that frame is the one calling Django: the proxy's `_call`
   (`query/queryset.py`) for a warning raised while a proxied Django method builds the QuerySet
   (`select_related()` without arguments, a `%` in a column alias); `compile_statement`
   (`engine/compiled.py`) for one raised while the SQL is compiled (JSONField `exact=None`), for
   every evaluator; and `from_db_callable` or `related_populators` (`_django/query.py`) for one
   raised when the materializer binds a `from_db()` override without `fetch_mode`, of the queried
   model or of a `select_related()` one. For the two warnings raised while the QuerySet is built, a
   user-defined QuerySet or manager method that makes the deprecated call itself is the first frame
   outside Django on both paths, so the warning points at it, as in Django. The warning's message
   and category match the sync ORM; only its location differs. These warnings are
   `PendingDeprecationWarning`s, which Python's default filters ignore; when they are shown (`-W
   default`, `python -X dev`), every call site shares one location, so the `default` action reports
   the warning once per process (once per model for the `from_db()` one, whose message names the
   model) instead of once per call site, and a `filterwarnings` rule scoped to the caller's module
   does not match. A warning Django raises with the default `stacklevel` (`values_list(flat=True)`
   without a field) points into Django on both paths. This location is accepted. Re-raising per call
   (`warnings.catch_warnings` around the proxied call) changes the process-wide filters on every
   chained call: it breaks the once-per-location deduplication, repeats unrelated warnings, and with
   interleaved threads leaves the filters unrestored. Disguising our frames does not work either: a
   module named under `django.` that the skip prefix does not cover makes `warn_about_external_use`
   drop the warning as internal, and the `skip_file_prefixes` sites would need our files to live in
   Django's directory. Patching Django's location helpers once at startup works, but it would be the
   first permanent change of Django module state, which Option C's "no monkeypatching" rules out
   without a new ADR; it is deferred to #84.*
3. *Superseded 2026-11-26 by [ADR-0009](0009-async-manager-level-aobjects.md) (#69, PR #73):
   `Model.aobjects` is a bound instance of the declared `AsyncObjects` (sub)class, a manager-level object over the
   default manager, not an `AsyncQuerySet`; the text below records the original decision.*
   **`aobjects`** is a plain descriptor, `asyncopation.AsyncObjects`, that is **not** a Django
   `Manager` and defines no `contribute_to_class`. `Model.aobjects` returns
   `aq(owner._default_manager.get_queryset())` using the accessed `owner` (abstract and
   multi-table inheritance); instance access raises like `Manager`. Models opt in by declaring
   `aobjects = AsyncObjects()`; third-party/swappable models (`auth.User`, `ContentType`) use
   `aq(Model.objects)` or `AsyncObjects.attach(Model)`. `Model` is never monkeypatched. *Amended
   2026-11-25 (#6, PR #67): `AsyncObjects` is exported from the package root lazily, like `aq`.*
   *Amended 2026-11-26 (#6, PR #67): `AsyncObjects` does not refuse a swapped-out model
   (`AUTH_USER_MODEL` replacing `auth.User`), unlike Django's manager descriptor, because guard
   A102 reserves the `swapped` name for `compile/scope.py`; attach it to the model that is in
   use.*
4. **Fetch mode.** Both `aobjects` and `aq()` apply `FETCH_RAISE` (any other sync fetch mode would
   do sync I/O on attribute access).
   *Superseded in part 2026-11-30 by [ADR-0010](0010-async-fetch-modes-afetch.md) (#14, PR #77): the mode that `aq()`, every QuerySet `aobjects`
   returns, the wrapper's re-wrapping and copies apply - every `FETCH_RAISE` of this Decision and its
   marks below that names that applied mode - is `FETCH_RAISE_PEERS`
   (`asyncopation._django.fetch_modes`), a `FetchRaise` subclass with `track_peers = True`, so
   instances share a peers list that `afetch()` batches over; access raises the same
   `FieldFetchBlocked`. Where this Decision speaks of a QuerySet the caller or a manager holds that
   is "already `FETCH_RAISE`" (shared, so cloned), the test becomes `isinstance(mode, FetchRaise)`:
   a Manager's QuerySet in Django's `FETCH_RAISE` or in `FETCH_RAISE_PEERS` is cloned, never switched
   in place. A re-wrapped result in Django's `FETCH_RAISE` is cloned like any other mode. Implemented
   in #15.*
   *Clarified 2026-11-26 by [ADR-0009](0009-async-manager-level-aobjects.md) (#69, PR #73): for
   `aobjects` this means every QuerySet it returns; the manager-level object itself has no fetch
   mode, and its default-manager path follows `aq(manager)` (in-place switch of the manager's fresh
   `get_queryset()` result).*
   *Amended 2026-11-25 (#6, PR #65): `aq()` sets it in place on
   the fresh `get_queryset()` result of a Manager (a clone would consume the pending sticky filter
   of a many-to-many related manager, so `aq(tag.books).filter(tags__name=x)` would differ from
   Django's), and only for a real `Manager` instance: what a duck-typed `get_queryset()` returns
   may be shared. A QuerySet with a filled result cache is wrapped as it is (`alist()` only reads
   it); every other QuerySet, `FETCH_RAISE` ones included, is cloned with
   `fetch_mode(FETCH_RAISE)`, so the caller's is never touched and `alist()` never fills its
   cache (a class-attribute QuerySet would otherwise return stale rows to later requests). Only
   the QuerySets Django creates while the wrapper re-wraps its own chaining (`filter()`, `all()`,
   a slice, copies) skip the clone. The clone is a chain, which consumes the pending sticky
   filter (`Query.filter_is_sticky`) of a related-manager QuerySet, so it is copied onto the
   clone: `aq(tag.books.all()).filter(tags__name=x)` does not depend on how `tag` was loaded.
   `all()` of a wrapper that came straight from a manager keeps that state, as `Manager.all()`
   (which returns `get_queryset()` unchained) does: its sticky filter, and a prefetched result
   cache, which it returns as it is (`aq(t.books).all().alist()` makes no statement); copies keep
   the sticky filter and that behaviour. The in-place switch assumes `Manager.get_queryset()`
   returns a fresh QuerySet, as Django's and related managers do; a custom manager returning a
   shared one that is already `FETCH_RAISE` gets a clone.*

   *Amended 2026-11-26 (#6, PR #65): a shared QuerySet whose cache is filled is not cloned, and
   which methods skip the clone is narrowed by the amendment below. Copies are clones that keep
   `FETCH_RAISE`. `all()` shares only the cache that was already filled when the manager was
   wrapped, never one that `alist()` filled later. Copies (`copy.copy`) keep the sticky filter but
   not that cache: they are an unevaluated clone, so a copy of a prefetched wrapper queries where
   its `all()` does not.*

   *Amended 2026-11-26 (#6, PR #65): a result of a proxied call that IS the receiver or one of the
   arguments is cloned too (Django returns an operand itself when one side is empty: `none() | qs`,
   `qs ^ none()`, `none().union(qs)`, `qs.intersection(none())`, so `aq(none) | user_qs` would
   otherwise wrap the caller's QuerySet and `alist()` would fill its cache), and so is the result of
   any user-defined chaining method, a stored `FETCH_RAISE` QuerySet included: only Django's own
   methods are known to return a fresh clone (an operand is cloned even when it is `FETCH_RAISE`),
   and a user-defined method (an override of a Django one too) may return a QuerySet it stores. That
   holds for the operators (`|`, `&`, `^`), `all()` and slicing as well as for the proxied methods:
   each skips the clone only when the method the QuerySet's class resolves is Django's own function,
   so a subclass that overrides one and returns a stored QuerySet gets a clone. User-defined
   chaining methods must return a new QuerySet. The one exception: a result whose cache is filled is
   shared, whether or not it is an operand (a prefetched related manager, a wrapper that `alist()`
   filled, a stored QuerySet that a user-defined method returns). Django returns that same QuerySet
   (`cached | none() is cached`) and evaluating it makes no statement, so `aq(t.books) | aq(none)`
   and `aq(none) ^ w` after `w.alist()` share it and `alist()` only reads the cache; the instances
   in a shared cache keep the fetch mode they were loaded with, as in Django. The result is an
   ordinary wrapper, not a prefetched one: its own `all()` is a new unevaluated QuerySet, as
   Django's `cached.all()` is, and `aq(t.books).all().all()` queries like `t.books.all().all()`. A
   stored QuerySet with an unfilled cache that a user-defined method returns is cloned. `deepcopy`
   of a wrapper drops the cache, like `copy.copy`. Reflected operators: `QuerySet | aq(...)` runs
   Django's operator, which never defers to `__ror__`, so a non-empty left side returns a plain
   QuerySet that does not get `FETCH_RAISE` from `aq()` (the left side keeps its own fetch mode);
   with an empty left side `&` returns that plain empty QuerySet (`self`), while `|` and `^` return
   the other operand, the wrapper itself. Keep the wrapper on the left of `|`, `&` and `^`. A slice
   with a step is refused whatever the QuerySet holds, although Django evaluates only when it must:
   the code is conservative and the divergence is deliberate. Slicing a QuerySet whose cache is
   filled returns a plain list (Django's behaviour), which `_wrap` passes through unwrapped.*
   Unloaded forward/one-to-one relations and deferred fields raise `FieldFetchBlocked`; reverse FK
   / M2M managers are evaluated through `aq()`. `afetch()` is explicit and non-recursive; batched
   peer loading returns results aligned with the parents.
   *Clarified 2026-11-30 by [ADR-0010](0010-async-fetch-modes-afetch.md) (#14, PR #77): `afetch()`
   is `afetch(instance, name, /, *, mode=AFETCH_PEERS)` (also bound as `instance.afetch(...)` through an
   `AsyncFetch` descriptor); it loads one name, one level, returns what the attribute access returns
   under the matching Django mode, and the peers path assigns each parent its own related object.*

   *Amended 2026-11-26 (#6, PR #67): the clones `aget` and a querying `afirst` build are
   `FETCH_RAISE` too, even when the wrapper shares a filled cache (see Decision 2).*

   *Amended 2026-11-30 (#81, PR #87): the instances of a model whose `from_db()` override does not
   accept `fetch_mode` (deprecated in Django 6.1) get the QuerySet's fetch mode too, at the root and
   at every `select_related()` level. Django binds such an override without the mode
   (`_get_from_db`), so the sync ORM leaves those instances in `ModelState`'s default `FETCH_ONE`;
   under `aq()` / `aobjects` a lazy access would then raise `SynchronousOnlyOperation` instead of
   `FieldFetchBlocked`. The engine sets the mode on each such instance after `from_db()` returns
   (`_django/query.py`), replacing a mode the override set itself, a deliberate divergence from the
   sync ORM in the fetch mode only (the rows match; an instance-less return such as `None` is passed
   through as Django does). The engine tells the deprecated binding apart by its shape: Django
   returns a `partial` carrying the mode for every other `from_db()` (a drift test pins both
   shapes), so models without such an override take the unchanged path. What changes is an
   attribute of the `RelatedPopulator` objects built for one evaluation and owned by it, not Django
   module or class state, so Option C's "no monkeypatching" holds. Not covered: an override that
   accepts `fetch_mode` (or `**kwargs`) but does not pass it on gets a `partial` and keeps
   `FETCH_ONE`, as in Django; such an override must apply the mode itself. Setting the mode after
   every `from_db()` was rejected: it adds a call per row for every model and would override a
   current override's own choice. Every materializer path binds `from_db` through
   `_django.query.from_db_callable` / `related_populators` (a future raw-query path must too). The
   mechanism is removed with `RemovedInDjango2028Warning`, when `_get_from_db` goes away.*

   *Amended 2026-11-30 (#15, PR #85): with `FETCH_RAISE_PEERS`, the mode `aq()` / `aobjects`
   apply since #15 (ADR-0010 Decision 1), "an instance-less return such as `None` is passed
   through as Django does" no longer matches Django's behaviour in that mode: Django's iterable and
   `RelatedPopulator` add every `from_db()` result to the peers list, and `weak_ref(None)` raises
   `TypeError` (as Django's own `FETCH_PEERS` does). The engine passes the None through without
   adding it to the peers list, as under a mode that does not track peers: at the root the ported
   iterable skips it (`engine/materialize.py`), for every `from_db()`; at a `select_related()`
   level the populators of a model that overrides `from_db()` (deprecated or not; only an override
   can return None) get a ported `RelatedPopulator.populate` (`_django.query._populate`, pinned
   against Django's by its AST) with the same guard, which caches the None on the parent as Django
   does in a mode without peers. So the divergence from the sync ORM is no longer "in the fetch
   mode only": a None is also kept out of the peers list, a deliberate divergence from Django's
   `FETCH_PEERS`. `populate` is set on each populator object, shadowing the class method;
   `RelatedPopulator` itself is not changed, so Option C's "no monkeypatching" still holds. For
   these populators the peers lists of ADR-0010 Option C are built by the port rather than by
   Django's own `RelatedPopulator`, in the same way. A future raw-query path must apply the same
   guard: Django's `RawModelIterable` adds every instance to the peers list too.*

5. Public names stay aligned with Django core's async work: `async_atomic(using, savepoint,
   durable)`, `on_commit` accepting async callables.
6. `asyncopation.ConcurrentQueryError(RuntimeError)` is public API (ADR-0001 Decision 3); it lives
   in the import-free `asyncopation.errors` and is re-exported at the package root (*added
   2026-11-25 (#5, PR #61)*). *Amended 2026-11-25 (#6, PR #65):* `asyncopation.SyncEvaluationError`
   is public API on the same terms, `aq` and `AsyncQuerySet` are exported lazily (see the note
   below).

*Amended 2026-11-25 (#6, PR #65), Decision 6: `asyncopation.SyncEvaluationError(RuntimeError)` is
public API; like `ConcurrentQueryError` it lives in the import-free `asyncopation.errors` and is
re-exported at the root, while `aq` and `AsyncQuerySet` are exported lazily (PEP 562) so
`import asyncopation` loads neither Django nor a driver. The names that raise `NotImplementedError`
are the coroutine methods and async generators Django defines on `QuerySet` (found by scanning the
class, so a Django upgrade that adds one is blocked too) minus those implemented. `aq()` wraps a
QuerySet that already has a result cache, or is already `FETCH_RAISE`, without cloning it;
evaluation methods fill the wrapped QuerySet's result cache as Django's `alist` does, and a chain
re-wraps through `aq()`.*

*Amended 2026-11-26 (#6, PR #65), Decision 6: `aq()` does not wrap a QuerySet that is already
`FETCH_RAISE` without cloning it (the 11-25 note above said so): only a QuerySet whose result cache
is filled is wrapped as it is, every other one is cloned (see Decision 4). The cache exception holds
whatever the fetch mode of the QuerySet that holds it, and a user-defined method's result, an
override of an operator, `all()` or slicing included, is cloned like any other QuerySet unless its
cache is filled.*

## Consequences
+ Custom QuerySets, related managers and third-party QuerySet methods work.
- The wrapper is not a `QuerySet`; code that type-checks for `QuerySet` must unwrap (`.queryset`).
- Manager-only methods (e.g. `UserManager.create_user`) are not on `aobjects`, and user QuerySet
methods that evaluate internally raise `SynchronousOnlyOperation`.
  *Superseded in part 2026-11-26 by [ADR-0009](0009-async-manager-level-aobjects.md) (#69, PR #73):
  manager-only methods are reachable through `aobjects` and async ones are written on an
  `AsyncObjects` subclass; user QuerySet methods that evaluate internally still raise.*
- Changing this shape later is a breaking public API change.
- *Amended 2026-11-30 (#81, PR #87):* a Django deprecation warning raised through the wrapper
  can point at an Asyncopation frame instead of the caller (Decision 2); the fix is #84.

## Validation
- differential: a custom QuerySet method chained through `aobjects` and through
  `aq(author.book_set)` returns the same rows as the sync ORM.
- integration: `aq(author.book_set)` after `prefetch_related` issues zero queries.
- unit: `repr(aq(qs))` issues zero queries; `aq(qs).acreate` raises `NotImplementedError` without a
  thread hop; *(amended 2026-12-22 (#20, PR #106): `acreate` is implemented; the check stays for the
  methods of #21)* *(amended 2026-12-22 (#21, PR #107): it stays for a coroutine added to Django's QuerySet
  that the wrapper does not define)* `list(aq(qs))` raises `SyncEvaluationError`.
- unit: a model declaring only `aobjects` still has `objects` as its default manager; `aobjects` on
  a model with a custom default manager exposes its QuerySet methods.
- *Amended 2026-11-25 (#6, PR #65):* differential:
  `aq(tag.books).filter(tags__name=x)` (many-to-many related manager, pending sticky filter) and
  chains on a reverse foreign-key manager return the
  same rows as the sync ORM; so do `aq(tag.books).all().filter(...)` and
  `aq(tag.books.all()).filter(...)`, whether `tag` was loaded by the sync ORM or by `aq()`;
  `aq(author.books).all().alist()` after `prefetch_related` issues no statement and returns the
  prefetched instances.
- *Amended 2026-11-25 (#6, PR #65):* unit and integration: `aq()` of a `FETCH_RAISE` QuerySet or of
  a duck-typed source's shared QuerySet clones it, and `alist()` leaves the caller's cache and
  fetch mode alone; only a real `Manager`'s QuerySet is switched in place.
- *Amended 2026-11-25 (#6, PR #65):* unit: `aq(qs).aiterator()` raises `NotImplementedError` without
  a thread hop (it is an async generator, so a coroutine-only scan would miss it); `aq(qs)[::2]`
  raises `SyncEvaluationError`; `aq(qs).raw(...)` raises `NotImplementedError` (until #130, PR #136: [ADR-0022](0022-raw-queries.md)); copies keep
  `FETCH_RAISE`.
  *Amended 2026-12-22 (#15, PR #103): `aiterator()` is implemented and runs without a thread hop; the
  scan still covers async generators, and every write method not implemented yet is refused.*
  *Superseded in part 2026-11-30 by [ADR-0010](0010-async-fetch-modes-afetch.md) (#14, PR #77): copies keep `FETCH_RAISE_PEERS`; the rest of this item stands.*
- *Amended 2026-11-26 (#6, PR #65):* unit (`tests/unit/query/test_chaining.py`): a combination or
  proxied call never wraps a QuerySet one of its operands holds, for `|`, `&`, `^`, `union()`,
  `intersection()` and `difference()` with an empty receiver or argument, the second argument
  included; a combination whose operand has a filled cache shares it, and its own `all()`, like
  `aq(t.books).all().all()`, is a new unevaluated QuerySet; a user-defined method returning its
  receiver, an argument, the second argument or an unfilled stored QuerySet (`FETCH_RAISE` or
  another mode) is wrapped as a clone, and one with a filled cache is shared (no statement); a
  subclass overriding `all()`, `__or__`, `__and__`, `__xor__`, `__getitem__` or a Django chaining
  method and returning a stored QuerySet gets a clone. Integration: `alist()` of a combination
  leaves the QuerySets the caller and the operand wrappers hold unevaluated, a combination with an
  `alist()`-evaluated operand runs the statements the sync ORM runs (0 for each operator and for
  `none().union(u)`), `aq(manager).same().all().alist()` over a prefetched user-method result runs
  the one statement Django's does, and `aq(author.books).all().all().alist()` after
  `prefetch_related` runs the one statement Django's does.
- *Amended 2026-11-26 (#6, PR #65):* unit: `QuerySet | aq(...)`, `&` and `^` with a non-empty left
  side return a plain QuerySet that is not in `FETCH_RAISE`; with an empty left side `&` returns
  a plain QuerySet and `|` and `^` return the wrapper. Nested wrappers in arguments stay an
  undefined-behaviour limit and are not pinned by a test.
  *Superseded in part 2026-11-30 by [ADR-0010](0010-async-fetch-modes-afetch.md) (#14, PR #77): the plain QuerySet is not in `FETCH_RAISE_PEERS`
  (the mode the wrapper applies); the rest of this item stands.*
- *Amended 2026-11-26 (#6, PR #67):* differential
  (`tests/integration/test_read_api_differential.py`): `aget`, `afirst`, `acount` and `aexists`
  match the sync ORM, for example `test_aget_by_pk_matches_sync`,
  `test_aget_with_several_matches_raises_the_same_multiple_objects_returned`,
  `test_afirst_matches_sync`, `test_acount_matches_sync` and `test_aexists_matches_sync`; unit
  (`tests/unit/engine/test_read.py`):
  `test_aget_of_a_locking_queryset_asks_the_database_router_once` and
  `test_a_read_asks_the_database_router_once` (one routing decision per call),
  `test_async_for_fills_the_result_cache` and
  `test_async_for_over_a_cached_wrapper_issues_no_further_statement`.
- *Amended 2026-11-26 (#6, PR #67):* unit (`tests/unit/engine/test_query_clones.py`): the clone of
  `get_clone` (plain and after a combinator) and the `order_by("pk")` clone of `first_queryset`
  are `FETCH_RAISE` although the shared QuerySet is filled in a user fetch mode, and an ordered
  QuerySet or one without default ordering is returned unchanged; integration
  (`tests/integration/test_alist_prefetched_manager.py`):
  `test_a_relation_of_an_instance_an_engine_built_clone_loads_is_blocked` and
  `test_an_instance_an_engine_built_clone_loads_is_fetch_raise` (`aget` over a prefetched
  manager, an evaluated QuerySet and `none() | evaluated`, and a querying `afirst` over the last
  two), and
  `test_an_instance_read_from_the_shared_cache_keeps_its_fetch_mode` (`alist`, `async for`, an
  ordered `afirst`).
  *Superseded in part 2026-11-30 by [ADR-0010](0010-async-fetch-modes-afetch.md) (#14, PR #77): the `get_clone` / `first_queryset` clones are `FETCH_RAISE_PEERS`, and
  `test_an_instance_an_engine_built_clone_loads_is_fetch_raise` becomes
  `test_an_instance_an_engine_built_clone_loads_raises_on_fetch` (`FETCH_RAISE_PEERS`); the rest of
  this item stands.*
- *Amended 2026-11-26 (#6, PR #67):* integration
  (`tests/integration/test_alist_combination_caches.py`):
  `test_a_read_of_a_combination_with_a_filled_operand_runs_no_statement` and
  `test_a_read_of_a_combination_with_a_filled_operand_returns_what_django_does` run `alist`,
  `acount`, `aexists` and `afirst` over the four filled-operand shapes (`|` both ways, `^`,
  `union()`): Django and the wrapper run 0 statements and return the same result.
- *Amended 2026-11-26 (#6, PR #67):* unit (`tests/unit/query/test_objects.py`, model from
  `tests/support/swapped_model.py`, DB-free): for a swappable model whose setting names another
  model, `test_objects_of_a_swapped_out_model_raises_as_django_does` shows Django's manager
  raises `AttributeError`, and
  `test_aobjects_of_a_swapped_out_model_still_returns_an_async_queryset` pins the deliberate
  divergence of Decision 3 (`aobjects` returns an `AsyncQuerySet`).
  *Superseded in part 2026-11-26 by [ADR-0009](0009-async-manager-level-aobjects.md) (#69, PR
  #73): the swapped-out model's `aobjects` returns a bound `AsyncObjects`; the `objects` half of this item
  stands.*
- *Amended 2026-11-30 (#81, PR #87):* unit (`tests/unit/query/test_warning_location.py`)
  and integration (`tests/integration/test_warning_location.py`, PostgreSQL; MySQL/MariaDB with
  #7; *amended 2026-11-30 (#7, PR #70): they run on MySQL and MariaDB too*):
  the file (not the line) that the Decision 2 deprecation warnings point at through `aq()`
  and `Model.aobjects` is pinned (`query/queryset.py` for `select_related()` without arguments and
  a `%` alias, `engine/compiled.py` for JSONField `exact=None` under `alist`, `afirst`, `acount`
  and `aexists`, `_django/query.py` for a `from_db()` without `fetch_mode` of the queried or a
  `select_related()` model); the same builds and evaluations on the sync ORM point at the caller
  (every backend), two proxied call sites share one location while two plain ones do not, a
  user-defined method that calls `select_related()` points at itself on both paths, and
  `values_list(flat=True)` without a field points at the same file in Django on both paths.
- *Amended 2026-11-30 (#81, PR #87):* unit (`tests/unit/engine/test_materialize.py`,
  `tests/unit/django_drift/test_from_db_binding_drift.py`) and integration
  (`tests/integration/test_legacy_from_db_fetch_mode.py`, PostgreSQL; MySQL/MariaDB with #7;
  *amended 2026-11-30 (#7, PR #70): they run on MySQL and MariaDB too*): the
  instances of a `from_db()` override without `fetch_mode` are in the QuerySet's raising mode at
  the root and one and two `select_related()` levels down (Django's own iterable leaves them in
  `FETCH_ONE`), a mode the override set itself is replaced, a `None` it returns is passed through,
  `FETCH_PEERS` instances keep their mode and share their level's peers list as in Django, the
  deprecation warns once per binding as in Django; a deferred field (`alist`, `afirst`, `aget`) or
  an unloaded relation of one raises `FieldFetchBlocked` through `aq()` and `aobjects`, their rows
  match the sync ORM, and `_get_from_db` still returns a `partial` for Django's `from_db()` and for
  overrides that accept `fetch_mode` or `**kwargs`, and the bare method for one that does not.
  #15's `FETCH_RAISE_PEERS` swap extends these cases to that mode and to `afetch()` over legacy
  peers.
  *Amended 2026-11-30 (#15, PR #85): the `FETCH_RAISE_PEERS` part is done: unit
  (`tests/unit/engine/test_materialize.py`) and integration
  (`tests/integration/test_legacy_from_db_fetch_mode.py`, `aq()` and `aobjects`) show legacy
  instances in `FETCH_RAISE_PEERS` at the root and one and two `select_related()` levels down,
  each level sharing one peers list, and a blocked access raising `FieldFetchBlocked` with the
  `afetch()` note; a `None` a legacy `from_db()` returns is passed through in `FETCH_RAISE_PEERS`
  too, at the root and at a `select_related()` level (cached as None on the parent, the parents
  still peers), while Django's `FETCH_PEERS` raises `TypeError` there. A None from an override
  that accepts `fetch_mode` is passed through too, at the root and at a `select_related()` level
  (unit). `tests/unit/django_drift/test_related_populator_port_drift.py` pins
  `_django.query._populate` against Django's `RelatedPopulator.populate` by its AST (the body is
  equal once the one `obj is not None` guard is removed; the parameters are equal). The sync ORM's
  `FETCH_RAISE` gives the same rows and caches for a legacy None. The `afetch()` part moves to the #15 PR that adds `afetch()`.*
  *Amended 2026-12-01 (#15, PR #91): the `afetch()` part is done:
  `tests/integration/test_afetch_legacy_from_db.py` (PostgreSQL, MySQL, MariaDB) loads a
  relation of legacy instances (peers of one `aq()` evaluation) and one whose loaded objects come
  through a legacy `from_db()`: one statement for all the peers, each caching the object its key
  names, and the loaded objects are `FETCH_RAISE_PEERS` sharing one peers list.*
