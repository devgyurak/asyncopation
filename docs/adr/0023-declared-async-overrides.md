# ADR-0023: Declared async versions of a project's own save, delete and `on_delete` code

- Status: Proposed
- Date: 2026-12-25
- Deciders: maintainer (@devgyurak) - the feature was asked for on 2026-12-25; the text is written under the maintainer's
  standing instruction of 2026-12-22 and its acceptance is to be confirmed by the maintainer
- Architect review: ARCHITECT_VERDICT
- Amends: [ADR-0013](0013-async-collector-and-adelete.md) Decisions 1, 6 and 10 (what is refused while deleting),
  [ADR-0014](0014-async-writes.md) Decision 2 (`async_override` for every write; the refused QuerySet and manager classes),
  [ADR-0019](0019-async-model.md) Decisions 3 and 4 (`adelete(obj)` calls a model's own `adelete()`),
  [ADR-0021](0021-related-manager-writes.md) Decision 5 (a relation write calls a declared version)

## Context
Issue #132. Django runs code of the project while it saves and deletes: `Model.save()` and `Model.delete()`, the methods of QuerySet and manager classes,
`on_delete=SET(function)` and custom `on_delete` handlers. That code is synchronous. ADR-0013 and ADR-0014 refuse to skip it silently, and have a way out for `save()` alone
(`@asave_override`, `AsyncModel`). The maintainer wants a way for all of it.

Facts from Django 6.1.3 (`db/models/deletion.py`):

- A handler is `handler(collector, field, sub_objs, using)`. It calls `collector.collect()`, `add_field_update()`, `add_restricted_objects()`, `add_dependency()`, or raises
  `ProtectedError`. Custom handlers mostly filter `sub_objs` and hand it to a built-in one. Handlers run before the transaction of the delete.
- `SET(function)` calls `function()` without arguments, once per batch of related objects.
- A handler is called with the loaded related rows, and not at all when there are none. With `lazy_sub_objs` (`SET_NULL`, `SET(value)`, but not `SET(function)`) it always gets the QuerySet as it is.
- `Collector.delete()` calls `update()` of the related QuerySet class for rows that were not loaded (`SET_NULL`, `SET(value)`, or a handler that hands on a filtered QuerySet), inside the transaction. It never calls `Model.delete()` or `QuerySet.delete()` of a related model.
- On a running event loop Django's connection raises `SynchronousOnlyOperation` for every query.

A synchronous function that queries cannot run on our connection: that would need a thread hop, or Django's own connection, which ADR-0007 and the closed list of boundary exceptions rule out.

## Options
### Option A - call the synchronous code on the event loop, and let the project declare an async version of what queries
+ Code that does not query works unchanged. What queries fails loudly, before anything is written. - The project writes the async version of the rest.

### Option B - run the synchronous code in a thread
+ Nothing to declare. - Its queries leave the caller's transaction, the thing this project exists to prevent. Forbidden.

### Option C - translate its queries (run it again and again, answering one query more each time)
+ Nothing to declare. - Side effects run several times.

## Decision
Option A.

1. **One mark for methods: `@async_override`.** It marks an `async def a<name>()` of a model, a QuerySet class or a manager class as the async version of `<name>()`:

   ```python
   class SoftDeleteQuerySet(models.QuerySet):
       def delete(self):
           return self.update(deleted_at=now())

       @async_override
       async def adelete(self):
           return await aq(self).aupdate(deleted_at=now())
   ```

   - It replaces `@asave_override`, which was never released. The names: `asave`, `adelete` of a model; `acreate`, `abulk_create`, `aupdate`, `abulk_update`, `aget_or_create`,
     `aupdate_or_create`, `adelete` of a QuerySet class, and the first six of a manager class.
   - The rule is that of ADR-0014 Decision 2 for all of them: the nearest `a<name>()` counts, it must be marked, and no class below it may define `<name>()`. Otherwise the call is refused with
     `NotImplementedError`, as before.
   - The version is called with the arguments that were given, and its result is returned.
2. **The base implementation**, where the synchronous method calls `super().<name>()`:
   - `asave_base(obj, ...)`, and new `adelete_base(obj, *, using=None, keep_parents=False)`;
   - `aq_base(queryset_or_manager)`: an `aq()` whose write methods run Asyncopation's port instead of the class's own version. A chained call (`aq_base(self).filter(...)`) is a normal `aq()` again, as
     `super().filter(...)` returns an object of the class.
   - In an `AsyncModel`, `super().asave()` and `super().adelete()` work without a mark (ADR-0019).
3. **`adelete(obj)` calls the model's own version**, marked or of an `AsyncModel`, as `asave(obj)` does. So do `aremove()` and `aclear()` with `bulk=False`.
4. **`SET(function)`** is called on the event loop, between the reads of the collect phase and outside `compile_scope`, as often as Django calls it.
5. **Custom handlers** are called there too, with `(collector, field, sub_objs, using)`.
   - `sub_objs` is loaded already, with every field, unless the handler has `lazy_sub_objs`.
   - `collector` records: `collect()`, `add_field_update()`, `add_restricted_objects()` and `add_dependency()` are carried out in their order when the handler returns. `using`, `origin` and `data` can be read. Any other
     attribute raises `NotImplementedError`. A handler that reads `data` after its own `collect()`, or catches an error of it, does not see it.
   - Django's `CASCADE`, `PROTECT`, `RESTRICT`, `SET_NULL`, `SET_DEFAULT` and `SET(...)` work with it, so a handler can end in one of them.
6. **`@async_version_of(function)`** declares the async version of a `SET()` function or a handler, which is then awaited in its place:

   ```python
   def get_sentinel_user():
       return User.objects.get_or_create(username="deleted")[0]


   @async_version_of(get_sentinel_user)
   async def aget_sentinel_user():
       user, _ = await User.aobjects.aget_or_create(username="deleted")
       return user
   ```

   The model keeps `on_delete=SET(get_sentinel_user)`, so migrations and the synchronous ORM do not change. An async version has the arguments of the synchronous one; it runs outside a transaction of ours, as
   Django's does, unless the caller opened a block. A function can have one async version; a second one is a `TypeError`.
7. **What queries without a declaration** raises Django's `SynchronousOnlyOperation`, with a note that names the function and `@async_version_of`. Nothing was written by then. An `async def` given as a `SET()` function or as a
   handler itself is refused: Django would never await it.
8. **`update()` of a related QuerySet class**, which `Collector.delete()` calls, is called through its marked `aupdate()`, inside the transaction. So are the `update()`, `delete()` and `bulk_create()` that a relation write runs (ADR-0021).
9. **Still refused**: overrides of Django's internal steps (`save_base`, `_save_table`, `_do_update`, `_insert`, `_raw_delete` and others) where the base implementation would run them; a port that would skip a method it runs inside another one, such as `update()` in `abulk_update()`. For
   both, a marked version of the outer method is the way out.

## Consequences
- `on_delete=SET(get_sentinel_user)`, Django's documented idiom, needs five lines; `SET(function)` without a query needs none.
- A synchronous function of the project runs on the event loop. It blocks the loop as long as it computes; ADR-0014 accepts the same for `pre_save()` and `full_clean()`.
- With `DJANGO_ALLOW_ASYNC_UNSAFE` set, Django lets such a function query on its own connection. The setting is documented as unsafe, and ADR-0016 still refuses writes inside a block.
- Two public names for functions and methods (`async_version_of`, `async_override`), because a method is found by its name and a function is not.

## Validation
- Differential (PostgreSQL, MySQL, MariaDB), beside Django's synchronous `delete()`: `SET(function)` with and without queries; handlers that filter, cascade, update, restrict, protect, do nothing, are lazy; a model with its own `delete()`; soft-delete
  QuerySets, through a cascade and a relation write; QuerySets and managers with their own `create()`, `update()` and the others: rows, results, errors, statements, signals.
- Unit: the order of classes for each name, missing marks, a second declaration, the note, the recording collector, what stays refused, cancellation inside an async handler.
