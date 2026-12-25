# ADR-0021: The writes of related managers - `aadd()`, `aremove()`, `aclear()`, `aset()`

- Status: Proposed
- Date: 2026-12-25
- Deciders: maintainer (@devgyurak) - the feature was asked for on 2026-12-25; the text is written under the maintainer's
  standing instruction of 2026-12-22 and its acceptance is to be confirmed by the maintainer
- Architect review: ARCHITECT_VERDICT
- Amends: [ADR-0014](0014-async-writes.md) Decisions 2 and 3 and Consequences (the many-to-many manager is no longer refused),
  [ADR-0006](0006-public-api-attachment.md) Decision 2 (four more names on the wrapper)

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
     nullable. A QuerySet class of the application with a method of that name keeps it.
   - A manager class of another package that has such a method is refused with `NotImplementedError`: only the three classes above, told by
     module and qualified name (ADR-0014 Decision 3), are known to do what is ported here.
   - `aset()` takes any iterable, a QuerySet and an `aq()` wrapper included. A QuerySet is read asynchronously before the transaction, where Django
     evaluates it, and is not filled.
   - There is no `raw`: `add_base(raw=True)` is Django's loader of fixtures.
2. **Layer.** `asyncopation.relations` sits between `query` and `deletion | writes`, whose entry functions it composes: `writes.api.bulk_create`, `update`,
   `asave` and `deletion.api.delete_queryset`, `adelete`. `_django/relations.py` holds the synchronous stretches between two statements; the
   parts of Django's managers that do no I/O (`_get_target_ids`, `_get_add_plan`, `_build_remove_filters`, `_remove_prefetched_objects`,
   `_check_fk_val`) are called on the manager itself.
3. **Statements, transactions and signals are Django's**, in number and order. `transaction.atomic(savepoint=False)` is
   `async_atomic(savepoint=False)`, as in ADR-0014 Decision 12. `m2m_changed` is sent through `SendSignal` only when it has receivers, inside
   the transaction: the limits of receivers in a block (ADR-0013 Decision 10) apply to every receiver of it. A receiver that raises rolls the write back.
   `_get_add_plan` runs inside `compile_scope`, because it reads the connection's features.
4. **The alias is resolved once per call**, `router.db_for_write(<the model whose rows change>, instance=self.instance)`, and given to every step. Django asks
   again in the nested `remove()` and `add()` of a `set()`. A router whose answer changes in between is not supported.
5. **Refusals**, when the method is called, before a coroutine exists (`NotImplementedError`):
   - the QuerySet class that would run the statement overrides what Django runs: `bulk_create` or `delete` of the through table's default manager,
     `update` or `delete` of the related objects' (the rules of ADR-0013 Decision 1 and ADR-0014 Decision 2);
   - `bulk=False` for a model that `asave(obj)` refuses. With an `@asave_override` twin the twin is called. For a generic
     relation `adelete(obj)` makes its check when it runs, before the first row is deleted.
6. **Deferred keys.** Django reads the key of each given object, one query per object whose key is deferred. Here they are loaded in one query
   for all of them.
7. **The wrapper reads anew.** Django's manager builds a QuerySet per call, so it sees its own write. The wrapper holds a QuerySet, so after a
   relation write it takes a new one from its manager, and `tags = aq(book.tags)` can be used before and after `await tags.aadd(...)`. The prefetched cache
   of the instance is dropped when Django drops it.

## Consequences
- `book.tags.aset(tags)` becomes `aq(book.tags).aset(tags)` and works inside `async_atomic`. The advice to write rows of the through model by
  hand is no longer needed.
- Divergences, all listed in the guide: one query for deferred keys, the refusals of Decision 5, the alias of Decision 4.
- The ported methods are functions inside functions of Django, 24 of them pinned by AST digest and the four called as they are too. A change in any of them fails the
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
  given to `aset()`, the router.
- Drift: `tests/support/ported_drift.py` (the pins) and `tests/unit/django_drift/test_related_manager_classes_drift.py` (the names of the classes).
