# ADR-0014: Async writes - `asave(obj)`, `acreate()`, `abulk_create()`

- Status: Accepted
- Date: 2026-12-22
- Deciders: maintainer (@devgyurak) - written and implemented under the maintainer's standing
  instruction of 2026-12-22 to finish the roadmap with the recommended options; acceptance of this ADR
  was given by the maintainer on 2026-12-25
- Architect review: 2026-12-22, APPROVE WITH CHANGES, 20 changes, all applied: the opt-in marker for a
  model's own `asave()` and the split into `asave` / `asave_base` (Decision 2), the MRO rule, the
  `AbstractBaseUser.save` port, the base managers' `_insert` / `_update`; the UPDATE answer and
  `update_core` without `RETURNING` (Decision 5); what runs inside and outside the scope, and the
  compile-only wrapper's refusal of transactions (Decision 8); the stored manager (Decision 3); deferred
  fields, cancellation, receivers in a block, the alias of the features and the fetch mode (Decisions 4, 6,
  7 and 11); how #21 composes (Decision 12); the marks below.
  2026-12-23, APPROVE WITH CHANGES, all applied, on the changes that answer the review of PR #106 (more
  refusals in Decision 2, receivers in Decision 4, `auto_now_add` in Decision 6)
  2026-12-23, APPROVE WITH CHANGES, 7 changes, all applied, on the revised Decision 6 (nothing is loaded
  without a pk, descriptors that keep their value elsewhere, the list of differences, `abulk_create()`)
- Amended: 2026-12-22 (#21, PR #107) - Decision 1 (the four methods of #21), Decision 2 (what their overrides refuse), Decision 3 (the related managers' `get_or_create` and `update_or_create`), Decision 8 (`filter()` of the batches of `abulk_update()` runs in the scope), Decision 12 (`aupdate` and `abulk_update` are cores; the alias is resolved once) and Validation (the items of #21); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-22, 6 required changes applied)
- Amended: 2026-12-25 (#129, PR #134) - Decision 3 (a many-to-many manager is accepted) and Consequences; decided by [ADR-0021](0021-related-manager-writes.md), whose architect review covers it; approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0021, 2026-12-25, required changes applied)
- Amended: 2026-12-25 (#132, PR #137) - Decision 1 (`async_override` instead of `asave_override`), Decisions 2 and 3 (declared versions of QuerySet and manager classes), Decision 12 (a core can await code of the project); decided by [ADR-0023](0023-declared-async-overrides.md); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0023, 2026-12-25, required changes applied)
- Amended: 2026-12-26 (#105, PR #149) - the text on receivers in an open block says that it describes Django 6.1, and what its next minor does; no decision changes; approved by: maintainer (@devgyurak), 2026-12-26 (approval of the texts of PR #149 and PR #150 before the merge of #150); architect verdict: APPROVE (architect review 2026-12-26)
- Amended: 2026-12-26 (#147, PR #150) - Decision 2 (a declared `aget()` is called) and Decision 6 (what cannot be loaded); decided by [ADR-0023](0023-declared-async-overrides.md) Decision 11; approved by: maintainer (@devgyurak), 2026-12-26 (approval of the texts of PR #149 and PR #150 before the merge of #150); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-26, required changes applied)
- Amends: [ADR-0002](0002-pipeline-contracts.md) Decisions 2 and 3 (the `RETURNING` kind),
  [ADR-0006](0006-public-api-attachment.md) Decisions 1 and 2 (the wrapper keeps its manager; the implemented
  names), [ADR-0007](0007-sans-io-ports-and-django-boundary.md) Decision 1 (`Returning`, `Scopeless`, `#21`'s glue),
  [ADR-0008](0008-compile-only-wrapper-reachability.md) Decisions 2 and 3 (user code of a save in the scope; no transaction on
  the wrapper), [ADR-0009](0009-async-manager-level-aobjects.md) Decision 3 (`acreate` / `abulk_create` on `aobjects`),
  [ADR-0011](0011-async-atomic.md) Decision 1 (`mark_for_rollback_on_error` stays internal),
  [ADR-0013](0013-async-collector-and-adelete.md) Decision 7 (the same; `get_or_create` is not a core)

## Context
Issues #20 (create, save, bulk create), #21 (update, get or create, update or create) and #23 (save
signals) are the rest of Phase 5. ADR-0013 left the engine write requests (`ROWCOUNT`, `Atomic`,
`MarkForRollbackOnError`, `SendSignal`) and the UPDATE cores ready. Missing is the INSERT, and everything
`Model.save` does around it.

Facts from Django 6.1.3 (`D/` is `django/db/models/`):

- **`Model.save`** (`D/base.py:841-909`) checks the related objects, picks the alias
  (`using or router.db_for_write(cls, instance=self)`), turns a save of an instance with deferred
  fields into an `update_fields` save, and calls **`save_base`** (`:950-1018`): `pre_save`, then
  `transaction.atomic(savepoint=False)` for a multi-table model or `mark_for_rollback_on_error`, in it
  `_save_parents` and `_save_table`, then `_state`, then `post_save`.
- **`_save_table`** (`:1069-1193`) tries an UPDATE when the pk is set and the instance is not being added
  with a pk default, and INSERTs when no row matched. The UPDATE goes through `QuerySet._update`, which
  answers a row count or, for generated fields and expressions on a backend with
  `can_return_rows_from_update` (PostgreSQL), the rows of `UPDATE ... RETURNING`. With
  `select_on_save` or no field to write it runs `exists()`. `order_with_respect_to` runs an aggregate.
- **The INSERT** is `SQLInsertCompiler.execute_sql(returning_fields)` (`D/sql/compiler.py:1943-1988`):
  `RETURNING` on PostgreSQL and MariaDB; on MySQL `cursor.lastrowid` when the first returning field is an
  `AutoField` (the fields after it become deferred), else nothing (an expression then stays on the
  instance).
  `as_sql` itself calls `field.pre_save(obj, add=True)` for every field, so user code runs while the
  statement is compiled.
- **`QuerySet.bulk_create`** (`D/query.py:833-936`) reads `connections[db].features` and
  `ops.bulk_batch_size` and splits the objects into those with and without a pk. It opens
  `atomic(savepoint=False)` at two places: around everything when there are both kinds, and around the
  INSERTs of one kind when they take more than one batch. It calls neither `save()` nor the signals.
- **`QuerySet.create`** (`:736-754`) builds the instance and calls `obj.save(force_insert=True,
  using=self.db)`: a model's own `save()` runs. Related managers override `create()`: the reverse foreign
  key and generic managers add the relation to the arguments, the many-to-many manager also adds the row
  of the through table.
- **Overriding `save()` is common** in Django projects (slugs, `full_clean()`, audit fields), much more
  than overriding `delete()`. It is synchronous code that may query, so asyncopation can neither call
  it on the event loop nor leave it out silently.
- **`AbstractBaseUser.save`** (`django/contrib/auth/base_user.py:61`) is such an override: it calls
  `password_changed()` after the save. Every user model has it, `auth.User` included.
- **`Model.asave` exists in Django** (`sync_to_async(self.save)`), so the instance form cannot be a method of
  that name without monkeypatching (the same situation as `adelete`, ADR-0013 Decision 1), and an existing
  model's own `asave()` usually ends in `super().asave()`: the row would be written in a thread, on Django's
  own connection, outside the caller's `async_atomic`.

## Options
### Option A - only a function, every model that overrides `save()` refused
+ Simple and never wrong.
- `acreate()` is unusable for a large share of real models, with no way out: the free function refuses
  them as well.

### Option B - ignore the overrides, documented
+ Works for every model.
- Silent data errors: a row without the slug or the validation its `save()` guarantees.

### Option C - refuse an own `save()` unless the model defines its async twin, an explicitly marked `asave()`
+ An override is never skipped silently, and there is a natural way to port one: the twin calls
  `asave_base(self, **kwargs)` where `save()` calls `super().save()`. `asave(obj)` and `acreate()` call the
  twin, as Django calls `save()`.
- Three public names, and a marker an existing `asave()` needs before asyncopation calls it.

## Decision
**C.**

1. **Public API.** Free functions, re-exported lazily from the root as `adelete` is:
   `asyncopation.asave(obj, *, force_insert=False, force_update=False, using=None, update_fields=None)`,
   `asyncopation.asave_base(obj, ...)` with the same arguments, and the decorator
   `asyncopation.asave_override`. Methods of `aq(qs)` and of `Model.aobjects`: `acreate(**kwargs)` and
   `abulk_create(objs, batch_size=None, ignore_conflicts=False, update_conflicts=False,
   update_fields=None, unique_fields=None)`. Arguments, results, errors and statements are Django's.
   *Amended 2026-12-22 (#21, PR #107): and `aupdate(**kwargs)`, `abulk_update(objs, fields, batch_size=None)`,
   `aget_or_create(defaults=None, **kwargs)`, `aupdate_or_create(defaults=None, create_defaults=None,
   **kwargs)`.* Django's own `Model.asave`, `QuerySet.acreate` and `QuerySet.abulk_create` are not touched (they run
   the sync ORM in a thread); the README says so.
   *Amended 2026-12-25 (#132, PR #137): `asave_override` is `async_override`, which marks the async version of every write method ([ADR-0023](0023-declared-async-overrides.md)).*
   *Clarified 2026-12-25 by [ADR-0019](0019-async-model.md) (#120, PR #125): `obj.asave()` is the same save as a method, for models with the mixin `AsyncModel`.*
2. **Overrides.** Checked when the function or method is called, before its coroutine exists; a refusal is
   a `NotImplementedError` that names the way out:
   - the model's twin is the `asave()` nearest in its MRO. It must be marked with `@asave_override` (an
     unmarked one probably ends in `super().asave()`), and no class below the one that defines it may define
     `save()` (that newer `save()` would be skipped). `asave(obj)` and `acreate()` then await it, and it
     calls `asave_base(self, ...)`. Calling `asave()` there instead recurses, which is loud.
     *Clarified 2026-12-25 by [ADR-0019](0019-async-model.md) (#120, PR #125): the mixin's own `asave()` is no twin, and a twin in a class that
     derives from `AsyncModel` needs no mark, because its `super().asave()` is the mixin's;*
   - a model with its own `save()` and no such twin is refused by all three;
   - `AbstractBaseUser.save` does not count as an override: `asave_base` does what it does after
     `super().save()` (`password_changed()`, `_password = None`), so user models work;
   - `save_base`, `_save_parents`, `_save_table`, `_do_update` and `_do_insert` are Django's internal
     steps, which third-party packages override (optimistic locking overrides `_do_update`): a model that
     overrides one is refused, and so is one whose base manager, or a parent's, returns a QuerySet class that
     overrides `_insert` or `_update` (every statement of a save goes through it), `exists` where the save
     asks for the row (`select_on_save` of the saved model, a table with nothing but its key) or `aggregate` where it numbers
     the row (`order_with_respect_to`), or is a manager that defines `_insert` itself.
     `_prepare_related_fields_for_save`, `_validate_force_insert` and `_assign_returned_values` are called on
     the instance, so an override of those is honoured;
   - a QuerySet class that overrides the sync or async method of a name (`create` / `acreate`,
     `bulk_create` / `abulk_create`) or `_insert` / `_batched_insert`, and a manager class that defines
     either method itself, are refused, as ADR-0013 Decision 1 does for `delete()`. *Amended 2026-12-22 (#21,
     PR #107): the same for the pairs of #21, and for the QuerySet methods Django's version calls on `self`:
     `update` for `abulk_update()`, `get` and `create` for `aget_or_create()`, those two and `get_or_create` for
     `aupdate_or_create()`. The last two refuse a model as `acreate()` does, also when the row exists.*
     *Amended 2026-12-25 (#132, PR #137): each of these overrides except `get`, `_insert` and `_batched_insert` may have a declared async version,
     which is then called, also through a related manager (Decision 3) and by the methods that call one another ([ADR-0023](0023-declared-async-overrides.md) Decisions 1 to 4).* *Amended 2026-12-26 (#147, PR #150): `get` may have one too (Decision 11 there).*
3. **Related managers.** The wrapper keeps the manager `aq()` was given, so `aq(author.books).acreate(...)`
   does what that manager's `create()` does for a reverse foreign key and a generic relation: the relation is
   added to the arguments, the prefetched cache of the relation is dropped, and the alias is the write
   router's for the instance. `aq(author.books.all()).acreate()` adds no relation, as Django's
   `author.books.all().create()`; of an unsaved `author` Django refuses to build that QuerySet, so `aq()`
   itself raises its `ValueError`. Django generates these manager classes in a function; they are told by
   module and qualified name (a drift test pins them). A generic relation's manager looks up its ContentType
   when it is created, before `aq()` is called: on a cold cache that needs `aprime_content_types()`
   (ADR-0012). A many-to-many manager is refused: its `create()` also writes the through table with `add()`,
   which is not ported; the message says to create the object and then the through row. *Amended 2026-12-22
   (#21, PR #107): the same managers define `get_or_create()` and `update_or_create()`, ported in the same way,
   except that Django does not drop the prefetched cache there (and that `defaults` may also be positional
   here, which Django's related managers refuse); a many-to-many manager is refused for both.*
   *Amended 2026-12-25 (#129, PR #134): a many-to-many manager is accepted by all three; the row of the through table is
   added as its `add()` does ([ADR-0021](0021-related-manager-writes.md)).*
4. **`save_core`** (`asyncopation.writes.save`) ports `save_base`, `_save_parents` and `_save_table` as one
   generator driven by `run_core` on the alias: `SendSignal(pre_save)`, `Atomic(savepoint=False)` or
   `MarkForRollbackOnError` around the statements, `SendSignal(post_save)`; a signal without receivers is not
   a request. The checks at the start of `Model.save` (`_django/save.py`) run before it, outside
   `compile_scope`. This covers #23. The receivers' limits are those of ADR-0013 Decision 10, with two
   differences: both signals are sent outside the save's own transaction, and in a caller's `async_atomic`
   block **no receiver can use the block's transaction**. A sync one that uses the ORM runs on Django's
   connection, where the uncommitted row does not exist: the usual "create the profile of a new user"
   receiver fails its foreign key check or waits for a lock. An async one runs in a task that Django's
   `Signal.asend` creates, so its query on the alias raises `ConcurrentQueryError` (ADR-0001 Decision 3, the
   owner rule). That work belongs in the caller's task: after `asave()` returned, or in the model's
   `@asave_override` twin after `asave_base()`. The README says so.
   *Clarified 2026-12-25 by [ADR-0016](0016-django-connection-guard.md) (PR #114): in an open block, a sync receiver that writes on Django's connection is refused
   (`TransactionEscapeError`) and one that reads there warns, unless `allow_django_connection()` is open.*
   *Amended 2026-12-26 (#105, PR #149): the sentence on async receivers is Django 6.1. Its development version (5af01c5) awaits one in the task of the save, where it can use the block.*
   A cancelled save of one table has no transaction of its own to roll back: the statement may still be
   committed (ADR-0001 Decision 6, ADR-0003 Decision 7), while the instance keeps `_state.adding = True` and has no pk. A
   multi-table save is rolled back, and its instance may keep the pks of the parent rows, as Django's does
   after an error.
5. **One new engine request, `Returning(query, fields)`**, for the statements whose rows a save reads:
   `SQLInsertCompiler.execute_sql(returning_fields)` (every INSERT) and the `UPDATE ... RETURNING` of
   `SQLUpdateCompiler.execute_returning_sql(returning_fields)`. It runs the three stages of ADR-0002 in one
   request, because its conversion needs `lastrowid` besides the rows: `compile_returning` in the scope (a
   `CompiledQuery` of the kind `RETURNING`, the fields on its compiler), `execute_returning` on the current
   executor, and the converters (user `from_db_value`) outside the scope. An UPDATE that returns nothing,
   and every UPDATE on MySQL and MariaDB, is `update_core` instead, answered `[()] * count`: `_save_table`
   reads an empty list as "no row matched" and INSERTs, and `update_core` already splits off the pk SELECT
   that a base manager filtering through a join needs on MySQL. No change to the driver protocol: `ExecResult` has `rows`
   and `lastrowid` (ADR-0003). The MySQL driver had to stop sending a second `_binary` introducer for a
   `BinaryField` value (ADR-0003 Decision 5, amended 2026-12-23).
6. **Deferred fields.** Django reads a deferred field with `getattr` when it builds the statement of the table
   it belongs to: after `pre_save`, inside the transaction, with the keys the object has by then. The save
   core loads it at the same point: before each stretch that reads fields it yields
   `Scopeless(load_core(obj, attnames))` (`writes.deferred`), a new request of `run_core` that drives a
   scopeless core outside the scope (ADR-0007 Decision 1). One query per field, for this object
   (`fetch.field.fetch_one_core`, the port of `DeferredAttribute.fetch_one`), as Django does for an object in
   its default fetch mode; so there the errors (`AttributeError` without a key, `DoesNotExist` without a
   row), the signals sent before them, the rollback and the order of the statements are Django's. A field
   Django does not read (`auto_now`, `auto_now_add` on an INSERT) is not loaded, and nothing is loaded for an
   object without a pk, because Django's read does not query then: it raises, unless the field's own
   `pre_save()` sets the value instead. A field whose class attribute is no `DeferredAttribute` keeps its value
   where it likes, so it is never taken for a deferred one: the save reads it as Django does. `abulk_create()` loads the same way before each batch, and what
   `order_with_respect_to` reads before the `_order` query. Differences:
   - **fetch mode**: the field is loaded for this object only, whatever its mode is. In Django
     `FETCH_PEERS` loads the peers too and `FETCH_RAISE` raises `FieldFetchBlocked`;
   - **custom `pre_save()`** of an object with a pk: all fields a stretch reads are loaded before the first
     `pre_save()` of the stretch. One that would have set a deferred field costs a query Django does not
     make, or raises `DoesNotExist` when the row is gone; an error comes before a `FileField` stored its
     file; and a `pre_save()` that reads another deferred field of the object, not read by the save itself,
     fails as every query there does (Decision 8);
   - **what cannot be loaded** (ADR-0010 Decisions 2 and 4: a base manager with `select_for_update()` or
     its own `prefetch_related`, a descriptor that overrides `fetch_one`; *amended 2026-12-26 (#147, PR #150)*: a base manager whose QuerySet class overrides `get()` without a declared `aget()`) raises `NotImplementedError` during
     the save, after `pre_save` was sent; a `refresh_from_db()` override is not called;
   - **an `ImageField` with dimension fields** is read alone (`fetch_many`'s query), because Django's way
     builds an instance whose `post_init` handler reads the deferred dimensions. Django also copies the
     dimensions of the row onto the object, over a `width` that was changed; here the object's value is kept
     and saved. *Amended 2026-12-26 (#147, PR #150): this query cannot call a `get()`, so a base manager whose QuerySet class has its own
     `get()` or a declared `aget()` is refused for such a field.*

   *Revised 2026-12-23 in the review of PR #106.* Before, every field was loaded ahead of `save_core`, with the
   keys of that moment: a multi-table copy (`pk = None`, the parent's key kept) that Django updates raised.
7. **`abulk_create`** is two cores: a scopeless one that checks the options against the compile-only
   wrapper's features (`InScope`), prepares the objects and reads the next `_order` values of an
   `order_with_respect_to` model (`Evaluate`); and one on `run_core` that runs the batches (`Returning`),
   inside `Atomic(savepoint=False)` at the two places where Django opens one. Two differences: the features
   are read for the write alias, where Django reads them before it sets `_for_write` (the read alias of a
   replica setup); and the `_order` query runs before the block, so an error of it does not mark a caller's
   block for rollback. `_state` is updated per group as in Django: on MySQL an object without a pk keeps
   `adding = True`.
8. **User code on the event loop, and where it runs.** Outside `compile_scope`: routers, `Model.__init__`,
   the checks of the related objects, a model's `asave()`, deferred loads, signals, converters. Inside it:
   `Field.pre_save()`, pk defaults, `get_db_prep_save()`, base managers and their QuerySets. That departs from
   the rule that user managers and model code see Django's real connection registry (ADR-0008 Decision 2), for
   three reasons: the INSERT compiler calls `pre_save()` while it compiles whatever we do; `_save_table`
   reads `connections[using].features` between those calls; and the two `pre_save()` calls of one field in
   one save should see the same registry. A query there raises `CompileOnlyConnectionError`. The compile-only
   wrapper is shared by every task, so it now also refuses to enter a transaction and to register an
   `on_commit` hook: `transaction.atomic()` in a `pre_save()` would otherwise leave it "in a block" for
   everyone. `FileField.pre_save()` writes the uploaded file to its storage synchronously, so it blocks the
   loop for the duration of that I/O; the README says to save the file in a thread first. asyncopation adds no
   thread hop for it (non-negotiable 1). *Amended 2026-12-22 (#21, PR #107): `abulk_update()` calls the
   QuerySet's `filter(pk__in=...)` for each batch inside the scope too, because Django calls it inside the
   transaction: a user's `filter()` that queries there gets `CompileOnlyConnectionError`.*
9. **`mark_for_rollback_on_error` stays internal**: no public API needs it.
10. **Layer.** `asyncopation.writes` sits beside `asyncopation.deletion` (neither imports the other), above
    `fetch` and `engine`, below `query`. #21 adds its cores there.
11. **Fetch mode.** `create()` gives the new object its QuerySet's fetch mode after the save; for `acreate()`
    that is the wrapper's raising mode (`FETCH_RAISE_PEERS`), so a relation of it is loaded with `afetch()`.
    `asave(obj)` leaves the instance's mode as it is.
12. **#21 composes with `async def`, not with a core.** `get_or_create` needs a read, a savepoint, model code
    outside the scope and possibly the model's `asave()`, a coroutine. No single kind of core serves all four,
    and a request that awaits arbitrary user code inside a core would hide it from the runner. So those
    methods are thin `async def` functions over `async_atomic(savepoint=True)`, `aget` and Decision 2's save,
    each step of which is a core. *Amended 2026-12-22 (#21, PR #107): `aupdate()` and `abulk_update()` run no
    model code between their statements and are cores: `update_queryset_core`, and one of those per batch in an
    `Atomic(savepoint=False)`, after a scopeless core that reads the features, loads the deferred fields it
    writes and builds the `CASE` expressions. The load is one query per field and alias, on the table that has
    the field; Django runs one per object and field, on the object's model, so for a multi-table object whose
    own row is gone while its parent's is there Django raises `DoesNotExist` and this load does not. The write
    router is asked once per call and its answer kept; Django asks it at each step.*
    *Amended 2026-12-25 (#132, PR #137): the deletion cores do get such a request, `Await`, because their call sits inside a recursion ([ADR-0023](0023-declared-async-overrides.md)
    Decision 10); `get_or_create` stays a coroutine.*

## Consequences
+ The save path is one inspectable generator, unit-testable without a database.
+ #23 needs no separate implementation.
- A model with its own `save()` needs a port of that method before asyncopation can create or save it. This
  is the price of never skipping it.
- More ported code under drift pins: `Model.save`, `save_base`, `_save_parents`, `_save_table`,
  `_do_update`, `_do_insert`, `AbstractBaseUser.save`, `QuerySet.create`, `bulk_create`,
  `_handle_order_with_respect_to`, `_batched_insert`, `_insert`, `_update`,
  `SQLInsertCompiler.execute_sql`, `SQLUpdateCompiler.execute_returning_sql`, *(amended 2026-12-22 (#21,
  PR #107))* `get_or_create`, `update_or_create`, `bulk_update`, and the functions that make the
  reverse foreign key's and the generic relation's managers.
- Many-to-many writes (`aadd`, `aset`, `acreate` through a many-to-many manager) stay unsupported. *Amended 2026-12-25 (#129,
  PR #134): they are supported ([ADR-0021](0021-related-manager-writes.md)).*

## Validation
- differential (`writable_db`, against the sync ORM, on the three backends): `asave(obj)` for inserts,
  updates, `update_fields`, `force_insert` / `force_update`, a missing row, multi-table models, database
  defaults, generated fields and expressions, `select_on_save`, `order_with_respect_to`, composite pks, a
  pk that is not automatic, deferred fields, a base manager that joins, `auth.User`; `acreate()` also through related managers;
  `abulk_create()` with and without pks, mixed, in batches, with `ignore_conflicts` and
  `update_conflicts`: the rows of the tables, the returned instance with its fields, `_state` and deferred
  fields, the error, the statements, and the signals with their arguments.
- unit: the request sequence of the cores; every refusal of Decision 2 and 3 is raised by the call, before
  a coroutine exists and without I/O, including an `asave()` that calls `super().asave()` and one that
  a newer `save()` hides; the runner serves `Returning` in the scope and converts outside it, and
  `Scopeless` outside it, on the connection of the block, closed first when the run is cancelled; a deferred
  field is loaded inside the transaction, and not without a pk; the
  compile-only wrapper refuses transactions and hooks; a cancelled multi-table save is rolled back.
- *Amended 2026-12-22 (#21, PR #107):* differential: the four methods of #21, also through related managers, with
  their errors, results, rows, signals and statements in and outside a block; integration: a row another
  connection adds after the first read is returned, concurrent `aget_or_create()` calls create one row, and
  `aupdate_or_create()` waits for a lock; unit: their transactions, a cancellation, the refusals.
- drift: the pins above and the identities of the related manager classes.
- e2e: the strict xfails of the `orders` scenario pass, without and with concurrent requests.
- benchmark: the read path does not regress from the new branch in `run_core`; `writes.save_insert`,
  `writes.save_update` and `writes.bulk_create_1000` are recorded as baselines.
