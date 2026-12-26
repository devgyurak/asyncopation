# ADR-0021: The writes of related managers - `aadd()`, `aremove()`, `aclear()`, `aset()`

- Status: Accepted
- Date: 2026-12-25
- Deciders: maintainer (@devgyurak) - the feature was asked for on 2026-12-25; the text is written under the maintainer's
  standing instruction of 2026-12-22 and its acceptance was given by the maintainer on 2026-12-25
- Architect review: APPROVE WITH CHANGES (2026-12-25), 10 required changes, all applied: `acreate()` through every related manager refreshes the
  wrapper; the model of a generic relation and the class of each given object are checked before any statement; the texts on aliases, receivers,
  user code, cancellation and divergences; the marks below
- Amends: [ADR-0014](0014-async-writes.md) Decision 3 and Consequences (the many-to-many manager is no longer refused),
  [ADR-0006](0006-public-api-attachment.md) Decisions 1 and 2 (the wrapper takes a new QuerySet after a relation write; four more names),
  [ADR-0016](0016-django-connection-guard.md) Consequences (many-to-many writes exist),
  [ADR-0007](0007-sans-io-ports-and-django-boundary.md) Decision 1 (a second family of `async def` functions)
- Amended: 2026-12-25 (#132, PR #137) - Decisions 5 and 8 (a declared version is called instead of a refusal, inside the relation's transaction); decided by [ADR-0023](0023-declared-async-overrides.md); approved by: maintainer (@devgyurak), 2026-12-25 (approval of every open ADR text before 0.1.0); architect verdict: APPROVE WITH CHANGES (architect review of ADR-0023, 2026-12-25, required changes applied)
- Amended: 2026-12-26 (#147, PR #150) - Decision 6 (deferred keys of a class with its own `get()` are refused); decided by [ADR-0023](0023-declared-async-overrides.md) Decision 11; approved by: maintainer (@devgyurak), 2026-12-26 (approval of the texts of PR #149 and PR #150 before the merge of #150); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-26, required changes applied)

## Context
Issue #129. ADR-0014 ported `create()` and its relatives and refused them for a many-to-many manager, because its `create()` also adds the
row of the through table with `add()`. Users write relations with `book.tags.aset([...])`, which in Django is
`sync_to_async(self.set)`: inside `async_atomic` it raises `TransactionEscapeError`, outside it costs a thread.

Facts from Django 6.1.3 (`R/` is `django/db/models/fields/related_descriptors.py`, `G/` is `django/contrib/contenttypes/fields.py`):

- Three functions generate a manager class with these methods: `create_forward_many_to_many_manager` and
  `create_reverse_many_to_one_manager` in `R/`, `create_generic_related_manager` in `G/`. `remove()` and `clear()` of a reverse foreign key
  exist only when the key is nullable. A `set()` that can remove opens `atomic(savepoint=False)`.
- **Many-to-many `add()`** resolves `through_defaults`, computes the target keys, then `_get_add_plan` decides between one
  `INSERT ... ON CONFLICT DO NOTHING` (automatic through table, no `m2m_changed` receiver) and a SELECT of the pairs that exist,
  `pre_add`, `bulk_create`, `post_add`. A symmetrical relation runs both twice. All signals are sent inside the transaction.
- **`_get_add_plan`** reads the features of the backend; **`_get_target_ids`** asks the router whether the relation is allowed. Neither
  queries.
- **`remove()` and `clear()`** delete rows of the through table with `QuerySet.delete()`, filtered by a subquery when the target's default
  manager filters.
- **Reverse foreign key and generic `add()`** run one `QuerySet.update()`, or `obj.save()` per object with `bulk=False`;
  `remove()` / `clear()` of the first run `update(fk=None)` or `obj.save(update_fields=...)`, those of the second delete the objects.
- The through table is written through its **default manager**, the related objects through the target's base or default manager: QuerySet classes
  the application can define.

## Options
### Option A - methods on the wrapper: `aq(book.tags).aadd(tag)`
+ The same place as `aq(book.tags).acreate()`; `aq()` already keeps the manager (ADR-0014 Decision 3).
+ The names of Django's coroutines, so a migration only adds `aq(...)`.
- `aq()` of anything that is not a related manager has the names too, and must refuse them.

### Option B - free functions: `aadd(book.tags, tag)`
+ No name on the wrapper.
- Four more public functions with very general names, unlike every other method of a manager.

### Option C - a class of its own for wrapped related managers
+ The names exist exactly where they work.
- `aq()` answers two types, and every chained call has to choose one.

## Decision
Option A.

1. **Public API.** `aadd(*objs)`, `aremove(*objs)`, `aclear()` and `aset(objs)` on `AsyncQuerySet`, with the keyword arguments of the manager's
   own methods: `through_defaults` for a many-to-many manager (`aadd`, `aset`), `bulk` for the other two, `clear` for `aset`.
   `acreate()`, `aget_or_create()` and `aupdate_or_create()` accept a many-to-many manager, with `through_defaults`.
   - Something that is no related manager has no such method: `AttributeError`, as for the `remove` and `clear` of a foreign key that is not
     nullable. It is raised by the call, not by the attribute access, so `hasattr(aq(x), "aadd")` is always true. A QuerySet class of the
     application with a method of that name keeps it, with any arguments, where Django's manager would run it: for something that is no related manager, and for `aremove`
     and `aclear` of a foreign key that is not nullable.
   - The synchronous names (`aq(book.tags).add`) raise `SyncEvaluationError` that names the method to await.
   - A manager class of another package that has such a method is refused with `NotImplementedError`: only the three classes above, told by
     module and qualified name (ADR-0014 Decision 3), are known to do what is ported here.
   - `aset()` takes any iterable, a QuerySet and an `aq()` wrapper included. A QuerySet is read asynchronously before the transaction, where Django
     evaluates it, and is not filled.
   - There is no `raw`: `add_base(raw=True)` is Django's loader of fixtures.
2. **Layer.** `asyncopation.relations` sits between `query` and `deletion | writes`, whose entry functions it composes: those of `writes.api` and
   `deletion.api`. The methods have no statement of their own: they compose those
   coroutines (`writes.bulk_create`, `delete_queryset`), and with `bulk=False` the application's `asave()` and `adelete()`. So they are `async def` functions
   over `async_atomic`, not cores (ADR-0014 Decision 12). `_django/relations.py` holds the synchronous stretches between two statements; the
   parts of Django's managers that do no I/O (`_get_target_ids`, `_get_add_plan`, `_build_remove_filters`, `_remove_prefetched_objects`,
   `_check_fk_val`) are called on the manager itself.
3. **Statements, transactions and signals are Django's**, in number and order. `transaction.atomic(savepoint=False)` is
   `async_atomic(savepoint=False)`. `m2m_changed` is sent through `SendSignal` only when it has receivers, inside the transaction, as in Django.
   A receiver that raises rolls the write back. `_get_add_plan` runs inside `compile_scope`, because it reads the connection's features.
4. **Aliases.** The alias of the relation is resolved once per call, `router.db_for_write(<the model whose rows change>, instance=self.instance)`; it is that of
   the transaction, of the bulk statements and of the through table. Django asks again in the nested `remove()` and `add()` of the `set()` of a reverse foreign key or a
   generic relation; a router whose answer changes in between is not supported. As in Django, two things ask the router themselves: an object saved or deleted
   one by one (`bulk=False`), which may land on another alias than the transaction, and the object that `acreate()` and its relatives make through a many-to-many
   manager.
5. **Refusals** (`NotImplementedError`), when the method is called, before a coroutine exists, and also when Django would find nothing to do (`aadd()` without objects, an
   `aget_or_create()` that finds its row):
   - the QuerySet class that would run the statement overrides what Django runs: `bulk_create` or `delete` of the through table's default manager,
     `update` or `delete` of the related objects' (the rules of ADR-0013 Decision 1 and ADR-0014 Decision 2). For a prefetched relation, `aremove()` runs the class
     of the prefetched QuerySet and `aclear()` that of the default manager, as in Django, so that is the class that is checked;
   - `bulk=False` for a model that `asave(obj)`, or for a generic relation `adelete(obj)`, refuses. A model with an `@async_override` twin is accepted and the
     twin is called. The class of each given object is checked too, because it may be a subclass or a proxy: by `aadd()` when it is called, by `aset()` once
     it has read its objects, before the transaction.
   - *Amended 2026-12-25 (#132, PR #137): a declared `aupdate()`, `adelete()` or `abulk_create()` of the QuerySet class is called instead of a refusal, and so is, with
     `bulk=False`, the declared `adelete()` of a model behind a generic relation. They run inside the relation's transaction, on the event loop (Decision 8) ([ADR-0023](0023-declared-async-overrides.md) Decision 8).*
6. **Deferred keys.** Django reads the key of each given object, one query per object whose key is deferred, and raises for an object in `FETCH_RAISE`. Here they are loaded
   in one query per field and alias, whatever the mode of the object, as `adelete(obj)` does (ADR-0013 Decision 10).
   *Amended 2026-12-26 (#147, PR #150): a base manager whose QuerySet class has its own `get()` or a declared `aget()` is refused there ([ADR-0023](0023-declared-async-overrides.md) Decision 11).*
7. **The wrapper reads anew.** Django's manager builds a QuerySet per call, so it sees its own write. The wrapper holds a QuerySet, so after a write through
   a related manager (`acreate()` and its relatives included, and also after an error) it takes a new one from its manager, and `tags = aq(book.tags)` can be used before and
   after `await tags.aadd(...)`. The prefetched cache of the instance is dropped when Django drops it.
8. **User code on the event loop.** Callables in `through_defaults` run on the loop, inside the transaction, and twice for a symmetrical relation: they must not block or
   query, and one that is `async def` is not awaited. Router methods (`db_for_write`, `allow_relation`) and the `__init__` and `post_init` receivers of the through model
   run on the loop outside `compile_scope`; its fields' `pre_save()` and `get_db_prep_save()` run inside it (ADR-0014 Decision 8).

## Consequences
- `book.tags.aset(tags)` becomes `aq(book.tags).aset(tags)` and works inside `async_atomic`. The advice to write rows of the through model by
  hand is no longer needed.
- **Receivers.** `m2m_changed`, the `post_save` of `bulk=False` and the delete signals are always sent inside a transaction, also when the caller opened none. A synchronous
  receiver that writes on that alias with Django's ORM raises `TransactionEscapeError` and rolls the write back (ADR-0016), and an `async def` one that queries it raises
  `ConcurrentQueryError` (ADR-0013 Decision 10). This is the largest effect on code that moves from Django's `aadd()`.
- **Cancellation.** `aadd()`, `aremove()`, `aclear()` and `aset()` are one transaction, which a cancellation rolls back; attributes already assigned to the objects and the
  dropped cache stay. `acreate()`, `aget_or_create()` and `aupdate_or_create()` through a many-to-many manager are two, as in Django: the object, then its through row. Django's
  coroutine finishes both in its thread; here a cancellation in between leaves an object without its relation. When the object has a unique field, a repeated `aget_or_create()`
  then raises `IntegrityError`, because it looks only among the related objects. `async_atomic` around the call prevents it.
- **Concurrency** is Django's: with a custom through table or receivers, `aadd()` is a SELECT and an INSERT, and two tasks can both insert.
- Divergences, listed in the guide: the refusals of Decision 5, deferred keys (Decision 6), the router asked once (Decision 4), the cancellation above, and the objects that
  `aremove(bulk=False)`, `aclear(bulk=False)` and `aset()` load are in `FETCH_RAISE_PEERS`, so a receiver cannot load their relations lazily. Two small ones are not in the guide: the
  `ValueError` for an owner without a key has another text, because `aq()` raises it, and a second wrapper of the same prefetched manager keeps its list. An error that the
  caller catches inside their own block marks it for rollback, and leaving that block raises (ADR-0011 Decision 7).
- The ported methods are functions inside functions of Django: 24 of them are pinned by AST digest, and so are four of those called as they are. A change in any of them fails the
  drift suite on the next Django version.
- `AsyncQuerySet` has four names that mean something only for a related manager. They are documented as such, and `aobjects` does not have them.

## Validation
- Differential (`tests/integration/relations/test_relations_differential.py`, PostgreSQL, MySQL, MariaDB), against the sync managers: automatic and
  custom through tables, both directions, symmetrical, self-referential, a foreign key to a unique field, a default manager that filters, `through_defaults` with
  callables, keys instead of objects, objects that are there already, wrong models, `clear=True`, reverse foreign keys (nullable or not) and generic
  relations with both values of `bulk`. Compared are the error, the result, the instances, the rows, the `m2m_changed` / save / delete signals with their
  arguments, and the statements, transactions included.
- Unit (recording driver, `tests/unit/relations/test_relation_writes.py`): the refusals of Decision 5 without a statement, the missing methods, a method of the
  application's own QuerySet, nothing sent before the await, the wrapper after its write, a receiver that raises, deferred keys in one query, a QuerySet
  given to `aset()`, the router, objects saved one by one (their twin and their alias), cancellation between and inside the transactions.
- Drift: `tests/support/ported_drift.py` (the pins) and `tests/unit/django_drift/test_related_manager_classes_drift.py` (the names of the classes).
