# ADR-0023: Declared async versions of a project's own save, delete and `on_delete` code

- Status: Accepted
- Date: 2026-12-25
- Deciders: maintainer (@devgyurak) - the feature was asked for on 2026-12-25; the text is written under the maintainer's
  standing instruction of 2026-12-22 and its acceptance was given by the maintainer on 2026-12-25
- Architect review: APPROVE WITH CHANGES (2026-12-25), 12 required changes, all applied: the order of the layers and what `aq_base()` skips; what a base implementation calls inside; the rules of
  the recorder; functions that answer an awaitable; what may be declared; the wording of what stays written; where a query is not loud; `SET_DEFAULT` with a function; the base implementations refuse to skip
  another class; the contract of `Await`; `bulk=False`; the marks below
- Amends: [ADR-0006](0006-public-api-attachment.md) Decisions 1 and 2 (four more public names, one of them instead of `asave_override`),
  [ADR-0007](0007-sans-io-ports-and-django-boundary.md) Decisions 1 and 3 and Consequences (the request `Await`; `SET(function)` and custom handlers run),
  [ADR-0008](0008-compile-only-wrapper-reachability.md) Decision 2 (functions and handlers of a deletion run outside the scope),
  [ADR-0013](0013-async-collector-and-adelete.md) Decisions 1, 4, 5, 6, 7 and 10 (what is refused while deleting, and where code of the project runs),
  [ADR-0014](0014-async-writes.md) Decisions 1, 2, 3 and 12 (`async_override` for every write; versions of QuerySet and manager classes; a core can await code of the project),
  [ADR-0019](0019-async-model.md) Decisions 3, 4 and 6 (`adelete(obj)` calls a model's own `adelete()`),
  [ADR-0021](0021-related-manager-writes.md) Decisions 5 and 8 (a relation write calls a declared version)
- Amended: 2026-12-26 (#147, PR #150) - Decision 1 (the mark is taken on the read methods too), Decision 4 (`get()` of `get_or_create()` is called like the others) and the new Decision 11 (read methods), which amends [ADR-0006](0006-public-api-attachment.md) Decisions 1 and 2, [ADR-0010](0010-async-fetch-modes-afetch.md) Decisions 5, 6 and 8, [ADR-0013](0013-async-collector-and-adelete.md) Decision 9, [ADR-0014](0014-async-writes.md) Decisions 2 and 6, [ADR-0019](0019-async-model.md) Decision 5, [ADR-0020](0020-declared-queries.md) Decision 8 and [ADR-0021](0021-related-manager-writes.md) Decision 6; written under the maintainer's standing instruction of 2026-12-22; approved by: maintainer (@devgyurak), 2026-12-26 (approval of the texts of PR #149 and PR #150 before the merge of #150); architect verdict: APPROVE WITH CHANGES (architect review 2026-12-26, required changes applied)
- Amended: 2027-01-02 (#195, PR #204) - Decision 11 (`manage.py check` warns about the overrides that are skipped without an error; `_prefetch_related_objects()` and a manager's `aiterator()` are two more of them); approved by: maintainer (@devgyurak), 2027-01-02 (confirmed in the session that wrote PR #204); architect verdict: APPROVE WITH CHANGES (architect review 2027-01-02, required changes applied)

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

   - It replaces `@asave_override`, which was never released. It takes the names Asyncopation calls and no other (`TypeError`): `asave`, `adelete` of a model; `acreate`, `abulk_create`, `aupdate`, `abulk_update`,
     `aget_or_create`, `aupdate_or_create`, `adelete` of a QuerySet class, and the first six of those of a manager class. *Amended 2026-12-26 (#147, PR #150): and the read methods of Decision 11, of both.*
   - The rule is that of ADR-0014 Decision 2: within one layer (Decision 2) the nearest `a<name>()` counts, it must be marked, and no class below it may define `<name>()`. Otherwise the call is refused with
     `NotImplementedError` when it is made, before a coroutine exists (*amended 2026-12-26 (#147, PR #150): a read is refused when it is awaited, Decision 11*). The mark is what is tested, not whether a function is a coroutine function.
   - The version is called with the arguments that were given, and its result is returned as it is.
2. **Layers.** A write goes through the layers in Django's order, and each has a version of its own or none:
   1. the related manager Django generates: Asyncopation's port, which resolves the alias and adds the relation to the arguments (ADR-0014 Decision 3, ADR-0021);
   2. the manager class of the project. The methods Django copies from a QuerySet class onto a manager are not its own. The version gets, as `self`, the manager (a related one on the write alias). The
      manager of a generic relation passes it by for `create()`, `get_or_create()` and `update_or_create()`, because Django's calls `super().using(db).create()`, which is the QuerySet's;
   3. the QuerySet class;
   4. the port of Django's method.

   `aq(queryset)` starts at the third. `Model.adelete()` and `Model.asave()` have one layer, the model.
3. **The base functions are `super()`**, for the place where the synchronous method calls `super().<name>()`:
   - `asave_base(obj, ...)`, and new `adelete_base(obj, *, using=None, keep_parents=False)`, for a model; `aq_base(queryset_or_manager)` for the other classes. `aq(self)` is `self`;
   - they go on **behind the class the call is written in**: the next class of the layer with an `a<name>()` runs, and the port when none is left. `aq_base(manager)` then goes on at the QuerySet class of `manager.get_queryset()` (which is therefore
     called again), never at the relation again. The class is found as `super()` finds it, by the place in the source and not by what is running: the code of the calling frame is looked up in the functions of the object's classes, functions inside
     of methods and methods under a decorator that keeps `__wrapped__` included (a class that wraps a method of another one, for its signature, did not write it; a decorator that is a class, such as `functools.partialmethod`, is not looked into: `behind=` serves there). The name of the method does not matter: `aq_base(self).aupdate()` in `adelete()` is `super().update()`. One function that several classes hold counts for the last of them;
   - **`behind=ThatClass`** names it instead, as `super(ThatClass, obj)` does. A call that is written in none of the classes and names none is refused when they have a version, and so is one in methods that one factory made for several of them;
   - all of them raise `NotImplementedError` when they would skip a `<name>()` that no version stands for, among the classes between the caller and the next version. A version stands for one override: that of its own class, or of the nearest class it derives from,
     and **only while it runs**: a method of another name (`aretire()` that calls `aq_base(self).adelete()`), and a call with `behind=`, go on behind their class, and an override there needs a version there. Which versions run is read from the calls that wait
     for the base function; a version in front that awaits it in another task (`asyncio.wait_for()`, a task group) is not seen, and an inherited override that only it stands for is refused. **An override in front of the caller**, which Python has gone past to reach
     the version (`obj.adelete()` of a subclass that overrides `delete()` only), needs a version too, its own or one in front of it, whatever runs. **`asave()` is the exception**: a marked
     one stands for every `save()` behind it that has no version (ADR-0014 Decision 2, ADR-0019 Decision 3), because a `save()` of another package has no other way out. `asave_base()` still goes on to a marked `asave()` behind it;
   - an unmarked `a<name>()` behind the caller is refused, except in a class that derives from `AsyncModel`, whose methods end in the mixin's: there `super().asave()` and `super().adelete()` are the base implementation too (ADR-0019). In every other class
     `super().a<name>()` ends in Django's own, which runs in a thread;
   - only the write that is called goes on behind the caller: `filter()` and the like return a normal `aq()`, and the writes that a port runs inside are Decision 4's;
   - `aq_base(manager)` has no `adelete()`, as `aq(manager)` has none;
   - a version that calls `aq(self).a<name>()` or `adelete(self)` calls itself.
4. **Inner calls.** Django's `get_or_create()` calls `self.create()`, `update_or_create()` calls `self.get_or_create()`, and `bulk_update()` calls `self.update()` per batch, all of the QuerySet class. The ports call the
   declared versions there, and refuse an override without one before the first statement. `get()` stays Asyncopation's: a QuerySet class that overrides it is refused by the two methods that call it.
   *Amended 2026-12-26 (#147, PR #150): `get()` too is called through its declared version, and refused without one.*
5. **Custom handlers** are called on the event loop in the collect phase, with `(collector, field, sub_objs, using)`.
   - `sub_objs` is loaded already, with every field, unless the handler has `lazy_sub_objs`.
   - `collector` is a recorder. `collect()`, `add_field_update()`, `add_restricted_objects()` and `add_dependency()` have Django's signatures, and are carried out in their order when the handler is done, also when it raised:
     Django has collected by then too. The objects are taken as they are at the call (a generator too, for which Django raises `TypeError`). Reading `data` is allowed until the first call and raises afterwards, because Django's would have changed. `using` and `origin` can be read. Everything else raises
     `NotImplementedError`, and so does the recorder (`RuntimeError`) once the handler returned.
   - Consequences to know: queries of a recorded call run after the handler, and a handler cannot catch the `ProtectedError` that Django's `CASCADE` of its rows would raise.
   - Django's own handlers work with it, so a handler can end in `CASCADE(collector, field, sub_objs, using)`. `CASCADE` reads one constant of `connections[using].features`; nothing connects.
6. **Functions**: that of `SET(function)`, called as often as Django calls it (once per batch that has rows), and that of the `default` of a `SET_DEFAULT` field, whose result goes through `ForeignKey.get_default()`'s rule: an object becomes its key.
   (A field class with a `get_default()` of its own is refused when the function has a version.)
   All code of this and the previous decision runs outside `compile_scope`.
7. **`@async_version_of(function)`** declares the async version of a function or a handler, which is then awaited in its place:

   ```python
   def get_sentinel_user():
       return User.objects.get_or_create(username="deleted")[0]


   @async_version_of(get_sentinel_user)
   async def aget_sentinel_user():
       user, _ = await User.aobjects.aget_or_create(username="deleted")
       return user
   ```

   - The model keeps `on_delete=SET(get_sentinel_user)`, so migrations and the synchronous ORM do not change. The version has the arguments of the synchronous one. The declaration must be loaded with the model: it belongs next to the function. A factory that
     makes handlers declares inside the factory.
   - A function can have one version (`TypeError` for a second one; a module that is loaded again may repeat its own). Django's own functions are refused, with the place where the declaration belongs: for `SET(function)` it is the function inside.
   - A function or handler that answers an awaitable is refused, however it is written (`async def`, a lambda, `functools.partial`, an object with an `async def __call__`): Django would never await it.
8. **`update()` of a related QuerySet class**, which `Collector.delete()` calls for rows that were not loaded, is called through its version, inside the transaction of the delete. A class without one is refused in the collect phase, before any write. So are the
   `update()`, `delete()` and `bulk_create()` that a relation write runs (ADR-0021): a declared version is called. With `bulk=False`, a generic relation calls `adelete(obj)` and a reverse foreign key `asave(obj)`, each the model's own version.
9. **Still refused**, with no way out where none is named:
   - overrides of Django's internal steps that a port replaces: `save_base()`, `_save_table()`, `_do_update()` and the like of a model, `_insert()`, `_batched_insert()`, `_raw_delete()` of a QuerySet class. A version of the outer method that does the whole
     work itself is the way out, except for the `_raw_delete()` of a class that a cascade reaches;
   - a field with its own `bulk_related_objects()`.
10. **`Await(call)`**, a request of both runners. `call` is a callable without arguments; the runner awaits its result in the task of the run, outside any `compile_scope`, and answers with the result. An error is thrown into the core; a cancellation closes the core.
    In the collect phase the run holds no connection while it waits, unless the caller has a block open, whose connection the awaited code then uses. In the delete phase it runs inside `Atomic`: it sees the uncommitted rows, and an error or a cancellation rolls the
    delete back. ADR-0014 Decision 12 rejected such a request because `get_or_create()`, the only case then, reads better as a coroutine. Here the call is deep inside a recursion that is compared with Django's request by request, and which must not become a coroutine.
11. **Read methods** (*added 2026-12-26 (#147, PR #150)*). `aget`, `afirst`, `alast`, `aearliest`, `alatest`, `acount`, `aexists`, `acontains`, `aaggregate`, `ain_bulk` and `aexplain` follow Decisions 1 to 4. Django's `acount()` calls `count()` of the QuerySet class
    in a thread; 0.1.0 skipped it, and the result could be wrong without an error.
    - An override without a version is refused with `NotImplementedError` when the call is awaited (these methods are coroutines), before its statement (`afetch()` may have loaded a nested key or a ContentType by then). `aiterator()`, `alist()` and `async for` are left out: Django's `aiterator()` does not call an overridden `iterator()` either.
    - **Still skipped without an error**, as in 0.1.0: an override of `_fetch_all()` or `__iter__()`, which Django reaches from every method that reads rows, a QuerySet class's own `aiterator()` or `__aiter__()`, which Django's caller runs and `aq()` does not look at, a method set on a QuerySet *instance*, and one that a library patches onto Django's `QuerySet` class itself. Refusing the first would refuse every read of a class that changes the rows only in some cases (django-simple-history's `as_instances()`). The guide lists them.
      *Amended 2027-01-02 (#195, PR #204): `manage.py check` warns about the ones that a class shows, `asyncopation.W004`. The list is longer by two: `_prefetch_related_objects()`, which `_fetch_all()` calls, and an `aiterator()` that a **manager** class defines itself, which
      Django's caller runs. For each manager of a model with `aobjects` and of an `AsyncModel` the check looks at the class of its QuerySets, which a `get_queryset()` of the project is called for; when that raises, at the QuerySet class of the manager class, if it has one (from `from_queryset()` or `as_manager()`). One that queries does so during `manage.py check` as well, as when Django builds a `ModelForm`. It is a warning and not the refusal,
      for the reason above, and run time does not change. It does not see a model without `aobjects` that `aq()` or a prefetch reads, a manager that a descriptor makes on access (django-simple-history's `history`, the example above), a method of an instance, a patched `QuerySet`, or a class that
      `get_queryset()` returns only later. The methods are skipped for the rows of a query. Once the rows are loaded, `__iter__()` and `_fetch_all()` still run where code loops over the QuerySet: a loop of the project over a prefetched relation, a nested prefetch over one that is loaded, and `adelete()` over the rows that it read.*
    - **Inner calls** as Django's: `contains()` calls `exists()` unless the rows are cached, `earliest()` and `latest()` call `get()`. So do `afetch()`, `arefresh_from_db()` and a save that reads a deferred field (except an `ImageField` with dimension fields, next item), which call `get()` of the base manager, and `in_bulk()` for a
      deferred field of several peers. A `DoesNotExist` of the version is raised as it is, after the re-check of ADR-0010 Decision 8. The internal step `_earliest()` stays refused, and so do the `exists()` and `aggregate()` that a save calls on the base manager, with a declared version too (ADR-0014 Decision 2). An unmarked `aget()`, `aexists()` or `ain_bulk()` without a synchronous override is not in the way of these inner calls, because Django calls `get()` there; one that hides the declared version of a class behind it is refused, and so is an unmarked `acreate()`, `aupdate()` or `aget_or_create()` in the inner calls of the writes (Decision 1). Called directly it is refused, because Django would call it.
    - **Deferred keys** that a prefetch, a delete, a relation write or `abulk_update()` reads, and the deferred `ImageField` with dimension fields of a save, are loaded with one query, where Django, in its default fetch mode, calls `get()` for each object. A base manager whose class has a `get()` or a declared `aget()` of its own is therefore refused there, with or without a version.
    - **A manager class** has a layer only when it defines `a<name>()` itself: Django's `Manager.acount()` is the QuerySet's and does not call a `count()` of the manager, so that one is left out without an error, as in Django (but refused below a class whose declared `acount()` it inherits: the two would disagree).
    - A **declared query** (ADR-0020) cannot call a method per evaluation: `aget()` and `afirst()` of one whose QuerySet or manager class has such a method or version are refused, and name `aq(queryset)`.
    - **No cache.** Every call compares the attributes of the class with Django's (two to six of them; 0.1 to 0.3 microseconds, and nothing but one comparison for a plain `QuerySet`). A class that is patched after its first query is noticed.
    - Rejected: a warning instead of the refusal of an overridden read method, which leaves the wrong result; and to run the synchronous override on the event loop, which works for one that does not query and fails for `super().count()`.

**What queries without a declaration** raises Django's `SynchronousOnlyOperation`, or `FieldFetchBlocked` for a deferred field, with a note that names the function and `@async_version_of`. Nothing of the deletion was written by then. What an earlier async
version wrote (a sentinel row) stays, unless the caller opened a block, as with Django.

It is **not loud** in four cases: the function catches `Exception` itself; it queries in a thread of its own; it answers from a cache that is warm by chance (`ContentType`, a loaded relation); `DJANGO_ALLOW_ASYNC_UNSAFE` is set, when Django queries on its own
connection (ADR-0016 still refuses its writes in a block).

## Rejected: other ways to find the caller of a base function
- **Run the port at once** (the first version of this change). Of two classes with a version each (`Audited(Soft)`) the second was skipped without a word: a soft delete became a `DELETE`.
- **The version that is running**, kept in a `ContextVar` (the second). It is right while the call stands in the body of a version, and wrong elsewhere: a method `aretire()` of a subclass, or a hook that the parent's version calls, skipped the
  parent's soft delete, and a helper of the parent called by a subclass's version did not reach the port.
- **The class as an argument that is always needed.** Safe, but `await asave_base(self, behind=Article)` in every method, where `super().save()` needs nothing. It stays the way for code that belongs to no class.

## Consequences
- `on_delete=SET(get_sentinel_user)`, Django's documented idiom, needs five lines; `SET(function)` without a query needs none.
- A synchronous function of the project runs on the event loop and blocks it as long as it computes; ADR-0014 accepts the same for `pre_save()` and `full_clean()`.
- An override that ADR-0013 and ADR-0014 refused now has a way out that is checked: whatever would be skipped is still refused, except a `save()` behind a marked `asave()` (Decision 3).
- The handler API is a subset: a handler that inspects what it collected must be written differently, and says so when it runs.
- Two public names for the declaration (`async_version_of`, `async_override`), because a method is found by its name and a function is not.

## Validation
- Differential, unit (`tests/unit/deletion/test_collect_core.py`): the collect core beside Django's `Collector` over the same rows, for handlers that cascade, protect, restrict, split their rows, are lazy, or collect and then raise, and for `SET(function)` and
  function defaults: requests, plan and errors.
- Differential, live (`tests/integration/deletion/test_own_code.py`; PostgreSQL, MySQL, MariaDB), beside Django's synchronous `delete()`: `SET(function)` that reads, creates or fails; a function default that answers an object; handlers with and without a version;
  an own `update()` reached by `SET_NULL`; soft-delete QuerySets and models, through a cascade and through relation writes: rows, results, errors, signals, statements. What a version wrote stays, or is rolled back with the caller's block.
- Unit: the layers for each entry and each method, and classes with a version each, one behind the other (`tests/unit/writes/test_versions.py`); declarations, awaitables, notes and the recorder (`tests/unit/deletion/test_own_code.py`); `Await` on both runners, with an error and a cancellation
  (`tests/unit/engine/test_await_request.py`).
- Read methods: unit (`tests/unit/query/test_own_reads.py`), and beside the synchronous ORM on the three databases (the `own-` cases of `tests/integration/test_read_methods_differential.py`).
- Drift: the signatures of the four `Collector` methods, `lazy_sub_objs`, and the pins of the ported functions.
