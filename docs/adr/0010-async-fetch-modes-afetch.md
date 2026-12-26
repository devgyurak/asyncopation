# ADR-0010: Async fetch modes - `afetch()`, a raising mode that tracks peers, and the reuse/port split

- Status: Accepted
- Date: 2026-11-30
- Deciders: maintainer (@devgyurak) - directions 1-6 approved 2026-11-30 on #14 as the starting
  draft; the maintainer asked for an ADR-0006 Decision 4 amendment, which the `docs-and-adr` rule
  does not allow here (see the end of Context), so accepting this ADR also accepts the change of form
  to a partial supersession; accepted by: maintainer (@devgyurak), 2026-11-30 (the final wording
  and the partial-supersession form of ADR-0006 and ADR-0009 Decision 4) in the PR #77 review
- Architect review: APPROVE WITH CHANGES (architect review 2026-11-30, 16 required changes
  applied; re-review 2026-11-30: APPROVE WITH CHANGES, 4 remaining changes applied; final: APPROVE)
- Supersedes in part: [ADR-0006](0006-public-api-attachment.md) Decision 4 and the PR #67 mark of
  its Decision 2 in so far as they name the mode object `FETCH_RAISE` that `aq()`, `aobjects` and the
  engine-built clones apply (the raising behaviour stays), and the four ADR-0006 Validation items that
  pin that object: "copies keep `FETCH_RAISE`" (2026-11-25), "a plain QuerySet that is not in
  `FETCH_RAISE`" (2026-11-26, PR #65), "the clone of `get_clone` ... and the `order_by("pk")` clone of
  `first_queryset` are `FETCH_RAISE`" and `test_an_instance_an_engine_built_clone_loads_is_fetch_raise`
  (2026-11-26, PR #67); every other ADR-0006 Decision and Validation item stays in force.
  [ADR-0009](0009-async-manager-level-aobjects.md) Decision 4 in so far as it names the mode
  `FETCH_RAISE` that `aq(manager)`, the fresh `all()` / `get_queryset()` result and re-wrapped
  user-method results get, and its Validation item "a copied QuerySet method returns an
  `AsyncQuerySet` in `FETCH_RAISE`"; every other ADR-0009 item stays in force
- Amended: 2026-11-30 (#15, PR #86) - Decision 8 (the assignment re-check also skips an instance
  whose key changed during the awaits and leaves it uncached), Consequences (the deliberate
  divergence of the re-checks covers it) and a new Validation item (an instance re-keyed during the
  await stays uncached); approved by: maintainer (@devgyurak), 2026-11-30 in the PR #86 review;
  architect verdict: APPROVE (architect review 2026-11-30: APPROVE WITH CHANGES, 1 required change
  applied; re-review 2026-11-30 after the rationale correction: APPROVE)
- Amended: 2026-12-01 (#15, PR #91) - Context (the first-access `None` of `fetch_many` is Django
  6.1.3's), Decision 2 (subclasses overriding a ported method and select-for-update base managers
  are refused; the Result narrowed for them), Decision 6 (the single-level prefetch core refuses
  both), Consequences (the divergences), Decision 8 (how `afetch` meets an instance the load
  skipped: `__get__` again with the call's mode, the question the PR #86 amendment left open; the
  no-row outcome of the forward one-path's `get()` re-checked as its assignment is; a relation
  another task cached during the one-path read through the pre-checks; the one-path re-check reading
  the pre-checks' relation cache), Decision 9 (a port adapted to hold on two patch releases of the
  pinned minor; the reverse-FK / M2M / `GenericRelation` dispatch pinned by subclass checks instead
  of imports) and new Validation items (the skipped instance, the stale-key `DoesNotExist`, the
  gate, the dispatch pins, the refusals, the statement comparison until #79, the `FETCH_ONE`
  comparison through a peers-tracking `FetchOne`) and the differential Validation item; approved by:
  maintainer (@devgyurak), 2026-12-01 in the PR #91 review; architect verdict: APPROVE WITH CHANGES
  (design check 2026-11-30, 10 required changes applied; amendment review 2026-12-01, 6 required
  changes applied; review-round-1 amendment review 2026-12-01, 4 required changes applied;
  final-wording re-review 2026-12-01, 1 required change applied; stale-key `DoesNotExist` review
  2026-12-01, 2 required changes applied; one-path re-read and no-row sentinel review 2026-12-01, 4
  required changes applied; re-check cache review 2026-12-01, 2 required changes applied)
- Amended: 2026-12-01 (#9, PR #79) - the differential Validation item and the PR #91 Validation item
  on the statement comparison (the `assert_num_queries` / `CaptureQueriesContext` comparison they
  announced for #79 is added: the `afetch()` differential compares, next to the SQL and parameters,
  the query counts per alias of both sides, `asyncopation.testing.capture_queries` (what
  `assert_num_queries` counts) against Django's `CaptureQueriesContext`), and the sync-runner
  differential Validation item (the three-way differentials of the fetch cores, the single-level
  prefetch core and `core_trio.py` compare the same counts of each side, the async runner's counted
  by `capture_queries`); approved by: maintainer (@devgyurak), 2026-12-01 in the PR #79 review (the
  `afetch()` differential and the fetch cores' three-way differential compare query counts),
  maintainer (@devgyurak), 2026-12-01 in the PR #79 review (the same counts in the single-level
  prefetch core's and `core_trio.py`'s three-way differentials); architect verdict: APPROVE
  (architect review 2026-12-01, final PR #79 text: the three #9 marks (the differential item, the
  sync-runner item and the PR #91 statement-comparison item) checked against
  `test_afetch_differential.py` (query counts
  per alias equal, Django's pinned at 0 or 1 per case), `fetch_trio.py`, `prefetch_trio.py` and
  `core_trio.py` (Django's method and the sync runner counted by `CaptureQueriesContext`, the async
  runner by `capture_queries`); the PR #91 Amended line unchanged from develop; the approval records
  as given; replacing the earlier verdict of 2026-12-01)
- Amended: 2026-12-01 (#15, PR #95) - Context (where Django reads a deferred attname on the way, the
  vanished peer's second load, `refresh_from_db`'s instance and its prefetched-objects early return),
  Decision 1 (the mode reaches an instance only once it is constructed), Decision 2 (a field
  descriptor's `__get__` / `__set__` honoured; `DeferredAttribute` subclasses that override a ported
  method, a nested load through a class attribute that is no `DeferredAttribute`, select-for-update
  and prefetch-lookup base managers on the field paths and an `ImageField` with dimension fields
  refused; the select-for-update and prefetch-lookup refusals of a relation may
  follow a nested key statement; the nested-load mechanism, with the relation cache entry left by a
  requester's own key write-back that covered the relation's field taken off the instance and put
  back on an error exit (a failing restore a note on the original, a `BaseException` propagating);
  the key another task wrote during a parent-chain link load kept (a recorded difference); the
  Result narrowed for these refusals and for
  lazy loads during construction), Decision 3 (`refresh_from_db`'s instance, once constructed),
  Decision 4 (`BatchSize`, the prefetched-objects early return, why a
  `refresh_from_db` override is not refused), Decision 5 (the module split), Decision 6 (the shared
  preparation loop; the core's deferred-key refusal as a backstop), Decision 8 (the field re-checks;
  the field one-path write-back as an exception to the keep rule; the relation while its copy is
  off the instance; cancellation per stage),
  Decision 9 (the ported functions, pins and ledger rows), Consequences (the divergences; the
  construction-time limitation) and new Validation items; approved by: maintainer (@devgyurak),
  2026-12-01 in the PR #95 review; architect verdict: APPROVE (design check 2026-12-01, 9 required changes applied; amendment
  review 2026-12-01: APPROVE WITH CHANGES, 3 required changes applied; re-review 2026-12-01: APPROVE;
  review-round-1 re-review 2026-12-01: APPROVE; review-round-2 design check 2026-12-01: APPROVE WITH
  CHANGES, 11 required changes applied; review-round-2 re-review 2026-12-01: APPROVE WITH CHANGES, 3
  required changes applied; final re-review 2026-12-01: APPROVE; review-round-3 design check 2026-12-01: APPROVE WITH CHANGES
  (detach-and-restore instead of the registry, and 2 required changes applied); review-round-3
  re-review 2026-12-01: APPROVE; review-findings design check 2026-12-01: APPROVE WITH CHANGES, 3
  required changes applied; re-review 2026-12-01: APPROVE; re-review 2026-12-01 (Decision 8
  write-back exception): APPROVE WITH CHANGES, 6 wording changes applied; then APPROVE); the
  Validation scope mark accepted by the maintainer as a clarification of scope (Decision 4's
  `refresh_from_db` port already implied it), 2026-12-01
- Amended: 2026-12-22 (#15, PR #100) - Decision 2 (what a generic foreign key refuses: a descriptor or field
  subclass that overrides a ported method, and when its base-manager refusals are raised), Decision 5
  (its modules), Decision 6 (its level of the single-level prefetch core), Decision 7 (a target type
  whose row is missing, the types loaded before the assignment, a type another task cached
  meanwhile, a key that names a proxy model), Decision 8 (its one-path re-check), Decision 9 (the
  ported functions and pins), Consequences (the divergences) and new Validation items; approved by:
  maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review
  2026-12-22, required changes applied)
- Amended: 2026-12-22 (#17, PR #102) - Decision 2 (a base manager with its own `prefetch_related`
  lookups is supported, no longer refused, for relations and for fields), Decision 3 (the mode of the
  objects `prefetch_related` loads), Decision 5 (its modules), Decision 6 (the prefetch core is the whole of
  `prefetch_related_objects`, its driver stays in `engine`, deferred keys are loaded, what stays
  refused), Decision 7 (two more by-model ContentType lookups), Decision 8 (when an evaluation
  publishes its result cache, where the next level descends when another task filled an instance, a
  cancellation in a base manager's own lookups), Decision 9 (the ported
  functions, two imported descriptor classes and the pins), Consequences (the divergences) and the
  Validation items on the lifted refusals (the relation ones, declared "until #17", and the field one,
  which had no declared end and which the approval must name) and of #17; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0; the lifted refusal was named and approved on the same day); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-22, 8 required changes
  applied); after the merge review of 2026-12-22 the text on a level's own lookups (Decisions 2, 6 and
  8) was corrected and the descent of Decision 8 added
- Amended: 2026-12-22 (#15, PR #103) - Decision 5 (the `in_bulk` port moved to `_django/in_bulk.py` and is whole, shared by `fetch_many` and `ain_bulk()`) and Decision 9 (its `ported` entry covers the whole function, whose AST differs on Django main); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-22, changes applied)
- Amended: 2026-12-25 (#131, PR #133) - Decision 3 (the mode of what `aprefetch_related_objects()` loads), Decision 6 (the public function, what it refuses, what it reads of the caller's instances), Decision 7 (one more by-model ContentType lookup), Consequences (the divergences) and new Validation items; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0) (the maintainer asked for the function on 2026-12-25); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-25, 8 required changes applied)
- Amended: 2026-12-26 (#105, PR #149) - Decision 9 (a gate for Django's next minor, `AFTER_6_1`, beside the one for patch releases; `in_bulk`, `contains` and `aiterator` hold on Django main); the chosen option is unchanged; approved by: maintainer (@devgyurak), 2026-12-26 (approval of the texts of PR #149 and PR #150 before the merge of #150); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-26, required changes applied)
- Amended: 2026-12-26 (#147, PR #150) - Decision 5 (the cores yield an `Await` for a declared `aget()` / `ain_bulk()`), Decision 6 (deferred keys of a class with its own `get()` are refused) and Decision 8 (its `DoesNotExist`); decided by [ADR-0023](0023-declared-async-overrides.md) Decision 11; approved by: maintainer (@devgyurak), 2026-12-26 (approval of the texts of PR #149 and PR #150 before the merge of #150); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-26, required changes applied)
- Amended: 2026-12-26 (PR #152) - Decision 9 (the lock and the floor move to Django 6.1.4, a security release, so the 6.1.3 variant of `ForwardManyToOneDescriptor.__get__` and its gate are gone, as its 2026-12-01 mark announced), Context and Decision 8 (sentences about 6.1.3) and Validation (the checks of both variants and of the gate are dropped with them); the chosen option is unchanged; approved by: to be confirmed by the maintainer (@devgyurak) in the PR review (asked for the new Django version on 2026-12-26); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-26, required changes applied)

## Context
Plan §4.5 makes lazy loading explicit: Python attribute access cannot be awaited, so `aobjects` /
`aq()` load instances in a raising fetch mode and `await obj.afetch("relation")` loads a relation
(by default for all peers in one query) after which plain attribute access works. ADR-0006 Decision 4
already applies `FETCH_RAISE` and states that `afetch()` is explicit and non-recursive. Issue #14
researches Django 6.1.3's fetch-mode internals before #15 implements it; this ADR records the
findings (four `django-researcher` reports, one per fetcher, plus one on the single-level prefetch
path, and two spikes) and the decisions. Paths below are relative to `django/` of Django 6.1.3.

### Fetch modes (`db/models/fetch_modes.py`)
- `FetchMode` (`track_peers = False`, abstract `fetch(fetcher, instance)`), `FetchOne`
  (`fetcher.fetch_one(instance)`), `FetchPeers` (`track_peers = True`; dereferences
  `instance._state.peers`, calls `fetch_many(live)` when more than one peer is alive, else
  `fetch_one`) and `FetchRaise` (raises `FieldFetchBlocked(f"Fetching of
  {instance.__class__.__qualname__}.{fetcher.field.name} blocked.") from None`). Each singleton's
  `__reduce__` returns its global name, so pickling stores a reference, not state.
- Only the three singletons are exported by `django.db.models`; `FetchMode` and its subclasses are
  internal. Django never compares a mode by identity: its only reads are `fetch_mode.fetch(...)`
  in the four fetchers and `fetch_mode.track_peers` in `ModelIterable` (`db/models/query.py:173`),
  `RawModelIterable` (`:248`) and `RelatedPopulator.populate` (`:3080`).
- `ModelState.fetch_mode` defaults to `FETCH_ONE` through a non-data descriptor
  (`db/models/base.py:470-475`); `ModelState.__getstate__` drops `peers` (weakrefs cannot be
  pickled, `base.py:491-495`). `Model.from_db(..., fetch_mode=)` sets the mode
  (`base.py:618-630`); `QuerySet.create()` copies the QuerySet's mode (`query.py:753`).

### The four fetchers
`__get__` of each fetcher does pure pre-checks, then calls `instance._state.fetch_mode.fetch(self,
instance)`, then reads the cache. The sync I/O is inside `fetch_one` / `fetch_many`.

| Fetcher | Pre-checks before `fetch()` (pure) | `fetch_one` I/O | `fetch_many` I/O | Mode propagated to loaded objects |
|---|---|---|---|---|
| `ForwardManyToOneDescriptor` (and `ForwardOneToOneDescriptor`), `fields/related_descriptors.py:234-292`, `:392-410` | cache hit; null local value -> `None` cached, no fetch; value found on a cached ancestor (`_traverse_ancestors`); `RelatedObjectDoesNotExist` for a non-null FK left `None` | `get_object`: `get_queryset(instance=).get(get_reverse_related_filter(instance))` on `_base_manager` (router hint `instance`), then the reverse one-to-one cache. O2O parent link (MTI) builds the parent from the child's columns without a query when none is deferred | `prefetch_related_objects(missing, name)`; for a one-to-one `get_prefetch_querysets` evaluates its QuerySet itself (`:216-219`), for a plain FK `prefetch_one_level` does (`query.py:2924`) | `get_queryset(...).fetch_mode(instance._state.fetch_mode)` (`:172`); MTI parent copies `_state.fetch_mode` but no peers (`:408`) |
| `ReverseOneToOneDescriptor`, `:527-577` | cache hit (a cached `None` raises `RelatedObjectDoesNotExist`); unsaved instance -> `None` cached, no fetch | `get_queryset(instance=).get(**get_forward_related_filter(instance))`; `DoesNotExist` -> `None` cached; forward cache on the loaded object | `prefetch_related_objects(missing, accessor_name)`; `get_prefetch_querysets` evaluates inside (`:503-505`) | `:473` (as above) |
| `GenericForeignKeyDescriptor` (6.1 separates it from `GenericForeignKey`), `contrib/contenttypes/fields.py:245-294` | cache hit with matching content type and pk; cached `None` returned as is. **The match check calls `get_content_type(obj=rel_obj)`, which queries ContentType on a cold cache even for a loaded object, in every mode (`:263`, may `get_or_create`)** | `get_for_id` (query on a ContentType cache miss), then `model_class()._base_manager.using(instance._state.db).get(pk=)`; missing row -> `None` cached; mode assigned to the target, no peers | `prefetch_related_objects`; `get_prefetch_querysets` groups by content type, resolves each with `get_for_id` and evaluates one `pk__in` QuerySet per content type inside (`:212-221`, routed without hints); `gfk_key` resolves content types again during assignment | fetch_one assigns `rel_obj._state.fetch_mode` (`:288`); fetch_many `queryset.fetch_mode(instances[0]._state.fetch_mode)` (`:221`), one peers list per content type |
| `DeferredAttribute`, `db/models/query_utils.py:259-317` | attname in `__dict__`; `_check_parent_chain` (MTI parent pk, no query); unsaved instance -> `AttributeError` | `refresh_from_db(fields=[attname])`: `_base_manager.db_manager(None, hints).filter(pk=).only(attname).get()`, then the write-back loop (`base.py:735-817`: also writes pk / parent-link attnames, copies or clears relation caches, copies `_state.db`) | `field.model._base_manager.using(instances[0]._state.db).values_list(attname, flat=True).in_bulk(pks)` (batched by `connections[db].ops.bulk_batch_size`, `query.py:1247-1350`), `setattr` back; a vanished row stays deferred and the requester gets `DoesNotExist` | neither path changes the instance's mode or peers |

Further facts that shape the port:
- **`FETCH_RAISE` does no I/O before raising**: nothing is cached and no query runs (spike 1 and
  all four reports), with one exception independent of the mode: the GFK match check above.
- **A deferred FK attname** (`only("id")`, then `book.author`) runs the `DeferredAttribute` fetch
  first, then the relation fetch: two fetches, two queries, two mode decisions. Every other attname a
  fetcher reads before its query triggers the same nested fetch in the instance's mode: the parent's
  `to_field` value a reverse one-to-one filters on (`get_foreign_related_value`), the GFK
  content-type and object-id attnames, and the parent-link attname `_check_parent_chain` reads.
  *Amended 2026-12-01 (#15, PR #95): where these reads happen. The forward `__get__` reads the
  requester's local attnames before `fetch()`, in the requester's mode (under `FETCH_PEERS` that one
  `fetch_many` loads the attname of every live peer lacking it). The reverse one-to-one `__get__` reads
  only the pk; its `fetch_one` reads the parent's `to_field` value before its `get()`, and on the
  many-path `get_prefetch_querysets` reads it (`instance_attr`) on each missing peer in order, after
  `prefetch_related_objects`' preparation loop set `_prefetched_objects_cache = {}` on them, so the
  first missing peer whose value is deferred loads it through its own mode and peers. The forward
  many-path reads every missing peer's attname again there: a peer whose key is still deferred (its
  row vanished after the evaluation) runs a second `fetch_many` and raises its own `DoesNotExist`,
  which ends the requester's access before any relation query. `refresh_from_db`'s instance is built
  by `ModelIterable` and runs `post_init`: an `ImageField` with `width_field` / `height_field` reads
  the deferred dimension fields there (nested loads, or the image file from storage when they are
  empty), and the write-back copies them (`non_loaded_fields` is read after `post_init`). A
  `fields=[name]` that names an entry of `_prefetched_objects_cache` deletes the entry and returns
  without a query; `__get__` then raises `DoesNotExist`.*
- **The GFK statements on a cold ContentType cache** interleave: `fetch_one` runs `get_for_id`
  (one ContentType query) then the target query; `fetch_many` runs, per content type in order of
  first appearance, one `get_for_id` query then one `pk__in` target query. `get_for_model` (the match
  check of a cached object) creates a missing ContentType row with `get_or_create`, a write.
- **`fetch_one` and `fetch_many` differ observably** and a faithful port keeps both: a dangling
  non-null FK raises `DoesNotExist` from `fetch_one` (nothing cached) but is cached as `None` by
  `fetch_many`, and `__get__` returns that `None` on the first access (its post-fetch return skips the
  null check) and raises `RelatedObjectDoesNotExist` on the next; `fetch_many` sets
  `_prefetched_objects_cache = {}` on every missing peer; the GFK `fetch_many` path drops a peer whose
  cached object is stale (content type or pk changed) and returns the stale object, `fetch_one`
  refreshes it; the deferred `fetch_one` builds a model instance (`from_db`, `post_init`) while
  `fetch_many` reads value rows.
  *Amended 2026-12-01 (#15, PR #91): the first-access `None` is Django 6.1.3's behaviour; the
  upcoming Django 6.1.4 (Django ticket #37513; c67d872765e0 on main, backported to stable/6.1.x as
  0ad3aec64111) applies the null check after the fetch too, so the first access raises
  `RelatedObjectDoesNotExist`. Decision 2's Result follows the installed Django (Decision 9's
  mark).* *Amended 2026-12-26 (PR #152): 6.1.4 is out and the minimum, so the first access always raises.*
- **Usable as-is from async code** (no I/O): the descriptors' `get_queryset(instance=)`,
  `get_forward_related_filter` / `get_reverse_related_filter`, `get_local_related_value` /
  `get_foreign_related_value` (only when the attnames are loaded), `FieldCacheMixin`
  `is_cached` / `get_cached_value` / `set_cached_value`, `RelatedObjectDoesNotExist`,
  `normalize_prefetch_lookups`, `get_prefetcher` for these four kinds, the plain-FK
  `get_prefetch_querysets`, `ContentType.model_class()`, `ContentTypeManager._add_to_cache` (two
  dict writes into `_cache[alias]`, keyed by id and by `(app_label, model)`; every `db_manager()` copy
  shares the dict).
- **Must be ported** because the I/O sits in the middle: every `__get__` (around `fetch()`), every
  `fetch_one` / `fetch_many`, both forward descriptors' `get_object` (`qs.get()`),
  `get_prefetch_querysets` of the one-to-one, reverse one-to-one and GFK descriptors (they evaluate
  before returning), `prefetch_related_objects` (single-level path, Q:2646-2754) and
  `prefetch_one_level` (prepare Q:2898-2922, evaluate Q:2924, assign Q:2926-2981), the
  `refresh_from_db` subset the deferred `fetch_one` uses and the flat branch of `in_bulk`.
  `Model.arefresh_from_db`, `QuerySet.ain_bulk`, `aget` and `aprefetch_related_objects` are
  `sync_to_async` wrappers (banned, non-negotiable 1).

### Our side today
- `engine/materialize.py:84-90` (ported `ModelIterable`) already builds a peers list when the
  QuerySet's mode has `track_peers`, through `_django.query.set_peers`; Django's `RelatedPopulator`
  (reused through `_django.query.related_populators`) does the same for `select_related` objects.
  With `FETCH_RAISE` (`track_peers = False`) no peers list is ever built, so `afetch()` would have
  no peers to batch.
- `FETCH_RAISE` is compared by identity in `query/queryset.py:312` (`_wrap`) and `:366`
  (`manager_queryset`, the in-place switch that `aq(manager)` and the manager-level `aobjects` of
  ADR-0009 share), set by `_raise_clone` (`:323`), by `manager_queryset` (`:368`) and by
  `_django.query.raise_on_fetch` (the clones `aget` / a querying `afirst` build, `engine/read.py`);
  `wrap_result` (`:372`) re-wraps user-method results through `_wrap`; dozens of test lines name it.
- Layers (`pyproject.toml` import-linter): `query` (7) > `deletion | prefetch` (6) > `fetch` (5) >
  `engine` (4) > ... > `_django` (0). The mode is needed by `query`, by `engine` (through
  `_django.query.raise_on_fetch`) and by `fetch`; `fetch` cannot import `prefetch`.
- `aq()` of a Manager, and the manager-level `aobjects` (ADR-0009 Decision 4: copied QuerySet
  methods, the fresh `all()` / `get_queryset()` result), switch the manager's fresh QuerySet to the
  mode in place unless it already is `FETCH_RAISE`, which marks it as possibly shared and gets a
  clone (ADR-0006 Decision 4, PR #65 mark).
- ADR-0007 runs every synchronous stretch of a core inside `compile_scope`; ADR-0008 Decision 2
  keeps model construction, `from_db_value` and other user code outside it.

### Spikes (scratchpad only; not in the repository)
- Spike 1 (sync ORM, SQLite, harness models plus an MTI pair): a `FetchRaise` subclass with
  `track_peers = True` and `__reduce__` returning its global name gives one shared peers list per
  evaluation from `ModelIterable` and per `select_related` level from `RelatedPopulator`; it is
  propagated by `Model.from_db(fetch_mode=)`, by all four fetchers' QuerySets (the objects
  `fetch_many` loads become peers of each other, `fetch_one` gives a one-element list, the GFK
  `fetch_one` target gets the mode without peers), by reverse-FK, M2M and `GenericRelation` managers
  and by `QuerySet.create()`; access raises the same `FieldFetchBlocked` with no query for every
  fetcher, MTI parent links and deferred parent fields included; `pickle` keeps the mode's identity
  (peers dropped), `copy` / `deepcopy` return the singleton, a pickled QuerySet keeps it, and
  `isinstance(mode, FetchRaise)` holds. A loaded GFK read with a cold ContentType cache ran one sync
  query.
- Spike 2 (our engine, PostgreSQL, a session-only database): with the subclass set on the
  wrapper's QuerySet, `alist()` instances and their `select_related` authors share peers lists
  (100 rows, one list each) and access still raises; `aget` (`raise_on_fetch`), `_wrap` and `aq()`
  put `FETCH_RAISE` back, so those identity checks are exactly what #15 changes; an engine-built
  instance pickles with the mode.

Prior art: Django's own `FETCH_PEERS` (the batching semantics we follow), SQLAlchemy
`lazy="raise"` + `awaitable_attrs`, Hibernate Reactive `Mutiny.fetch()` (explicit, non-recursive),
Ecto `Repo.preload` on loaded structs.

### Why ADR-0006 is superseded in part, not amended
The maintainer asked for an amendment of ADR-0006 Decision 4. The `docs-and-adr` rule allows an
in-place amendment only when the chosen Option is unchanged **and no Validation item becomes
invalid**; an amendment "must never drop or contradict" one. The Option (C, composition) is
unchanged, but four Validation items pin the `FETCH_RAISE` object itself: copies keep
`FETCH_RAISE`; a reflected operator returns a QuerySet "not in `FETCH_RAISE`" (pinned by
`tests/unit/query/test_chaining.py`, which would then test nothing); the `get_clone` /
`first_queryset` clones are `FETCH_RAISE`; and
`test_an_instance_an_engine_built_clone_loads_is_fetch_raise` asserts the `FetchRaise` class. They
stop holding, so, as ADR-0009 did for ADR-0006 Decision 3, this ADR supersedes the affected parts and
its Validation replaces each of them. ADR-0009 (Accepted, implemented in #72) is in the same
position: its Decision 4 applies `FETCH_RAISE` on the manager-level paths and one of its Validation
items pins "a copied QuerySet method returns an `AsyncQuerySet` in `FETCH_RAISE`", so it is
superseded in part the same way.

## Options
### A - `FETCH_RAISE` stays the default; `afetch()` loads one instance, or takes the list
+ no Django subclass, no change to ADR-0006. - no peers exist, so `await book.afetch("author")`
cannot batch (the flagship N+1 fix of plan §4.5 is lost) unless the caller passes the parents
(`afetch_many(books, "author")`), which is `prefetch_related` under another name.

### B - Our own peers registry outside Django (`WeakKeyDictionary` filled by our materializer)
+ the mode stays `FETCH_RAISE`. - duplicates Django's peers mechanism; `RelatedPopulator`, the
fetchers' propagation and related managers would not fill it, so objects loaded by `select_related`
or by `afetch` itself have no peers unless each of those paths is ported too.

### C - A raising mode that tracks peers (subclass of `FetchRaise`) + explicit `afetch()`
+ Django's own machinery (`ModelIterable`, `RelatedPopulator`, fetcher propagation, managers,
pickling) builds and carries the peers unchanged (spikes 1 and 2); access still raises exactly like
`FETCH_RAISE`. - subclasses an internal class (ledger + drift test); one weakref per loaded instance;
the identity checks and tests that name `FETCH_RAISE` change; pickles reference our module path.

### D - Awaitable descriptors (`await book.author`)
Rejected in plan §4.5 (the return type depends on load state; `book.author.name` breaks after
`select_related`).

### E - Run the sync fetchers through `sync_to_async` or a greenlet
Banned (non-negotiable 1; ADR-0007 option B).

## Decision
**C.** The six directions approved on #14 hold after the research; this section fixes their detail.

1. **The default mode is `FETCH_RAISE_PEERS`** (approved direction 1). `FetchRaisePeers(FetchRaise)`
   with `__slots__ = ()`, `track_peers = True` and `__reduce__` returning `"FETCH_RAISE_PEERS"`, and
   the singleton `FETCH_RAISE_PEERS`, live in **`asyncopation._django.fetch_modes`**: `FetchRaise` is
   an internal Django class (ledger, guard A203), and the mode is needed by `query`, `engine` and
   `fetch`, which all sit above `_django` (`fetch` is above `engine` and below `query`, so it cannot
   hold the mode). Its `fetch()` raises Django's `FieldFetchBlocked` with Django's message unchanged
   and adds one note (`add_note`) naming `await afetch(instance, "<name>")`.
   - It replaces `FETCH_RAISE` wherever ADR-0006 and ADR-0009 apply the mode: `aq()`, every
     QuerySet `aobjects` returns (ADR-0009's manager-level paths: a copied QuerySet method through
     `aq(manager)`, the fresh `all()` / `get_queryset()` result switched in place by
     `manager_queryset`, user-method results cloned by `wrap_result`), the wrapper's re-wrapping
     (`_wrap`, `_raise_clone`, copies) and the engine-built clones (`raise_on_fetch`: `aget`, a
     querying `afirst`).
   - **Shared QuerySets stay protected.** Where ADR-0006 Decision 4 treats a QuerySet that is
     "already `FETCH_RAISE`" as possibly shared, the test becomes `isinstance(mode, FetchRaise)`:
     `aq(manager)` and the manager-level `aobjects` (`manager_queryset`), given a fresh QuerySet in
     Django's `FETCH_RAISE` or in `FETCH_RAISE_PEERS`, clone it and never switch it in place. A
     re-wrapped result whose mode is not `FETCH_RAISE_PEERS` (Django's `FETCH_RAISE` included) is
     cloned, as any other mode is.
   - Not public API: users never need the object (they see `FieldFetchBlocked`). Its import path and
     name are part of the pickle format of instances and stay stable (a drift test pins them).
   *Amended 2026-12-01 (#15, PR #95): the mode reaches an instance only once it is constructed:
   `Model.from_db` runs `cls(*values)` before it sets `_state.fetch_mode` (the engine sets it after
   a deprecated `from_db()` binding returns; `parent_from_columns` after `rel_model(**kwargs)`).
   User code in `__init__`, in `pre_init` / `post_init` handlers, or in a `from_db()` override before
   `super().from_db()` returns (or in one that does not pass `fetch_mode` on) sees `ModelState`'s
   default `FETCH_ONE`. A lazy load there (a deferred field or an unloaded relation) takes Django's
   sync path, which raises `SynchronousOnlyOperation` on the event-loop thread (`async_unsafe`; with
   `DJANGO_ALLOW_ASYNC_UNSAFE` it blocks the loop, the user's opt-out), where the sync ORM queries.
   This holds for every `aq()` / `aobjects` evaluation and every instance `afetch` builds: a
   limitation of materializing on the loop (non-negotiable 1), recorded in Consequences.*
2. **`afetch()` API** (directions 3 and 4).
   ```python
   from asyncopation import AFETCH_ONE, AsyncFetch, afetch


   class Book(models.Model):
       aobjects = AsyncObjects()
       afetch = AsyncFetch()  # bound: await book.afetch(name, *, mode=AFETCH_PEERS)


   AsyncFetch.attach(User)  # third-party model, like AsyncObjects.attach

   author = await book.afetch("author")  # AFETCH_PEERS: all peers, one query
   author = await book.afetch("author", mode=AFETCH_ONE)  # this instance only
   title = await afetch(book, "title")  # free function, any instance
   ```
   - `afetch(instance, name, /, *, mode=AFETCH_PEERS)` lives in `asyncopation.fetch`, with the
     `AsyncFetch` descriptor (a non-data descriptor returning the bound call; `attach(model,
     name="afetch")` sets it on a model that cannot declare it), `AFETCH_ONE` and `AFETCH_PEERS`;
     all four are exported lazily from the package root. `Model` is never patched.
   - `AFETCH_ONE` / `AFETCH_PEERS` are our own constants, not Django fetch modes, and are never set
     on a QuerySet or instance; any other `mode` value raises `TypeError`. `AFETCH_PEERS` follows
     `FetchPeers.fetch`: the live peers of `instance._state.peers` (whatever the instance's own mode,
     so peers of sync-loaded `FETCH_PEERS` instances count), the many-path when more than one is
     alive, else the one-path. An `aget` result, an unpickled instance, an MTI parent built from its
     child and a GFK `fetch_one` target have no peers and take the one-path; so `AFETCH_PEERS` on an
     MTI parent link of `alist()` results queries (the many-path) where `AFETCH_ONE` builds the parent
     without a query, as in Django.
   - `name` is what attribute access uses: a forward FK / one-to-one or GFK name, a reverse
     one-to-one accessor, or a concrete field name or attname (`"title"`, `"author_id"`). The fetcher
     is found on the class (`type(instance).<name>`) with `isinstance` against the Django descriptor
     classes of the Context, in `_django`; subclasses are accepted, but their own `__get__` is not
     honoured (the ported logic runs). Reverse FK, M2M and `GenericRelation` managers raise
     `TypeError` pointing to `aq(instance.<name>)`; any other attribute raises `TypeError`; an
     unknown name raises `AttributeError` as `getattr` does. The GFK classes are imported only when
     `django.contrib.contenttypes` is installed (`_django.apps.is_installed`; its `fields` module
     imports its models, which raises when the app is absent).
     *Amended 2026-12-01 (#15, PR #91): a subclass that overrides a method the port replaces
     (`get_object`, `fetch_one`, `fetch_many`, `get_prefetch_querysets` of the Django class it
     derives from) raises `NotImplementedError` before any I/O, because the ported logic would
     bypass the override silently (`_django.fetch.refuse_overrides`; the single-level prefetch core
     refuses it too); overriding `__get__` stays accepted and not honoured, `get_queryset` and
     `is_cached` are called as they are. A related model whose base manager selects for update
     raises `NotImplementedError` before any I/O wherever a query would load the relation: the
     one-path's `get()` reads `connections[alias].features.supports_select_for_update_with_limit`,
     which no scopeless request answers (a new request would amend ADR-0007 Decision 1), and the
     many-path (the single-level prefetch core) refuses it too, so that every query through such a
     manager is refused whatever the number of live peers; an MTI parent built from the child's
     columns runs no query and is not refused, as Django runs none there. Django itself raises
     `TransactionManagementError` for such a query outside `atomic` and runs it inside; asyncopation
     refuses it in both cases. This narrows the Result below for these two cases only.*
     *Amended 2026-12-01 (#15, PR #95): "their own `__get__` is not honoured" covers the relation
     descriptors only: a `DeferredAttribute` subclass's `__get__` and `__set__` are honoured (the
     value is read with `getattr` after the load, Result below, and written with `setattr`, as
     Django's loads write it; `FileDescriptor`). A `DeferredAttribute` subclass that overrides
     `fetch_one`, `fetch_many` or `_check_parent_chain` raises `NotImplementedError` before any I/O,
     also when its attname is a nested load (`refuse_overrides`, per Django base class). A nested
     load whose attname's class attribute is no `DeferredAttribute` raises `NotImplementedError`,
     named after the relation or field asked for, before that nested load's I/O (Django would call
     that descriptor; `refuse_nested_target`). On the field
     paths each path refuses the base manager QuerySet it would evaluate (the one-path's
     `type(instance)._base_manager`, the many-path's `field.model._base_manager`, which differ for an
     inherited MTI field, as in Django) when it selects for update, and when it has its own
     `prefetch_related` lookups (Django's one-path would prefetch on its temporary instance; its
     many-path ignores them on value rows: `prefetch_related_objects` quits there), both before the
     `BatchSize` / `Evaluate` requests. An `ImageField` with `width_field` / `height_field` is refused
     before its load on both paths (a loaded value is read without a refusal, as without a query;
     Context: its `post_init` handler cannot run without sync I/O, and a
     one-path-only refusal would make the outcome depend on the number of live peers), also for an
     MTI child or a proxy of the declaring model, whose instances Django does not send to the handler
     (it is connected with the declaring model as sender): a conservative refusal. The relation
     paths' select-for-update refusal, and that of a base manager with its own `prefetch_related`
     lookups (Decision 6: on the many-path, the single-level prefetch core's refusal, which names
     issue #17; on the one-path, `alist()`'s refusal of `prefetch_related` evaluation (Phase 4), met
     by its `get()`'s `Evaluate`; both before any I/O, and #17 lifts both), are raised before the
     query of the stage that would go through that manager: when the relation's key is deferred, its
     nested load runs first (one statement), as Django loads the key before it evaluates that
     QuerySet (and then raises `TransactionManagementError` outside `atomic` for the first).*
     *Amended 2026-12-22 (#17, PR #102): a base manager with its own `prefetch_related` lookups is no
     longer refused, for relations and for fields: its lookups run where Django runs them. A
     foreign key's many-path adds them to its own run (the lookups `prefetch_one_level` returns);
     those of a one-to-one (both ways; in `prefetch_related` also a reverse foreign key) and of a
     generic foreign key run inside the level's `Evaluate`, before the back pointers are set, because
     Django evaluates those QuerySets in `get_prefetch_querysets`. A relation's
     one-path and a field's one-path run them in the `Evaluate` of their `get()`, and a field's
     many-path ignores them (value rows). The other refusals stand.*
     *Amended 2026-12-22 (#15, PR #100): for a GFK the refused overrides are `fetch_one`, `fetch_many` and
     `get_prefetch_querysets` of its descriptor and `get_content_type` of its field, which the port
     replaces; `is_cached` is called as it is. The base-manager refusals concern the target model of
     one content type, which is known only once that ContentType is: they are raised before that
     type's target query, so ContentType statements, and on the many-path the target queries of
     earlier content types, may have run. Nothing is assigned then. The GFK pre-checks return
     `LoadAttname` for the content type attname (not on an unsaved instance, whose `AttributeError`
     Django swallows), then for the object id, both before they read the relation cache.
     `refresh_from_db(fields=[attname])` never processes a GFK's cache, so a key write-back never
     covers it (here and in Decision 8) and nothing is taken off or put back.*
   - **Result:** `await afetch(obj, name)` returns, or raises, what `obj.<name>` does under the
     matching Django mode (`FETCH_PEERS` / `FETCH_ONE`), Django's `fetch_one` / `fetch_many`
     differences included (Context). The relation `__get__`s are ported with `fetch()` replaced by
     the awaited load; for a deferred attribute the value is read with `getattr` after the load
     (the attname is then in `__dict__`, so `FileDescriptor` and other `DeferredAttribute`
     subclasses wrap it as in sync). Afterwards plain attribute access works for the instance and,
     on the peers path, for every peer the load filled (a GFK: see Decision 7). A relation that is
     already loaded (`select_related`, a previous `afetch`) costs no query.
     *Amended 2026-12-01 (#15, PR #91): except for a descriptor subclass that overrides a ported
     method and a base manager that selects for update, which raise `NotImplementedError` (the mark
     above).*
     *Amended 2026-12-01 (#15, PR #95): and, for relations, except a base manager that has its own
     `prefetch_related` lookups (Decision 6); for relations and fields, except a nested load whose
     attname's class attribute is no `DeferredAttribute`; for fields, except a base manager that selects for
     update or has its own `prefetch_related` lookups, a `DeferredAttribute` subclass that overrides
     a ported method and an `ImageField` with dimension fields, which raise `NotImplementedError`
     (the marks above); and except user code that loads lazily while an instance the load builds is
     being constructed (Decisions 1 and 3's marks). The deliberate divergences of Decisions 3, 4 and
     8 (Consequences) apply.*
     *Amended 2026-12-22 (#17, PR #102): the exceptions for a base manager with its own
     `prefetch_related` lookups are gone.*
   - **Non-recursive:** one name, one level per call. **Nested attname loads** that Django runs
     before a fetcher's query (Context: a deferred FK attname, a reverse one-to-one parent's
     `to_field` value, the GFK content-type / object-id attnames, the parent-link attname of
     `_check_parent_chain`) are run first, in Django's order, with the call's `mode`, each as the
     deferred-field load of Decision 4; so `afetch(book, "author")` on a book whose `author_id` is
     deferred makes Django's two loads.
     *Amended 2026-12-01 (#15, PR #95): the mechanism. The pure pre-checks return a `LoadAttname`
     marker where Django's `getattr` would load (the forward pre-checks for the requester's local
     attnames; the reverse one-path before its core, for the parent's `to_field` value; the many-path,
     after the preparation loop (`_django.prefetch.prepare_objects`) set `{}` on the missing peers,
     for the first of them, in order, whose key is deferred; `_check_parent_chain` for a deferred link
     attname); `afetch` loads that field on that instance with the call's `mode` and runs `__get__`
     again from its start. When that nested load was the requester's own key load and the
     write-back of its last statement (`refresh_from_db`'s, a parent-chain link load's included)
     covered the relation's field (its loop processed the field: not concrete, or its attname not in
     `get_deferred_fields()` of `refresh_from_db`'s instance), the relation cache entry that
     write-back left (the object a `select_related` base manager or a `post_init` handler cached on
     `refresh_from_db`'s instance) is first taken off the instance with nothing awaited in between,
     so the following passes miss, as Django's `__get__`, which read the cache once before the key,
     ignores it; Django's second statement runs and its object is cached (a one-to-one gets the
     requester in its reverse cache). A write-back that did not cover the field (a parent-chain
     link's, for the key the chain then answers) left the relation cache as it found it: nothing is
     taken off, and a relation another task cached during that statement is answered by the
     pre-checks without the relation's statement (Decision 8). A covering write-back (a non-concrete
     relation, which Django's loop always processes) replaces or clears what another task assigned
     during its statement, as `refresh_from_db` would (Decision 8's exception for the write-back,
     below), so the relation is loaded again; when that assignment also wrote the key with another
     value than the link's (None for an unsaved object), the next pass keeps that key (Decision 8)
     and answers it as `__get__` does for it (for None: None for a nullable relation,
     `RelatedObjectDoesNotExist` otherwise, after one statement; for another pk, the relation's
     statement for that pk), where Django, whose `__get__` read the key's absence before the link
     load, stores the link's value that `_check_parent_chain` returns over it and loads that relation
     (two statements). When the call ends with an exception (no row, a refusal,
     cancellation) while the relation is still uncached and the key unchanged, the copy is put back,
     as an interrupted Django access leaves it; an `Exception` the restore itself raises becomes a
     note on the original exception, which is re-raised unchanged (a cancellation and
     `GeneratorExit` included), as `run_scopeless_core` treats `close()`; a `BaseException` that is
     no `Exception` (`KeyboardInterrupt`) raised by the restore propagates instead, chained to the
     original, as `run_scopeless_core` lets one from `close()` propagate. `Fetcher.key` never loads: it returns a `DEFERRED` sentinel while a key
     attname is deferred. Termination: the nested call returns only with the attname loaded (it raises
     otherwise) and nothing is awaited between its return and the next pass, so each pass that loads
     makes the next read it loaded; a relation's nested load is a field load, and a field's only
     nested read is a non-pk link attname, so the depth is at most two. Two recorded divergences of the
     re-run: the descriptor's `is_cached` (an override is called as it is) runs again on each pass, and
     on the many-path Django calls `get_queryset(instance=instances[0])` (user manager code) before
     the nested load, asyncopation after it; the statements and their order are Django's.*
3. **Modes of loaded objects.** Every model instance `afetch` loads for the caller is
   `FETCH_RAISE_PEERS`, whatever the parent's mode (ADR-0006 Decision 4: the engine never hands out
   instances that lazy-load synchronously). For parents in `FETCH_RAISE_PEERS` this is exactly
   Django's propagation; for a parent loaded by the sync ORM in `FETCH_ONE` / `FETCH_PEERS` it is a
   deliberate divergence. The objects one many-path query loads are peers of each other (a GFK load:
   one list per content type), so the next `afetch` on them batches too. **One exception:** the
   `ContentType` rows of Decision 7 are loaded in Django's default `FETCH_ONE`, as `get_for_id` /
   `get_for_model` load them, because they go into a process-global cache that sync Django code reads
   (a `FETCH_RAISE_PEERS` ContentType would make `ct.permission_set.all()` and similar raise there).
   *Amended 2026-12-01 (#15, PR #95): the temporary instance of the deferred `fetch_one`
   (`refresh_from_db`'s `db_instance`) and the objects a base manager's `select_related` caches on it,
   which the write-back copies onto the caller's instance, are `FETCH_RAISE_PEERS` too once
   constructed (the `get()` clone is the engine's, `raise_on_fetch`). A `from_db()` override that
   passes `fetch_mode` on and, after `super().from_db()` returns, loads lazily from such an instance
   gets `FieldFetchBlocked`, where Django's `FETCH_ONE` queries. Code in `__init__` / `pre_init` /
   `post_init` runs before the mode is set (Decision 1's mark) and gets `SynchronousOnlyOperation`.
   The same holds for every instance `afetch` loads.*
   *Amended 2026-12-22 (#17, PR #102): every object `prefetch_related` loads through `alist()` / `aget()` /
   `afirst()` / `afetch()` is `FETCH_RAISE_PEERS` too, whatever mode the user's `Prefetch` QuerySet
   asks for, as `aq()` does with the QuerySet itself. The mode is set on each level's own QuerySet
   before its evaluation, so the objects of one level are peers of each other.*
   *Amended 2026-12-25 (#131, PR #133): what `aprefetch_related_objects()` loads is `FETCH_RAISE_PEERS` too, whatever
   the mode of the instances it is given; those keep theirs.*
4. **Deferred fields** (direction 5) are in #15: `afetch("title")` ports `DeferredAttribute.__get__`,
   `fetch_one` (the `refresh_from_db(fields=[attname])` subset: queryset, `only()`, `get` shape,
   write-back loop, cache copy/clear, `_state.db`) and `fetch_many` (the flat `in_bulk` branch,
   `values_list("pk", attname)` over `pk__in` batches). The batch size is a runner answer: the core
   yields `BatchSize(alias, fields, count)` for the `db` of the `values_list` QuerySet (Django's
   `connections[qs.db]`: `using(instances[0]._state.db)`, the router when that is `None`), and
   the runner answers it after `ensure_driver(alias)` with `bulk_batch_size` of that alias's
   compile-only wrapper `ops`, read through a `_django` accessor (the precedent is
   `_django.query.supports_select_for_update_with_limit(wrapper)`). The core never sees a wrapper
   (ADR-0007 Decision 1) and Django's `connections` stays untouched (guard A102); `bulk_batch_size`
   reads only settings (PostgreSQL `max_query_params`) or a class attribute (MySQL / MariaDB). A user
   override of `refresh_from_db` (Django's documented `FETCH_ONE` hook) is not called; that is a
   recorded divergence.
   *Clarified 2026-12-25 by [ADR-0019](0019-async-model.md) (#120, PR #125): this is about `afetch()`. The full `refresh_from_db()` is
   `arefresh_from_db(obj)`, which refuses a model that overrides it.*
   *Amended 2026-12-01 (#15, PR #95): the request is `BatchSize(qs.db, (field.model._meta.pk,),
   len(id_list))`, sent once per `fetch_many` and only when an instance needs the field (duplicates
   in the id list counted, as `in_bulk` keeps them), then one `Evaluate` per batch, sequentially; the
   values are assigned after the last batch. The prefetched-objects early return of `refresh_from_db`
   (Context) runs no query and counts as done, so `__get__` raises `DoesNotExist` as Django's does.
   A `refresh_from_db` override is not refused, unlike the descriptor overrides of Decision 2's mark:
   Django's many-path never calls it either (so `AFETCH_PEERS` over live peers is exact), and it is
   commonly overridden for full refreshes (clearing caches), which a refusal would break for every
   `AFETCH_ONE` field load.*
5. **Reuse vs port** (ADR-0007 Decisions 4 and 5). Django's pure callables listed in the Context
   are called; everything listed as "must be ported" is ported structure-preserving with
   `# Ported from django/<module>.py::<name> @ 6.1.3` headers, split at the I/O seam: the pure
   halves in `asyncopation/_django/` (`fetch.py` for the fetchers, `prefetch.py` for the
   `prefetch_related_objects` / `prefetch_one_level` / `get_prefetch_querysets` halves,
   `contenttypes.py` for the ContentType cache, imported lazily as in Decision 2), the generators
   that yield requests in `asyncopation/fetch/` (one per fetcher kind) and `asyncopation/engine/`
   (the single-level prefetch core, Decision 6). `FetchPeers.fetch`'s dispatch is ported into
   `afetch` (it cannot call `FetchMode.fetch`, which calls the sync fetchers).
   *Clarified 2026-11-30 by [ADR-0012](0012-content-type-cache-priming.md) (#18, PR #83): `_django/contenttypes.py`
   exists (the natural-key plan and the cache fill of `aprime_content_types()`); #15 adds the by-id
   plan next to them and may move `aprime_content_types` onto `run_scopeless_core`.*
   *Amended 2026-12-01 (#15, PR #95): the deferred-field fetcher's pure halves
   (`DeferredAttribute.__get__` split around `fetch()`, `_check_parent_chain`, the `refresh_from_db`
   subset and the flat `in_bulk` branch, with Decision 8's re-checks) live in `_django/deferred.py`,
   its cores in `fetch/field.py`; `_django/fetch.py` carries `LoadAttname`, `Kind.FIELD` and
   `deferred_read` (the port of `get_instance_value_for_fields`' choice of the attname it reads);
   `_django/prefetch.py` exposes the preparation loop as `prepare_objects`.*
   *Amended 2026-12-22 (#15, PR #103): the whole of `in_bulk` is ported in `_django/in_bulk.py` for
   `ain_bulk()`, and `fetch_many` uses it with `engine.cores.in_bulk_core`; its requests and
   Decision 8's re-checks are unchanged.*
   *Amended 2026-12-22 (#15, PR #100): the GFK fetcher's pure halves live in `_django/generic.py`, the
   by-id and by-model lookups of Decision 7 in `_django/contenttypes.py` (`by_id`, `for_model`,
   `store`; a cache miss is a `LoadContentType`), the ContentType cores in `engine/content_types.py`
   (the prefetch core and `fetch` both need them) and its two fetcher cores in `fetch/generic.py`.*
   *Amended 2026-12-22 (#17, PR #102): `_django/prefetch.py` holds the pure halves of every relation's
   `get_prefetch_querysets`, `engine/prefetch.py` the generators, and `engine/deferred.py` the cores that load
   deferred attnames of several instances (`fetch_many_core`, moved from `fetch/field.py`, which
   still exports it, and `load_keys_core`), because the prefetch needs them below `fetch`.*
   - **Where user code runs.** (*Amended 2026-12-26 (#147, PR #150): and an `Await` for the declared `aget()` or `ain_bulk()` of
     the base manager's QuerySet class, [ADR-0023](0023-declared-async-overrides.md) Decision 11.*) The `afetch` cores yield only `Evaluate` and `BatchSize` (ADR-0007
     Decision 1 amendment) and are driven by `engine.runner.run_scopeless_core(core)`, which takes
     no alias and runs their synchronous stretches, and the `close()` of a failed or cancelled run
     (with the existing note rules), **outside** `compile_scope`; it rejects a `Compile`, `Execute`
     or `Convert` request with `TypeError` (a programming error), so a core extended later, such as
     #17's, cannot mix the two modes unnoticed. These stretches build QuerySets through user
     managers (`_base_manager`) and routers (`queryset.db`) and run model `__init__` / `pre_init` /
     `post_init` (the MTI parent built from its child), descriptor `__set__` (the deferred
     write-back) and `pk.to_python` (the GFK match check), which must see Django's real connection
     registry (ADR-0008 Decision 2). Each `Evaluate` compiles inside its own scope, as `alist()`
     does. The no-query paths (cache hits, the null-value short-circuit, the MTI parent built from
     loaded columns) are answered by `afetch` before any core starts.
     *Amended 2026-12-22 (#17, PR #102): the prefetch core also yields `InScope(alias, call)` (ADR-0007
     Decision 1's mark) for the three places where Django's prefetch reads the connection: the
     ordering `_filter_prefetch_queryset` compiles for a sliced QuerySet, the quoted columns and the
     instances' match values of a many-to-many, and the loaded objects' ones. What runs there is
     Django's code and the ordering's and fields' own methods, which compile the same way in an
     evaluation. Related managers and routers stay outside. A reverse foreign key's manager reads one
     feature flag of `connections[alias]` while it builds a QuerySet, without I/O, as any use of
     `author.books` does.*
6. **Single-level prefetch core in #15** (direction 2). The many-path of the three relation fetchers
   is Django's `prefetch_related_objects(missing, name)` for one plain lookup; #15 ports exactly that
   path (the `_prefetched_objects_cache = {}` side effect and the second `is_cached` filter
   included) plus `prefetch_one_level` for `single=True` and the three `get_prefetch_querysets`
   split before their evaluation. It lives in `asyncopation/engine/prefetch_level.py`: eager loading
   (`prefetch`, #17) and lazy loading (`fetch`, #15) share it, and keeping it in `engine` lets
   `prefetch` extend it (nested lookups, `Prefetch` objects, `to_attr`, reverse FK, M2M,
   `GenericRelation`) without depending on `fetch`. The multi-level `prefetch_related_objects` driver
   stays #17's, in `prefetch`. A `_base_manager` whose QuerySet has its own `prefetch_related`
   lookups raises `NotImplementedError` until #17, as `alist()` does today.
   *Amended 2026-12-01 (#15, PR #91): the core also raises `NotImplementedError` before any I/O for
   a prefetcher whose class overrides a ported method (`_django.fetch.refuse_overrides`) and for a
   `_base_manager` QuerySet that selects for update (Decision 2's mark); #17's eager prefetch
   inherits both refusals unless it amends them.*
   *Amended 2026-12-01 (#15, PR #95): the preparation loop is shared (`prepare_objects`): `afetch`
   runs it before a missing peer's nested key load, where Django's prefetch has run it. The core's
   refusal of instances whose key attname is deferred stays as a backstop `afetch` cannot reach
   (it loads every such key first, and nothing is awaited between its last check and
   `prepare_level`); both read the key with the same rule, `deferred_read`
   (`get_instance_value_for_fields`' attname choice: an MTI parent's pk is read as `instance.pk`, the
   loaded parent link, so a child whose inherited `id` is deferred is neither loaded nor refused,
   and the filter reads `id` through the parent chain without a query, as in Django); #17 decides
   the refusal for the eager prefetch.*
   *Amended 2026-12-22 (#15, PR #100): a GFK's level has one QuerySet per content type, so
   `prepare_level` answers it as a `GenericLevel` (the instances, their keys, one group per content
   type in order of first appearance). The core yields the `Evaluate`s of Decision 7 for it, then
   assigns it as any other level. `get_prefetch_querysets`' `querysets` branch (`GenericPrefetch`) is
   #17's. For a GFK the refusal of a base manager that selects for update, or has its own
   `prefetch_related` lookups, comes before that content type's target query, not before any I/O
   (Decision 2's mark).*
   *Amended 2026-12-22 (#17, PR #102): the core is the whole of `prefetch_related_objects`,
   `engine.prefetch.prefetch_core(instances, *lookups, mode=None, refuse_select_for_update=False)`: string lookups, `Prefetch` and
   `GenericPrefetch`, `to_attr`, nested lookups, reverse foreign keys, many-to-many both ways,
   `GenericRelation`, and the lookups the related QuerySets add. A `_base_manager` with its own
   `prefetch_related` lookups is no longer refused: the "until #17" above has ended (Decision 2's
   mark).*
   *Amended 2026-12-25 (#131, PR #133): `asyncopation.aprefetch_related_objects(instances, *lookups)` (`fetch.related`) runs the core
   for instances the caller has, from `aq()` or from Django's own ORM. What it loads is always `FETCH_RAISE_PEERS` (Decision 3), as for
   `afetch()`: Django copies the mode of the first instance for a single-valued relation, which for rows of the sync ORM would leave
   objects that query implicitly on the event loop. A QuerySet that selects for update is treated as in `prefetch_related`, not
   refused as in `afetch()`. After an error or a cancellation the finished levels stay on the caller's instances, and a second
   call goes on from there.*
   - *Refused with `SyncEvaluationError`, before any I/O: a QuerySet or `RawQuerySet` whose reading would run a query (no
     rows yet, or `prefetch_related` lookups still pending), and an `aq()` QuerySet, evaluated or not. Django evaluates it.*
   - *What Django reads of the instances on the way of a lookup without loading it, it reads in their own mode, and so does the
     core: user code (a property, a `to_attr` that names a relation), and a generic foreign key whose cached target no longer
     matches its key or whose key attname is deferred. That raises `FieldFetchBlocked` for instances of `aq()`, and
     `SynchronousOnlyOperation` for those of the sync ORM in `FETCH_ONE` (with `DJANGO_ALLOW_ASYNC_UNSAFE`: a blocking query, Decision 1's
     mark), where Django queries. On the last level of a lookup the core does not read the relation at all, so there a
     stale target stays, which Django's read replaces.*
   - *The lookups a level's QuerySet has of its own run where Django runs them. A foreign key, a
     many-to-many and a `GenericRelation` hand them to the caller's run (`prefetch_one_level` returns
     them). A reverse foreign key and a one-to-one (both ways) run them inside the level's evaluation,
     before the back pointers are set, because Django's `get_prefetch_querysets` iterates the QuerySet
     to set those: a lookup back to the parent loads an object of its own, and a caller's lookup on
     the same path is not "already seen". They are then handed to the caller's run too, as in Django,
     where they find their objects loaded unless a one-to-one's back pointer replaced one.*
   - *The driver stays in `engine` (`engine/prefetch.py`), not in a `prefetch` layer above `fetch`:
     `evaluate_list` runs it for the lookups of the QuerySet it evaluates, so `alist()`, `aget()`,
     `afirst()` and every `Evaluate` request prefetch, and `afetch()`'s many-path runs it for one
     relation. The empty package `asyncopation.prefetch` and its layer are removed.*
   - *Where Django loads something implicitly, instance by instance, the core loads it first, once
     for the level: the deferred attnames the keys are read from (of the instances, of the loaded
     objects, and of a concrete field on the way to a deeper level), and the ContentTypes a generic
     relation's managers look up. The rows and the errors are Django's (a vanished row raises its
     `DoesNotExist`); the statements are one per attname and alias (one per batch) where Django's default
     `FETCH_ONE` runs one per instance. This decides the refusal the PR #95 mark left to #17.*
   - *A concrete field named as the last part of a lookup raises Django's `ValueError` without being
     loaded. On the last level of a lookup whose relation every instance has already, Django reads
     that relation of every instance and drops the result; the core stops there.*
   - *Refused with `NotImplementedError` before that level's query: a prefetcher Django does not
     define (an object with its own `get_prefetch_querysets`) and a descriptor subclass that overrides
     what the port replaces (for a many-valued relation: `__get__` or `related_manager_cls`), because
     their code may run queries the core cannot see. A level's QuerySet that selects for update is
     refused only for the relation `afetch()` was asked for (Decision 2); `prefetch_related` evaluates
     it as `alist()` evaluates any such QuerySet. The load of a deferred key keeps every refusal of a
     field load (Decision 2: a base manager that selects for update, a `DeferredAttribute` subclass
     that overrides a ported method, a class attribute that is no `DeferredAttribute`), in `alist()`
     too.* *Amended 2026-12-26 (#147, PR #150): and a base manager whose QuerySet class has its own `get()` or a declared
     `aget()`, because one query stands for many `get()`s there ([ADR-0023](0023-declared-async-overrides.md) Decision 11).*
7. **GFK content types.** Every `get_content_type` call of the ported GFK code is preceded by an
   async load of what it would query on a cache miss, issued at the point and in the order Django
   issues that query, so the statement count and order match Django's on a cold cache too:
   - `get_for_id` (fetch_one; fetch_many per content type, interleaved with the target queries):
     one `Evaluate` of `ContentType` by `pk` on the alias Django uses (the instance's `_state.db`,
     the router's default for ContentType otherwise), then `_add_to_cache(alias, ct)`; a missing id
     raises `ContentType.DoesNotExist`, as `get_for_id` does.
   - `get_for_model` (the match check of an already cached object, on `rel_obj._state.db`, which
     Django uses whatever `using` is passed): one `Evaluate` by `(app_label, model)` of the concrete
     model when `for_concrete_model`. A missing row raises `ContentType.DoesNotExist`: Django's
     `get_or_create` would write it, and writes arrive in Phase 5 (a recorded divergence).
   - After a load, `afetch` makes sure `_cache[target._state.db]` holds the `(app_label, model)` key
     of every loaded target's model, loading it from that alias when it differs from the
     ContentType alias, so the next plain read of the GFK (whose match check uses the target's
     alias) runs no query. Django runs that statement at the read instead, so it is counted as a
     recorded difference of the multi-database case only.
   - The target QuerySets use Django's aliases: the instance's `_state.db` for `fetch_one`, the
     hint-less router for `fetch_many`.
   - A plain read of a loaded GFK still queries when the cache was cleared afterwards
     (`clear_cache()`, `post_migrate`); in an async context that read raises
     `SynchronousOnlyOperation` (Django's `async_unsafe`), it never blocks the loop. This is a
     documented limit of Django's `__get__`, not a thread hop of ours.
   *Amended 2026-12-22 (#15, PR #100): details of these loads.*
   - *The types of the loaded targets are cached before the assignment, so a cancellation during
     that statement leaves every relation unassigned. If no row exists for a target's model on the
     target's alias, the load succeeds and caches no type: the relation is loaded, and the next plain
     read meets the miss as Django's would (`get_or_create`; `SynchronousOnlyOperation` in an async
     context). Of the two by-model lookups, only the match check of an already cached object
     raises `ContentType.DoesNotExist`; a missing id raises it as above.*
   - *Amended 2026-12-22 (#17, PR #102): `prefetch_related` adds two by-model lookups, the type of the
     instances of a `GenericRelation` and the type of each `GenericPrefetch` QuerySet's model. A
     missing row raises `ContentType.DoesNotExist` there too, where Django's `get_or_create` writes
     it.*
   - *Amended 2026-12-25 (#131, PR #133): and a third: before a lookup descends through a generic foreign key that is cached
     already, the type of each cached target, which Django's `__get__` looks up for its match check. A missing row raises
     `ContentType.DoesNotExist`, as in `afetch()`'s match check.*
   - *With one database, caching the targets' types costs no statement of its own unless the cache
     was cleared meanwhile or the key names a proxy model while `for_concrete_model` is true
     (Django's `__set__` stores the concrete model's type, so such a key was written by hand or
     before the model became a proxy): the match check looks the concrete model up, which the by-id
     load did not cache. Such a key never matches its target, so each Django read calls `fetch()`
     again: `fetch_one` loads the target again, `fetch_many` skips the cached object and returns it.
     After `afetch()`, which returns the target, a plain read raises `FieldFetchBlocked` on an
     instance in a raising mode; on a sync-loaded one it does what its own mode does.*
   - *A ContentType another task cached during the statement is kept and used, never replaced:
     Django code may already hold it. A row found by model is cached under the key looked up too: a
     case-insensitive collation can answer with a row spelled differently, which would otherwise
     miss again on every pass of `afetch`'s loop.*
   - *The many-path looks a type up by id twice, as Django does: on the alias of the group's last
     instance for the query, and on each instance's own alias (`gfk_key`) for the match. The second
     is a statement only when that alias does not hold the type by then: the peers come from
     different aliases, an instance has a content type but no object id (it is in no group, so no
     target query loaded its type), or the cache was cleared meanwhile.*
8. **Evaluation and connection ownership** (ADR-0007, ADR-0001). The cores yield
   **`Evaluate(queryset)`**, served by `engine.evaluate.evaluate_list` on the queryset's own alias
   (resolved once per request with `queryset.db`), because one `afetch` may touch several aliases
   (GFK), and answered by the materialized result (instances, or the rows of a `values_list()`
   QuerySet); `alist` keeps calling `evaluate_list` directly. This moves `Evaluate` from Phase 4 to
   Phase 3 (ADR-0007 Decision 1 amendment).
   *Amended 2026-12-22 (#17, PR #102): an evaluation publishes its rows in the QuerySet's result cache
   only once its `prefetch_related` lookups are loaded, where Django fills the cache first
   (`_fetch_all`): another task must not see rows half prefetched. After a failed or cancelled
   prefetch the QuerySet is unevaluated and the next `alist()` starts again; after a failed one in
   Django the cache is filled and only the prefetch is run again. A QuerySet whose cache is filled
   but whose lookups have not run gets them run by `alist()`, as by `_fetch_all`. When another task
   filled the relation of some instances during a level's await, the next level descends to what the
   instances hold, not to the objects this run loaded for them and drops: `alist()` returns only
   once every level of the rows it answers is loaded.*
   - Every statement runs on `current_executor(alias)`: borrowed per statement outside
     `async_atomic` (an `afetch` does not pin across its statements, as Django's autocommit does
     not), the pinned connection inside, so an `afetch` from a non-owner task inside a transaction
     raises `ConcurrentQueryError` like any query.
   - The statements of one `afetch` run in Django's order, sequentially (no `Batch`; ADR-0007
     Decision 2 is unchanged).
   - **Assignment re-checks.** Relation caches and field values are assigned after the level's last
     statement, as in `prefetch_one_level`; because other tasks run during the awaits, an instance
     whose relation became cached or whose attname appeared in `__dict__` meanwhile (a sibling
     task's `book.author = x`, a concurrent `afetch`) is skipped, never overwritten. This re-check is
     a deliberate async divergence from `prefetch_one_level` / `fetch_many`, which cannot observe one.
     *Amended 2026-11-30 (#15, PR #86): an instance whose key changed during the awaits is skipped
     too and left uncached: the key the level's QuerySet was built from (`instance_attr(obj)` of
     `get_prefetch_querysets`, recorded then) is compared with the key at assignment, and when they
     differ (a sibling task's `book.author_id = x`, which caches nothing) the instance is not
     assigned: the rows were fetched for the old keys, so the new key's object is among them only
     when a peer had that key, and the assignment, which reads the key at assignment as Django's
     loop does, would otherwise cache `None` for a related row that may exist; the core leaves the
     instance uncached in both cases, so a later load fetches the current key. This is the
     single-level core's behaviour and does not narrow Decision 2's Result for the instance
     `afetch` is called on: how `afetch` meets it when the core skipped that instance is decided
     with `afetch` in a later #15 PR, which amends Decision 2 if it diverges.*
     *Amended 2026-12-01 (#15, PR #91): when the key of the instance `afetch` was called on changed
     during the await (the load then left it uncached, or another task cached a relation for the new
     key, which the pre-checks then serve, null check included), `afetch` runs the ported `__get__`
     again with the call's `mode` (pre-checks, then Decision 2's dispatch over the live peers still
     missing) and repeats this while the key keeps changing during its awaits; the result is what
     `obj.<name>` returns or raises at that point under the matching Django mode, so Decision 2's
     Result is unchanged. A repetition happens only after another task, during an await of the call,
     changed the key (the key read right after the iteration's pre-checks differs from the key after
     its load) or, on the one-path, cached the relation (the core did not assign); only the first
     loads again, the second is answered by the pre-checks without a query, so the loop never
     repeats without an await and a cancellation ends it; an instance that is still uncached with an
     unchanged key (only reachable when it is missing from its own peers list) gets the `KeyError`
     Django's `get_cached_value` raises after `fetch()`. The one-path (`fetch_one`) re-checks the
     same way: a relation cached meanwhile is kept, a changed key leaves the instance uncached, and
     the core reports whether it assigned; when it did not (another task cached the relation, key
     unchanged), `afetch` reads it through the pre-checks of a new iteration (null check included,
     no query) instead of the post-fetch read, which answers only for a relation the call's own load
     cached (Django 6.1.3's unchecked read after `fetch()` keeps its first-access `None` for the
     many-path only; *amended 2026-12-26 (PR #152): with 6.1.4 as the minimum that read has the null check too*).
     The forward one-path re-checks the no-row outcome of its `get()` (Django's
     `DoesNotExist`; `get_core` returns a sentinel for it) the same way before raising it: when the
     relation became cached or the key changed during the await, the core drops the error and leaves
     the instance as it is, so `afetch` returns the cached relation or runs `__get__` again for the
     new key, instead of raising for a key the instance no longer has; otherwise the error
     propagates, as in Django. Only that outcome is re-checked: a related model's `DoesNotExist`
     raised while the rows are materialized (user `from_db()` code), `MultipleObjectsReturned` (a
     non-unique target, which Django's checks reject), `NotImplementedError`, driver errors and
     cancellation propagate unchanged (*amended 2026-12-26 (#147, PR #150): every `DoesNotExist` of that model from a declared `aget()` is the no-row outcome, because the two cannot be told apart
     there; after the re-check the error itself is raised*). The many-path needs no re-check (the single-level prefetch
     core caches `None` for a missing row and never raises it), nor does the reverse one-path (its
     `fetch_one` catches `DoesNotExist` itself, as Django's does, before the same re-check). The
     one-path's re-check reads the relation cache that `__get__`'s pre-checks read (the field's or
     the `OneToOneRel`'s `is_cached`), not an overridable `descriptor.is_cached`, so a skipped
     assignment always leaves a relation the pre-checks answer or a changed key, and an override
     that answers True for an empty cache cannot make `afetch` repeat; the `is_cached` calls Django
     makes (the `fetch_many` filter, the prefetcher's) stay the descriptor's, as Decision 2's mark
     says, and the single-level prefetch core's re-check keeps them too (an instance such an
     override skips there gets the `KeyError` after `fetch()`, as in Django, which never prefetches
     it).*
     *Amended 2026-12-01 (#15, PR #95): the deferred field's re-checks; its key is the pk. The
     many-path records each instance's pk when it builds the id list and, at assignment, skips an
     instance whose attname appeared meanwhile (never overwritten) or whose pk changed (left
     deferred); Django's loop reads `instance.pk` at assignment, so a re-keyed peer gets the value of
     the row with its new key when that key was in the batch (a peer's key, or a duplicate) and
     otherwise stays deferred, as here. The one-path's write-back (the pk and the attname through
     `setattr`, the relation caches it copies or clears, `_state.db`) is skipped as one unit when the
     attname appeared or the pk changed during its `get()`, and its no-row `DoesNotExist` is dropped
     in the same two cases; it reports that it did not write, and `afetch` runs `__get__` again with
     the call's mode (as the relation one-path's loop does): the value written meanwhile is returned
     without a query, a changed pk loads again. Otherwise the write-back runs as one unit, as Django's
     `refresh_from_db` does, and this is an exception to the rule that what another task sets during
     the await is kept: every relation cache the write-back covers (a relation whose attname that
     refresh loaded, among them always the MTI parent link that is the child's pk, and every
     non-concrete relation) is copied from
     `refresh_from_db`'s instance or cleared, whatever another task cached or assigned there
     meanwhile. That value is lost: a parent another task built from the child's columns, or an
     object it assigned, is replaced or cleared and the relation loads again on its next access (an
     MTI parent link is rebuilt from the child's columns without a query only where Decision 2's
     one-path does so). It applies to every field one-path load, not only to a nested key
     load, and the same follows in a sequential order (`afetch(child, "place_ptr")`, then a field
     load), as in Django. When the
     requester's pk changed during the many-path, `afetch` runs `__get__` again too. A pk another
     task deferred again counts as changed: the re-check does not read it through its descriptor (a
     peer stays deferred); the requester's next `__get__` pass reads it as Django's `__get__` does
     (`_is_pk_set`), which raises Django's own error without a query. While the
     relation's query is awaited after a requester's key write-back that covered the relation's
     field, the copy is off the instance (Decision 2's mark): another `afetch` of that relation loads it itself (the first assignment
     wins, the other is answered by the pre-checks), and plain attribute access raises as for any
     uncached relation; the copy is not put back when another relation was cached, or the key
     changed or was deferred again, meanwhile. A relation another task cached during a parent-chain
     link's statement, whose write-back did not cover it, is kept and returned without the
     relation's statement. When the call that took the copy off ends with an
     exception while another call's query for the same relation is in flight, the copy is put back
     and that other call, finding the relation cached, keeps it (Decision 8) and returns it: the
     outcome of the interrupted access followed by the other one, in that order, as in Django. A peer whose key
     attname another task deferred again during the many-path's query is left uncached without its
     key being read (reading it would load it through the instance's mode).*
     *Amended 2026-12-22 (#15, PR #100): a GFK's key is the pair of its content type id and its target pk.
     Its one-path starts from two states, an empty cache or a cached object that no longer matches
     the key (Django replaces it), so "still uncached" cannot be its re-check: it assigns only when
     the cache entry is the very one the load started from and the key is unchanged. Otherwise
     `afetch` runs `__get__` again, as above. The many-path never replaces a stale object: Django's
     `fetch_many` skips a cached instance and `__get__` returns the stale object.*
   - **Cancellation.** A cancelled `afetch` leaves every relation cache and field value of the
     parents unchanged; the `_prefetched_objects_cache = {}` that Django's prepare loop sets on the
     missing peers before the first statement may remain (it is empty, as after a sync prefetch that
     found nothing). Between the attname and the relation stage of Decision 2 the attname stays
     loaded.
     *Amended 2026-12-22 (#17, PR #102): per level: when the related base manager has its own
     `prefetch_related` lookups, a foreign key's many-path has already assigned the relation when it
     runs them; a cancellation or an error there leaves the relation loaded and those lookups' level
     unassigned, as an error does in Django. A one-to-one's and a generic foreign key's many-path and
     every one-path assign nothing then: the lookups run inside the evaluation.*
     *Amended 2026-12-01 (#15, PR #95): per stage: a cancelled field load assigns nothing (a batched
     `in_bulk` assigns after its last batch, so a cancellation during a later batch leaves every
     instance deferred); the `{}` the preparation loop sets may be set before a nested key statement;
     a cancellation between the nested stage and the relation stage leaves the key loaded and the
     relation caches as that stage's write-back left them (uncached, or the object it copied from a
     `select_related` base manager, as an interrupted Django access leaves it; a write-back that did
     not cover the relation's field left it as it was).*
9. **Version pinning** (direction 6). The `django>=6.1,<6.2` pin, the ledger and the drift suite
   are enough; no per-version test matrix (this replaces the matrix sentence of plan §4.5). Because a
   patch release may still change a ported function, #15 pins each ported Django function by its AST
   (as `tests/unit/django_drift/test_mysql_source_drift.py` does for the MySQL wrapper), and the
   `django-main` canary runs them. The ledger entries and drift tests #15 adds are at least the
   following; guards A201 / A202 and arch review remain the source of truth for completeness:
   - `[[internal]]` imports: `django.db.models.fetch_modes` `FetchRaise` (subclassed);
     `django.db.models.fields.related_descriptors` `ForwardManyToOneDescriptor`,
     `ForwardOneToOneDescriptor`, `ReverseOneToOneDescriptor` and the reverse-FK / M2M descriptors
     (dispatch and the `TypeError`); `django.db.models.query_utils` `DeferredAttribute`;
     `django.contrib.contenttypes.fields` `GenericForeignKeyDescriptor`, `GenericForeignKey`,
     `ReverseGenericManyToOneDescriptor`; `django.contrib.contenttypes.models` `ContentType` (the
     module is not `[public]`); `django.db.models.query` `get_prefetcher`,
     `normalize_prefetch_lookups`. *Amended 2026-12-01 (#15, PR #91): `ManyToManyDescriptor` and
     `ReverseGenericManyToOneDescriptor` are not imported and have no `[[internal]]` entry; the
     dispatch catches them as subclasses of `ReverseManyToOneDescriptor` (Decision 9's mark below)
     (superseded by the #17 mark below).*
   - `ported = true` entries (with the `# Ported from` header, no `signatures`): `FetchPeers.fetch`
     (the dispatch), the four `__get__`s, every `fetch_one` / `fetch_many`, both forward descriptors'
     `get_object`, the three `get_prefetch_querysets` split before evaluation,
     `prefetch_related_objects` (single-level path), `prefetch_one_level`, `_traverse_ancestors`,
     `DeferredAttribute._check_parent_chain` (if ported rather than called), `Model.refresh_from_db`
     (the subset) and `QuerySet.in_bulk` (the flat branch).
   - `signatures` for every called internal: descriptor `get_queryset` `(self, *, instance)`,
     `get_prefetcher` `(instance, through_attr, to_attr)`, `GenericForeignKey.get_content_type`
     `(self, obj=None, id=None, using=None, model=None)`, `ContentTypeManager._add_to_cache`
     `(self, using, ct)`, `Model._is_pk_set` `(self, meta=None)`.
   - `[[attribute]]` additions: `ModelState.fetch_mode`, `db`, `adding`, `fields_cache`;
     `FieldCacheMixin` `get_cached_value`, `set_cached_value`, `delete_cached_value`, `cache_name`;
     `ForeignObject.get_local_related_value`, `get_foreign_related_value`,
     `get_forward_related_filter`, `get_reverse_related_filter`; `ForeignObjectRel.multiple`,
     `parent_link`; `QuerySet._add_hints`, `_disable_cloning`, `_enable_cloning`, `_hints`,
     `_iterable_class`; `Model._prefetched_objects_cache`, `_base_manager`;
     `ContentTypeManager._cache` (and `_get_opts` / `_get_from_cache` if used for cache keys);
     `Options.get_ancestor_link`; `BaseDatabaseOperations.bulk_batch_size`.
   - Behaviour pins: `FETCH_RAISE_PEERS` pickles as a reference to
     `asyncopation._django.fetch_modes.FETCH_RAISE_PEERS`; Django's source has no identity
     comparison with a `FETCH_*` singleton and reads `track_peers` only in the three iterables /
     populator above; `ContentTypeManager._cache` is `dict[alias, dict[id | (app_label, model),
     ContentType]]` and shared by `db_manager()` copies.
   *Clarified 2026-11-30 by [ADR-0012](0012-content-type-cache-priming.md) (#18, PR #83): the
   `django.contrib.contenttypes.models` `ContentType` `[[internal]]` row, the
   `ContentTypeManager` `_cache` / `_add_to_cache` / `_get_opts` `[[attribute]]` row and the
   `_cache` behaviour pins (`tests/unit/django_drift/test_contenttypes_drift.py`), and the
   `ported = true` `ContentTypeManager.get_for_models` entry with its AST pin already exist;
   #15 extends them (more `used_by`) instead of adding duplicates.*
   *Amended 2026-12-01 (#15, PR #91): when a patch release of the pinned minor changes a ported
   function's behaviour, the port is adapted to hold on both (django-porting rule 7): the variant is
   chosen once at import in the `_django` module that carries the port (from `django.__version__`,
   parsed to three integers: Django main deprecates comparing `django.VERSION` with three or more
   components), each variant is unit-tested on the locked Django, the pin holds both reviewed
   digests, and a drift test ties the installed digest to the variant the gate selected. The older
   variant and its digest go this way: `verified_against` moves to the newer patch only in the
   change that raises the `django` requirement floor to it (a maintainer decision); that change
   keeps only the newer digest in the pin set (django-porting rule 7) and removes the older variant,
   the gate and `GET_VARIANT_DIGESTS`. The first such port is `ForwardManyToOneDescriptor.__get__`
   (Django 6.1.4, Django ticket #37513, c67d872765e0 / backport 0ad3aec64111: the null check after
   the fetch), in `_django/fetch.py`. `ManyToManyDescriptor` and `ReverseGenericManyToOneDescriptor`
   are not imported: the dispatch relies on their subclassing `ReverseManyToOneDescriptor`, which a
   drift test pins (`tests/unit/django_drift/test_fetch_dispatch_drift.py`), so they have no
   `[[internal]]` entry (superseded by the #17 mark below).*
   *Amended 2026-12-26 (#105, PR #149): a second gate is for Django's next minor: `AFTER_6_1` in `_django/release.py`,
   which every port asks that differs there. `BY_RELEASE` in `tests/support/ported_drift.py` lists those functions and a
   drift test ties their installed digest to the branch in use. The 6.1 branches go when the floor is raised to that
   minor. The supported version stays 6.1.*
   *Amended 2026-12-26 (PR #152): the change the first mark describes. Django 6.1.4 fixes known vulnerabilities of 6.1.3,
   so `uv.lock` and the floor (`django>=6.1.4,<6.2`) moved to it; the 6.1.3 variant, its gate, `GET_VARIANT_DIGESTS` and
   the tie test are gone. All other pinned functions are the same in both versions. Only such unchanged functions
   keep their reviewed digests of Django main; a changed one keeps the newer digest alone, as the first mark says.*
   *Amended 2026-12-01 (#15, PR #95): the deferred fields add `ported = true` entries and AST pins
   for `DeferredAttribute.__get__`, `_check_parent_chain` (ported, which settles the "if ported" above),
   `fetch_one` and `fetch_many`, the `Model.refresh_from_db` subset, the `QuerySet.in_bulk` flat branch
   and `ForeignObject.get_instance_value_for_fields` (its attname choice, `deferred_read`; Django's own
   stays called through `get_local_related_value` / `get_foreign_related_value`). Their ASTs are the
   same on 6.1.3, stable/6.1.x (6.1.4) and main (checked 2026-12-01), so no version gate. `REUSED`
   pins `Model.get_deferred_fields`, as behaviour pins `ImageField.contribute_to_class` (it
   connects `update_dimension_fields` to `post_init` only with dimension fields) and
   `ImageField.update_dimension_fields` (it returns at once without them), and the descriptor
   methods the loads run through `getattr` / `setattr`: `FileDescriptor.__get__` and `__set__`,
   `ImageFileDescriptor.__set__` and `ForeignKeyDeferredAttribute.__set__`; and
   `FieldCacheMixin.get_cached_value`, `is_cached`, `set_cached_value` and `delete_cached_value`
   (the relation cache the pre-checks read, the write-back copies or clears, and `detach_copy` /
   `restore_copy` take off and put back). `[[attribute]]`
   additions: `Options.fields`, `related_objects`, `private_fields`, `pk_fields`;
   `FieldCacheMixin.delete_cached_value`; `Model.get_deferred_fields`, `_base_manager`;
   `ImageField.width_field`, `height_field`; `FileDescriptor.field`, `ImageFileDescriptor.field`,
   `ForeignKeyDeferredAttribute.field`. New users: the `Query` / `QuerySet` attributes the ported
   `in_bulk` reads (`selected`, `values_select`, `extra_select`, `annotation_select`, `is_sliced`,
   `_iterable_class`), `Options.get_ancestor_link` / `concrete_fields`, `Model._is_pk_set`,
   `FieldCacheMixin`'s cache methods and the `Query` / `QuerySet` entries `refresh_from_db`'s subset
   reads gain `_django/deferred.py`.*
   *Amended 2026-12-22 (#15, PR #103): `QuerySet.in_bulk` is ported whole (`_django/in_bulk.py`), and the
   attributes it reads are listed for that module instead of `_django/deferred.py`. Its AST differs
   on Django main (the `extra()` columns come from another helper there), so the canary reports it,
   with `QuerySet.contains` and `QuerySet.aiterator`, until the ports are adapted with the next
   Django minor.* *Amended 2026-12-26 (#105, PR #149): they are adapted or reviewed now, and the canary passes.*
   *Amended 2026-12-22 (#15, PR #100): the GFK adds `ported = true` entries and AST pins for
   `GenericForeignKeyDescriptor.__get__`, `fetch_one`, `fetch_many` and `get_prefetch_querysets`,
   `GenericForeignKey.get_content_type`, and `ContentTypeManager.get_for_id` and `get_for_model`.
   `get_content_type` is ported, not called, so it has no `signatures` entry. `REUSED` pins
   `ContentType.model_class`, `get_all_objects_for_this_type` and `get_object_for_this_type`, and the
   descriptor's `is_cached`. The digests are the same on 6.1.3, stable/6.1.x and main (checked
   2026-12-22): no version gate. `[[attribute]]` additions: `GenericForeignKey.ct_field`,
   `fk_field`, `for_concrete_model` and `GenericForeignKeyDescriptor.field`; the `FieldCacheMixin`,
   `Model` and `ModelState` entries gain the new modules.*
   *Amended 2026-12-22 (#17, PR #102): `ManyToManyDescriptor` and `ReverseGenericManyToOneDescriptor`
   are imported in `_django` (the second only when contenttypes is installed) and have `[[internal]]`
   entries: the prefetch tells the many-valued relations apart. `afetch()`'s dispatch still catches
   them as subclasses of `ReverseManyToOneDescriptor`, so the subclass pins stay.
   `prefetch_related_objects` and `prefetch_one_level` are ported whole; new `ported = true` entries
   and AST pins: `get_prefetch_querysets` of `RelatedManager`, `ManyRelatedManager` and
   `GenericRelatedObjectManager`. `REUSED` pins `_filter_prefetch_queryset`, those managers'
   `__init__`, `_apply_rel_filters` and `get_queryset`, `ReverseManyToOneDescriptor.__get__`,
   `Prefetch.get_current_querysets`, `QuerySet._fetch_all` and `_prefetch_related_objects`.*

## Consequences
+ Peers batching uses Django's own mechanism, so `select_related` objects, related-manager results
  and the objects `afetch` loads are batchable with no extra port.
+ `afetch` semantics are Django's `FETCH_PEERS` / `FETCH_ONE`, so the differential suite compares
  against the sync ORM directly.
+ The single-level prefetch core and `Evaluate` exist before #17, which only extends them.
  *Amended 2026-12-22 (#17, PR #102): it did; the core became the whole of `prefetch_related_objects`
  (Decision 6).*
- #15 is larger than the issue states: four fetchers, deferred fields and nested attname loads,
  the GFK content-type loads, a single-level prefetch core, `Evaluate` and `BatchSize`; and it ports
  a large surface of Django (ledger and AST pins above), which each Django minor upgrade must
  re-verify.
- Every instance `aobjects` / `aq()` loads carries one weakref in a shared list (memory and
  materialize time on the hot path). If `alist()` materialization of 1000 rows is more than 10%
  slower with `FETCH_RAISE_PEERS` than with `FETCH_RAISE` in `make bench-micro`, the decision is
  reopened (e.g. peers only on request).
  *Clarified 2026-12-25 by [ADR-0017](0017-plain-model-instances.md) (#118, PR #124): the ratio can now exceed 10%, because the rest of the
  materialization became faster, not the peers slower. The maintainer decided on 2026-12-25 to keep the peers and this
  threshold.*
- Pickled instances reference `asyncopation._django.fetch_modes`; unpickling needs asyncopation
  installed (models that declare `aobjects` already import it). Renaming the module is a breaking
  change for cached pickles.
- Deliberate divergences to document: loaded objects are always `FETCH_RAISE_PEERS` (ContentType
  rows excepted); a user `refresh_from_db` override is not called; custom relation descriptor
  subclasses with their own `__get__` are not honoured; assignment re-checks instead of overwriting
  values set during the awaits; a missing ContentType row raises instead of being created; the extra
  ContentType statement of the multi-database GFK case.
  *Amended 2026-11-30 (#15, PR #86): the assignment re-checks also leave an instance uncached
  whose key changed during the awaits (Decision 8), where Django's loop, which reads the key at
  assignment, would cache `None` for a new key the batch did not fetch (or the new key's object
  when a peer had it).*
  *Amended 2026-12-01 (#15, PR #91): custom relation descriptor subclasses that override a method
  the port replaces (`get_object`, `fetch_one`, `fetch_many`, `get_prefetch_querysets`) are refused
  with `NotImplementedError` instead of being bypassed, and so is a base manager that selects for
  update wherever a query would load through it (Decision 2's mark); Django calls the overrides, and
  runs such a query inside `atomic` (outside it, Django raises `TransactionManagementError`); and
  the forward one-path drops a `DoesNotExist` that Django's `fetch_one` would raise when the key
  changed or the relation was cached during the await (Decision 8's mark), so `afetch` runs
  `__get__` again or returns the cached relation instead.*
- A loaded GFK still queries ContentType synchronously when its cache was cleared (Django
  behaviour; in an async context it raises `SynchronousOnlyOperation`).
- *Added 2026-12-22 (#15, PR #100):* deliberate divergences of the GFK: the ContentType statement of a key
  that names a proxy model runs during `afetch()` instead of at the next read (Decision 7's mark,
  next to the multi-database one above); a subclass that overrides a ported method is refused, where
  Django calls the override; the one-path never overwrites an object another task cached during the
  await (`__get__` runs again and answers it when it matches the key); and on the many-path a later
  peer's failing ContentType lookup (`gfk_key`) assigns no peer, where Django has already assigned
  the earlier ones.
- *Added 2026-12-01 (#15, PR #95):* deliberate divergences of the deferred fields: the many-path
  re-checks the pk it recorded instead of reading it at assignment, and the one-path skips its whole
  write-back (and drops its no-row `DoesNotExist`) when the attname appeared or the pk changed during
  the await (Decision 8's mark); `__get__` always re-runs from its start after a nested load (for a
  forward relation, the cache entry left by a requester's key write-back that covered the
  relation's field is taken off first, Decision 2's mark), so an `is_cached` override runs again and `get_queryset` runs
  after the nested load on the many-path (Decision 2's mark); a `from_db()` override that passes
  `fetch_mode` on and, after `super().from_db()`, loads lazily from `refresh_from_db`'s instance
  raises `FieldFetchBlocked`
  (Decision 3's mark); an `ImageField` with dimension fields, a select-for-update base manager (whose
  `in_bulk` Django would run) and a base manager with its own `prefetch_related` lookups (which
  Django's one-path runs and its many-path ignores) are refused on both field paths, and a nested
  load whose attname's class attribute is no `DeferredAttribute` (which Django would call) is
  refused (Decision 2's mark); a
  `refresh_from_db` override is not called (Decision 4, with the reason in its mark). Not a
  divergence from Django but an exception to Decision 8's keep rule: a field one-path's write-back
  replaces or clears a relation cache another task set during its await, as `refresh_from_db`
  does; a divergence that follows from it: when that task also wrote a key the parent chain would
  answer, the call keeps that key where Django stores the link's value over it (Decision 2's
  mark).
- *Added 2026-12-22 (#17, PR #102):* deliberate divergences of `prefetch_related`: deferred keys are
  loaded in one query for the level (one per batch) instead of one per instance; the loaded objects are always
  `FETCH_RAISE_PEERS`; the result cache is filled after the prefetch instead of before it (Decision
  8's mark); an instance whose relation was cached, or whose key changed, during the await is left
  alone (Decision 8), for a many-valued relation and a `to_attr` too; a missing ContentType row
  raises for a `GenericRelation` and a `GenericPrefetch` instead of being created; a prefetcher Django does not
  define and a descriptor subclass that overrides a ported method are refused.
- *Amended 2026-12-22 (#17, PR #102): the refusals of a base manager with its own `prefetch_related`
  lookups in the PR #95 item above are lifted, on both paths.*
- *Added 2026-12-25 (#131, PR #133):* deliberate divergences of `aprefetch_related_objects()` besides those of
  `prefetch_related` above: a QuerySet that would be read synchronously is refused; what Django would load implicitly from the
  given instances on the way raises (Decision 6's mark); a missing ContentType row of a cached target raises instead of being
  created.
- *Added 2026-12-01 (#15, PR #95):* user code that runs during the construction of an instance
  `aq()`, `aobjects` or `afetch` builds (`__init__`, `pre_init` / `post_init` handlers, a `from_db()`
  override before `super().from_db()` returns) sees `FETCH_ONE`; a lazy load there raises
  `SynchronousOnlyOperation` where the sync ORM queries (Decision 1's mark).

## Validation
#15 provides (paths are the intended ones):
- unit (`tests/unit/fetch/test_mode.py`): `FETCH_RAISE_PEERS` is a `FetchRaise` with
  `track_peers`, raises `FieldFetchBlocked` with `FETCH_RAISE`'s message plus the `afetch` note,
  pickles by reference (instance and QuerySet) and survives `copy` / `deepcopy` as the singleton.
- unit: `aq()`, `aobjects`, `_wrap` re-wrapping, copies, `aget` and a querying `afirst` give
  `FETCH_RAISE_PEERS` QuerySets and instances; these replace the superseded ADR-0006 items:
  copies keep `FETCH_RAISE_PEERS`; a copied QuerySet method through `Model.aobjects` returns an
  `AsyncQuerySet` in `FETCH_RAISE_PEERS` (replaces the ADR-0009 item); `QuerySet | aq(...)`, `&` and
  `^` with a non-empty left side
  return a plain QuerySet that is in neither `FETCH_RAISE` nor `FETCH_RAISE_PEERS`; the `get_clone`
  / `first_queryset` clones are `FETCH_RAISE_PEERS`; and
  `test_an_instance_an_engine_built_clone_loads_is_fetch_raise` becomes
  `test_an_instance_an_engine_built_clone_loads_raises_on_fetch`. A `FETCH_RAISE` QuerySet passed
  to `aq()` is cloned into `FETCH_RAISE_PEERS`, and so is a Manager's fresh QuerySet that is already
  in Django's `FETCH_RAISE` or in `FETCH_RAISE_PEERS`, through `aq(manager)` and through
  `Model.aobjects` (never switched in place).
- integration: `alist()` instances share one peers list and `select_related` objects one per level;
  unloaded access raises with no statement (all four fetchers, MTI parent link, deferred parent
  field).
- differential (`tests/integration/test_afetch_differential.py`, PostgreSQL, MySQL, MariaDB):
  `await afetch(obj, name)` against `getattr(obj, name)` under `FETCH_PEERS` and `FETCH_ONE` for
  forward FK, forward O2O (including the MTI parent link), reverse O2O, GFK (mixed content types,
  missing target, null content type; cold and warm ContentType cache) and deferred fields
  (including a deferred FK attname, a deferred reverse one-to-one `to_field` value and deferred GFK
  attnames): same values and types, same exception types and messages, same cached state on every
  peer, same statements in the same order (`asyncopation.testing.assert_num_queries` vs Django's
  `CaptureQueriesContext`). The dangling-FK `fetch_many` case needs a harness model with
  `db_constraint=False` (a `catalog` migration, `EXPECTED_COUNTS` and the strategies updated per the
  `docs-sync` rule). *Amended 2026-12-01 (#15, PR #91): until
  `asyncopation.testing.assert_num_queries` lands (#9, PR #79), statements are compared by SQL and
  parameters through `asyncopation.observe()` and Django's `execute_wrapper`; #79 adds the
  `assert_num_queries` / `CaptureQueriesContext` comparison. The `FETCH_ONE` side is
  `FETCH_ONE_TRACKING`, a `FetchOne` that also tracks peers (see the PR #91 Validation item below).*
  *Amended 2026-12-01 (#9, PR #79): added: every case also compares the query counts per alias of
  the read, `asyncopation.testing.capture_queries` (what `assert_num_queries` counts) against
  Django's `CaptureQueriesContext`, which also see what `execute_wrapper` does not (a BEGIN, a query
  on another alias); the SQL and parameters stay compared, and Django's count is pinned per case
  (one query, or none for a relation answered without one).*
- differential (sync runner): the single-level prefetch core and the fetch cores driven by
  `tests/support/sync_runner.run_core_sync` (which learns `Evaluate` and `BatchSize`) and by the
  async runner both match Django (`tests/support/core_trio.py`), as ADR-0007's Validation requires
  for every prefetch-level core. *Amended 2026-12-01 (#15, PR #91): the fetch cores' three-way
  differential is `tests/support/fetch_trio.py`
  (`tests/integration/test_fetch_cores_differential.py`), the prefetch core's
  `tests/support/prefetch_trio.py`.* *Amended 2026-12-01 (#9, PR #79): each side of these
  three-way differentials (and of `core_trio.py`'s) is also compared by its query counts per
  alias: Django's `CaptureQueriesContext` for Django's method and the sync runner,
  `capture_queries` for the async runner (what reached the driver, not the requests the core
  made).*
- unit: an already loaded relation or field costs no statement; reverse FK / M2M / `GenericRelation`
  names raise `TypeError` mentioning `aq()`; an unknown name raises `AttributeError`; a bad `mode`
  raises `TypeError`; `AsyncFetch.attach` adds the bound method to a model that cannot declare it.
- unit (recording driver): the cores yield the expected requests in Django's order; `Evaluate` is
  served on `queryset.db` when that differs from any other alias of the call; a cancellation before
  the last `Evaluate` leaves every relation cache and field value unchanged *(amended 2026-12-22 (#17, PR #102):
  of the level being loaded, Decision 8's mark)*; `run_scopeless_core`
  rejects a `Compile`, `Execute` or `Convert` request with `TypeError` and runs the core's `close()`
  outside `compile_scope`; a value assigned by
  another task during the await is kept *(amended 2026-12-01 (#15, PR #95): the loaded value or
  field and the relation the load would assign; a relation cache that a field one-path's
  write-back covers is replaced or cleared, Decision 8's exception for the write-back)*; the ContentType loads fill `_cache` so the ported GFK
  code runs no further query; the core's stretches run outside `compile_scope` (user `__init__` /
  `__set__` see Django's connection registry).
- unit (recording driver; *added 2026-11-30 (#15, PR #86)*): an instance whose key another task
  changed during the await (`book.author_id = x`, nothing cached) is left uncached by the
  single-level prefetch core while the other instances are assigned
  (`tests/unit/engine/test_prefetch_level.py::test_a_book_whose_key_changed_during_the_await_is_left_uncached`).
- integration: `afetch` of a GFK after `ContentType.objects.clear_cache()` opens no sync connection
  (`tests/support/connect_counter.py`) and leaves the target's `(app_label, model)` cached on its
  alias; the ContentType rows it cached are `FETCH_ONE`.
- integration: an `afetch` inside `async_atomic` runs on the pinned connection; one from a gathered
  child raises `ConcurrentQueryError`.
- subprocess: with `django.contrib.contenttypes` absent from `INSTALLED_APPS`, `asyncopation.fetch`
  imports and `afetch` of a forward FK works.
- drift (`tests/unit/django_drift`): the ledger entries above, the AST pins of every ported
  function and the behaviour pins of Decision 9.
- e2e: an `afetch` N+1 scenario through the harness site (all three variants, `/sync`, `/core`,
  `/aopt`, per the `docs-sync` rule), next to #16's benchmark.
- bench (`make bench-micro`): `alist()` materialization with `FETCH_RAISE_PEERS` vs `FETCH_RAISE`
  (the 10% threshold of Consequences), and the N+1 scenario of plan §5.2 (`afetch` peers vs
  per-instance loads).
- *Added 2026-12-01 (#15, PR #91):* unit (recording driver, `tests/unit/fetch/test_afetch.py`): an
  instance re-keyed during the await is loaded again for its new key on the call's path, one
  re-keyed twice is loaded three times, and one missing from its own peers list raises `KeyError`
  after one statement (no loop); the one-path keeps a relation another task cached during the await.
- *Added 2026-12-01 (#15, PR #91):* unit (recording driver, `tests/unit/fetch/test_afetch.py`): a
  descriptor subclass that overrides a ported method and a base manager that selects for update
  raise `NotImplementedError` with no statement under `AFETCH_ONE` and `AFETCH_PEERS` (the one-path
  and the single-level prefetch core); a subclass that overrides only `__get__` is loaded with the
  ported logic; an MTI parent that `AFETCH_ONE` builds from the child's columns is not refused (no
  query), while `AFETCH_PEERS` over live peers, which queries it, is.
- *Added 2026-12-01 (#15, PR #91):* unit (recording driver, `tests/unit/fetch/test_afetch.py`):
  under `AFETCH_ONE` and under `AFETCH_PEERS` with one live peer, a forward relation whose `get()`
  finds no row while another task changes the key during the await is loaded again for the new key
  (two statements: the new key's object is returned, or its `DoesNotExist` raised); one whose
  relation another task cached during that await, with the key unchanged or with another key,
  returns the cached object after one statement; one whose key and relation did not change raises
  the related model's `DoesNotExist` after one statement; a `MultipleObjectsReturned` with a changed
  key propagates, and so does a related model's `DoesNotExist` that `from_db()` raises for an
  existing row; a `None` another task caches on the non-null relation during the one-path (key
  unchanged, row or no row) raises `RelatedObjectDoesNotExist` after one statement, on Django 6.1.3
  as on 6.1.4; a forward descriptor whose overridden `is_cached` answers True for an empty cache
  gets Django's `DoesNotExist`, and a reverse one-to-one descriptor with such an override gets
  `RelatedObjectDoesNotExist`, each after one statement (the re-check reads the relation cache the
  pre-checks read).
- *Added 2026-12-01 (#15, PR #91):* unit (`tests/unit/fetch/test_get_variants.py`): both variants of
  the ported `ForwardManyToOneDescriptor.__get__` on the locked Django and the version parsing of
  the gate; drift (`tests/unit/django_drift/test_fetch_dispatch_drift.py`): the installed digest is
  the selected variant's, and the descriptor subclassing the dispatch relies on.
  *Amended 2026-12-26 (PR #152): one variant is left (`tests/unit/fetch/test_forward_after_fetch.py`); the version parsing
  is tested in `tests/unit/django_drift/test_release.py`.*
- *Added 2026-12-01 (#15, PR #91):* until `asyncopation.testing.assert_num_queries` lands (#9, PR
  #79), the differential compares the statements' SQL and parameters through
  `asyncopation.observe()` and Django's `execute_wrapper`. *Amended 2026-12-01 (#9, PR #79): it
  landed, and the differential also compares the query counts (the differential item above); the
  SQL and parameter comparison stays.* Independently of #79, `AFETCH_ONE` is
  compared with Django's `FETCH_ONE` dispatch in `FETCH_ONE_TRACKING`, a `FetchOne` that also tracks
  peers (`tests/support/afetch_differential.py`), so the peers lists of the loaded objects compare
  too; `test_fetch_one_tracking_matches_fetch_one` shows its loads and statements equal to
  `FETCH_ONE`'s (peers lists aside).
- *Added 2026-12-01 (#15, PR #95):* differential (`tests/integration/test_afetch_differential.py`,
  PostgreSQL, MySQL, MariaDB, `FETCH_PEERS` and `FETCH_ONE_TRACKING`): the deferred-field cases of
  the differential item above except the GFK attnames (PR 5): a plain field, an FK attname (with its
  relation cached, which the load clears), a loaded field and the MTI parent chain (no statement), an
  unsaved instance, an inherited MTI field (the parent's table on the many-path), a composite-pk
  model, the `FieldZoo` types, a vanished requester row and a vanished peer row (the pk pointed at a
  missing row before the read); nested loads: a deferred FK attname then the relation (two
  statements), the same with a vanished requester and with a vanished peer (its second key load and
  its `DoesNotExist`), a key loaded on the requester only beforehand (the peers' key loads at the
  prefetch), a deferred reverse one-to-one `to_field` value (`catalog.Passport`, `to_field="email"`;
  with and without a row, and a requester after the first missing peer), a dangling deferred key,
  an inherited deferred key with a value and with a null value, an MTI child whose inherited `id` is
  deferred loading a reverse one-to-one (no key load), the `FieldZoo` nullable columns on a row of
  NULLs, and a batch size of two on both sides (three statements for six peers); an unsaved peer left
  out of the id list; a deferred FK and one-to-one key whose reload follows the relation through a
  `select_related` base manager (unmanaged models over the harness tables,
  `tests/support/selecting_models.py`), with six and with one live peer: two statements, the
  relation's own object cached and, for the one-to-one, the requester in its reverse cache; every
  case pins its statement count.
  The field cores in the three-way differential (`tests/support/fetch_trio.py`), with a batch size of
  two, a vanished requester row (one-path) and a vanished peer row (many-path).
- *Added 2026-12-01 (#15, PR #95):* unit (recording driver,
  `tests/unit/fetch/test_afetch_fields.py`): the requests of both field paths (`BatchSize` once,
  then `Evaluate`; one `Evaluate` on the one-path), a batch size smaller than the id list (duplicates
  kept) giving sequential statements, a cancellation during a later batch assigning nothing, a value
  another task writes kept on both paths, a re-keyed peer left deferred and a re-keyed requester
  loaded again, the one-path writing nothing back when the attname appeared (the cached parent link
  and `_state.db` untouched) and loading again when the pk changed while its `get()` found no row,
  the prefetched-objects early return (no statement, `DoesNotExist`, the entry deleted), the
  unsaved `AttributeError`, the parent chain with no statement and a deferred second parent link
  (one statement), `FileDescriptor` wrapping on both paths, the subclass refusals (direct and as a
  nested load, named by the key's own descriptor) with `__get__` / `__set__` overrides honoured on
  both paths, the select-for-update, prefetch-lookup and `ImageField` refusals with no statement on
  both paths *(amended 2026-12-22 (#17, PR #102): the prefetch-lookup refusal is lifted: the one-path
  runs the lookups in its `get()`, the many-path ignores them; unlike the relation refusals, this one
  had no declared end, so the maintainer's approval of this amendment names it)* (a loaded `ImageField` read without one), the one-path loading again when the pk changed
  while its `get()` found the old row (nothing written back), returning a value written while its
  `get()` found no row, copying the alias onto an instance without one, a peer re-keyed to another
  peer's pk in the batch left deferred, both paths and the `BatchSize` request on the instances'
  alias, the objects `refresh_from_db`'s instance gets from a `select_related` base manager in
  `FETCH_RAISE_PEERS`, and user `from_db()` code reading another deferred field of it getting
  `FieldFetchBlocked`, the nested loads in Django's order
  (the requester's key, a peer's key after the preparation, a vanished peer's second load and its
  `DoesNotExist`, a reverse one-to-one's `to_field` value on both paths), a requester outside its own
  peers list whose `to_field` value stays deferred (`KeyError` after one statement), a relation's
  select-for-update refusal after its nested key statement, and a cancellation between the nested
  stage and the relation stage leaving the key loaded and the relation uncached and, with a
  `select_related` base manager, the copied object put back. Added after the review: the refusals on
  both paths with two live peers checked in the given step (`ImageField` with both, only a width and
  only a height dimension field; a plain `ImageField` loaded on both paths), the field refusals'
  own messages, the nested key load's mode read from its first statement, a cancellation during
  either field path's statement and during the nested key statement (attname, alias and caches of
  every peer unchanged), an unsaved peer left out and the declaring model's table on the many-path,
  a peer whose key another task deferred again during the relation many-path's query left uncached,
  a nested load through a key descriptor that is no `DeferredAttribute` refused (named after the
  relation), a relation through a base manager with its own prefetch lookups refused with no
  statement and after the nested key statement *(amended 2026-12-22 (#17, PR #102): it is loaded, lookups
  included, see the end of this item)*, the key write-back's relation copy (`Ledger` FK,
  `Holder` one-to-one) loaded again in two statements on the one-path in both modes (the reverse
  cache holding the requester), a relation another task assigns during the key load kept (one
  statement), one cached during the relation load kept, the relation uncached while its query runs
  (plain access raises), a second `afetch` started meanwhile loading it itself with the first
  assignment winning (three statements), a key deferred again meanwhile reloaded with the relation
  (four statements, the copy not put back), the copy put back after no relation row, a refusal or a
  cancellation and not after a re-key nor over a relation another task cached meanwhile, a relation another task assigns during the many-path key load
  kept (one statement), a null copy answered without a relation query, a peer's pk deferred again
  during the field many-path left deferred and the requester's on the one-path raising once, a
  forward FK peer's key and the requester's own key deferred again during the relation many-path
  (the peer left uncached; the requester's key and relation loaded again), the refusal of a key
  descriptor that is no `DeferredAttribute` reached through a peer's key and through a reverse
  one-to-one's `to_field`; from the re-review: a key the parent chain answers (`RBoth`, the link's
  statement then the relation's), a relation another task assigns during the link's statement kept
  (saved and unsaved, one statement) and during a peers' link `in_bulk`, a non-concrete
  `ForeignObject` whose link write-back copies a `post_init` handler's object (taken off, two
  statements) and replacing what another task assigned during its statement (the relation loaded
  again for a saved assignment; for an unsaved one, the None key kept and
  `RelatedObjectDoesNotExist` raised after one statement (None for a nullable relation), Decision
  2's recorded difference; for another pk, that pk's relation statement), a link write-back that is not the last await's never
  taking off a relation cached later, a failing restore attached as a note (never replacing the error or a cancellation), the
  saved peers' count in the many-path's `BatchSize`, a parent-chain key on the many-path, two deferred
  key columns of a `ForeignObject` (three statements; an object assigned during the second column's
  statement kept), a parent another task caches during a field load cleared by its write-back
  (Decision 8's exception), a `BaseException` from the restore propagating, and the exact refusal text of a prefetching
  base manager per path (many-path: issue #17; one-path and a lone peer: Phase 4; forward and
  reverse; after the nested key statement; an MTI parent built from columns not refused; the
  `RBoth` shape has no differential case: it needs a harness model and a migration; *amended
  2026-12-22 (#17, PR #102): the refusal of a prefetching base manager stood "until #17"
  (Decision 6); the same cases now assert that its lookups run, in Django's order, forward and
  reverse, after the nested key statement, on both paths*); and the fetch mode user code sees while `refresh_from_db`'s instance or an
  `aq()` result is built (`FETCH_ONE` in `__init__`, `post_init` and a deprecated `from_db()`
  body, for a field and for a relation; `FETCH_RAISE_PEERS` after `super().from_db()`).
- *Added 2026-12-01 (#15, PR #95):* integration (`tests/integration/transaction/test_afetch_atomic.py`):
  a field `afetch` inside `async_atomic` sees the block's uncommitted update on both paths, and one
  from a gathered child raises `ConcurrentQueryError` (a relation, a relation whose key is deferred,
  a field); `tests/integration/test_afetch_construction.py`: a `post_init` handler reading a
  deferred field while `aq()` or `afetch` builds an instance raises `SynchronousOnlyOperation`;
  drift: the AST pins and ledger entries of Decision 9's mark.
- *Added 2026-12-22 (#15, PR #100):* differential (`tests/integration/test_afetch_differential.py`, PostgreSQL,
  MySQL, MariaDB, both modes): the GFK cases of the differential item above, over six comments whose
  targets have two models: warm and cold cache, a missing target, a null content type, a null object
  id (also on the only comment of its type), a missing ContentType row, a cached target, a stale one and a cached `None`, unpickled and
  sync-loaded parents, an unsaved instance, and deferred content type and object id attnames (alone,
  together, and on a peer). Every case pins its statement count, and both sides must leave the same
  ContentType cache. GFK cases also run in the two three-way differentials.
- *Added 2026-12-22 (#15, PR #100):* integration (`tests/integration/test_afetch_generic.py`): on a cold
  ContentType cache `afetch()` and the plain read after it attempt no synchronous connection, in both
  modes; the ContentType rows are `FETCH_ONE`.
- *Added 2026-12-22 (#15, PR #100):* unit (recording driver, `tests/unit/fetch/test_afetch_generic.py`): the
  request order on a cold cache, a type or a target another task caches during the await kept, a
  re-keyed instance loaded again, a stale target replaced on the one-path only when nobody changed
  it, a cancellation during the ContentType's, the target's or the target type's statement assigning
  nothing, a ContentType row spelled in another case, a target on another alias, a missing
  ContentType row (tolerated for a loaded target, `DoesNotExist` for the match check), a key that
  names a proxy model, a stale type without a model failing as in Django, and the refusals.
- *Added 2026-12-22 (#15, PR #100):* the N+1 scenario: `tests/integration/test_nplus1.py` pins `afetch()` over
  the peers at the two queries of `prefetch_related` and the loads one by one at one query per book;
  `/aopt/books-with-authors/` returns the page of `/sync` (e2e); `make bench-micro` gains the
  `books_with_authors` cases.
- *Added 2026-12-22 (#17, PR #102):* differential (`tests/integration/test_prefetch_related_differential.py`,
  PostgreSQL, MySQL, MariaDB): `prefetch_related` through `aq(qs).alist()` against the sync ORM, each
  case from a cold ContentType cache: the rows with their relation caches, prefetched lists (in
  order) and `to_attr` values, the errors with their messages, and the statements (SQL and parameters,
  in order; their number pinned), lookups back to the parent included. The cases cover every relation both ways, nested and shared
  lookups, `Prefetch` with a filtered, sliced, annotated, `only()` or `none()` QuerySet, `to_attr`,
  `GenericPrefetch`, `values()` rows and the invalid lookups; random lists of lookups (Hypothesis);
  every loaded object in `FETCH_RAISE_PEERS`; `aget()`, `afirst()`, `aobjects`, a related manager and
  an `AsyncQuerySet` in a `Prefetch`; deferred keys (the rows equal, one statement per level); and
  `alist()` and `afetch()` through a base manager with its own lookups.
- *Added 2026-12-22 (#17, PR #102):* unit (recording driver, `tests/unit/engine/test_prefetch_related.py`): a
  failed and a cancelled prefetch leave the QuerySet unevaluated, two gathered `alist()` share their
  rows, a filled cache gets its pending lookups once and is never answered before every level is
  loaded, a vanished key row and an instance re-keyed during its key load, a many-valued prefetch
  cancelled in flight assigns nothing, `InScope`, and the refused descriptor subclass;
  `tests/unit/engine/test_prefetch_edges.py`: Decision 8's re-checks for a many-valued relation, a
  `to_attr` and a many-to-many whose alias opens in between, two models and two aliases in one level,
  and keys that are deferred where Django reads them early.
- *Added 2026-12-25 (#131, PR #133):* differential (`tests/integration/test_aprefetch_related_objects.py`, PostgreSQL, MySQL,
  MariaDB): `aprefetch_related_objects()` against `prefetch_related_objects()` with the lookups of the `prefetch_related` cases,
  on rows loaded by either ORM: rows, errors, statements and the mode of what it loads; a list that is partly prefetched; a second
  call without a statement; inside an `async_atomic` block. Unit (recording driver,
  `tests/unit/fetch/test_aprefetch_related_objects.py`): every container Django iterates, the refused QuerySets, and the descent through a
  cached generic target on a cold ContentType cache, with a missing row, a stale target and a deferred key.
