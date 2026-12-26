# Writing and deleting data

## Creating and saving

```python
from asyncopation import aq, asave

book = await Book.aobjects.acreate(title="Dune", author=author)
book.title = "Dune Messiah"
await asave(book)  # book.save()
await asave(book, update_fields=["title"])
await Book.aobjects.abulk_create([Book(title="a", author=author), Book(title="b", author=author)])
await aq(author.books).acreate(title="c")  # adds author=author, as author.books.create()

tag, created = await Tag.aobjects.aget_or_create(name="scifi")
book, created = await Book.aobjects.aupdate_or_create({"pages": 412}, title="Dune", author=author)
await Book.aobjects.filter(author=author).aupdate(price=F("price") * 2)  # the number of rows
await Book.aobjects.abulk_update(books, ["price"])
```

These are Django's `save()`, `create()`, `bulk_create()`, `get_or_create()`, `update_or_create()`,
`update()` and `bulk_update()` with the same arguments, results, statements, errors and `pre_save` / `post_save` signals ([ADR-0014](../adr/0014-async-writes.md)). `asave` is a function
because Django already defines `obj.asave()`, which saves in a thread on Django's own connection ([`AsyncModel`](#asyncmodel-djangos-spelling) replaces it). So do
`QuerySet.acreate()`, `aget_or_create()` and the others: use `aq(...)` or `aobjects`.

> **Warning.** Inside `async_atomic`, `obj.asave()`, `obj.adelete()`, `objects.acreate()` and `book.tags.aadd()` raise
> `TransactionEscapeError`: they would write outside the transaction
> ([transactions](transactions.md#djangos-own-methods-are-not-part-of-the-block)).

## `AsyncModel`: Django's spelling

```python
from asyncopation import AsyncModel


class Book(AsyncModel, models.Model):  # AsyncModel comes first
    title = models.CharField(max_length=200)


await book.asave()
await book.arefresh_from_db(fields=["title"])
await book.adelete()
```

The mixin replaces these three methods with Asyncopation's, with Django's arguments, so they use its connection and take part in
your `async_atomic` block. It adds no field and needs no migration. Managers stay as they are: use `aobjects` or `aq()`
([ADR-0019](../adr/0019-async-model.md)).

- **A model that overrides `save()`, `delete()` or `refresh_from_db()`** needs the `async def` version as well, in the same class or in
  one that derives from it. End it in `super()`, not in `asave(self)`, which would call it again; no decorator is needed. Every class that overrides one needs its own
  version, base classes too. Otherwise, and for a method that is switched off
  (`delete = None`), the method raises `NotImplementedError`, and `manage.py check` names the model
  (`asyncopation.W001`, `asyncopation.W002`).
- **A base class you cannot change** that overrides `save()` only: do its work in your `asave()` and decorate that with
  `@async_override`. The same works for `delete()` and `adelete()`.
- **Other code that calls `obj.asave()`** changes connection too. Inside Django's `transaction.atomic()`, and so in a `TestCase`, such a
  write is not part of that transaction ([testing](testing.md)).
- **A new model's migration** names `asyncopation.AsyncModel` as a base class. Edit it when you remove the package.

```python
class Article(AsyncModel, models.Model):
    def save(self, *args, **kwargs):
        self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    async def asave(self, *args, **kwargs):
        self.slug = slugify(self.title)
        await super().asave(*args, **kwargs)
```

## Reloading an instance

```python
from asyncopation import arefresh_from_db

await arefresh_from_db(book)  # book.refresh_from_db()
await arefresh_from_db(book, fields=["price"])
await arefresh_from_db(book, from_queryset=Book.objects.select_for_update())  # inside async_atomic
```

As in Django it reloads every field that is not deferred and drops the cached relations. A model that overrides
`refresh_from_db()` or `arefresh_from_db()` is refused: call its own method.

## Models that override `save()`

A model that overrides `save()` is refused with `NotImplementedError`: that method is synchronous,
and skipping it would lose what it does. Give the model its async twin, and `asave(obj)`, `acreate()`,
`aget_or_create()` and `aupdate_or_create()` call it:

```python
from asyncopation import asave_base, async_override


class Article(models.Model):
    def save(self, *args, **kwargs):
        self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    @async_override
    async def asave(self, *args, **kwargs):
        self.slug = slugify(self.title)
        await asave_base(self, *args, **kwargs)  # not super().asave(): Django's saves in a thread
```

`manage.py check` names the models with `aobjects` or `AsyncModel` that still need one (`asyncopation.W001`). An `asave()` without the decorator is refused, and so is a `save()` defined below the class whose
`asave()` it inherits. `AbstractBaseUser.save()` is supported as it is. A class that overrides an
internal step (`save_base()`, `_do_update()`, a base manager's `_update()`, ...) is
refused too. `delete()` works the same way: decorate an `async def adelete()` that calls `adelete_base(self)`, and `adelete(obj)` calls it. Both base functions are `super()`: when a class behind yours has a decorated
method too, they call that one. As in Django, `aupdate()`, `abulk_create()` and `abulk_update()` call no `save()` and send no
signals.

## QuerySet and manager classes with their own methods

The same decorator marks the async version of a QuerySet's or manager's own `create()`, `bulk_create()`, `update()`, `bulk_update()`,
`get_or_create()` or `update_or_create()`, and of a QuerySet's `delete()`
([ADR-0023](../adr/0023-declared-async-overrides.md)):

```python
from asyncopation import aq, async_override


class SoftDeleteQuerySet(models.QuerySet):
    def delete(self):
        return self.update(deleted_at=now())

    @async_override
    async def adelete(self):
        return await aq(self).aupdate(deleted_at=now())
```

`aq(qs).adelete()` calls it. So does every write that runs the method inside: `aclear()` of a generic relation, `aget_or_create()` for `create()`, a deletion that sets
a foreign key for `update()`. As in Django, a cascade does not call `delete()` of the QuerySets it reaches.

- **`aq(self)`** is `self`, and **`aq_base(self)`** is `super()`: where the synchronous method calls `super().create(...)`, call `await aq_base(self).acreate(...)`. It goes on behind
  the class the call is written in, with the next class that has an async version, and with Django's behaviour when none is left. A synchronous override in between that has no async version is refused with `NotImplementedError`, not skipped. `aq(self).adelete()` inside `adelete()` calls itself without end, and `super().adelete()` ends in Django's, in a thread.
- For a manager, `aq_base(self)` then goes on with the manager's QuerySet class, as `super().create()` does.
- That holds in a method of any name. Outside the classes, name the class to go on behind: `await aq_base(qs, behind=SoftDeleteQuerySet).adelete()` really deletes the rows, as `super(SoftDeleteQuerySet, qs).delete()` does.
  Without it the call raises `NotImplementedError`, because a version would be skipped. The same holds in a method under a decorator that hides it (one without `functools.wraps`, or `functools.partialmethod`). `asave_base()` and `adelete_base()` take `behind=` too.
- Only the write itself skips your version: `aq_base(self).filter(...)` is a normal `aq()` again.
- An override without a version is refused with `NotImplementedError` before anything is written, and so is a version in a base class of the one that overrides.
- All of this holds for [the methods that read](reading.md#queryset-classes-with-their-own-count-or-get), such as `count()` and `acount()`, too.

## Adding to a relation

`aq()` of a related manager has the async forms of Django's `add()`, `remove()`, `clear()` and `set()`
([ADR-0021](../adr/0021-related-manager-writes.md)):

```python
tags = aq(book.tags)
await tags.aadd(tag, 7)  # objects or primary keys
await tags.aremove(tag)
await tags.aset(Tag.objects.filter(name__startswith="sf"))  # a QuerySet is read asynchronously
await tags.aclear()
await tags.acreate(name="classic")  # creates the tag and adds it

# through_defaults: the other fields of the through model
await aq(person.clubs).aadd(club, through_defaults={"role": "member"})
await aq(author.books).aadd(book)  # a reverse foreign key: one UPDATE; bulk=False saves each book
```

They run Django's statements in Django's transactions, send `m2m_changed`, and work inside `async_atomic`. What differs:

- `aremove()` and `aclear()` of a reverse foreign key need a nullable key, as in Django (`AttributeError`). On a generic relation they delete
  the objects.
- **`m2m_changed` receivers always run inside a transaction**, also when you opened none. A synchronous receiver that writes with Django's ORM raises
  `TransactionEscapeError`, an `async def` one that queries raises `ConcurrentQueryError`, and the write is rolled back.
- **`acreate()`, `aget_or_create()` and `aupdate_or_create()` through a many-to-many manager are two transactions**, as in Django: the object, then its relation. A cancellation in between leaves the
  object without its relation. Put `async_atomic` around the call when that matters.
- Callables in `through_defaults` run on the event loop: they must not query.
- Refused with `NotImplementedError`, unless they have [an async version](#queryset-and-manager-classes-with-their-own-methods): a `through` model whose
  default manager overrides `bulk_create()` or `delete()`, a related model whose manager overrides `update()` or `delete()`, and `bulk=False` for a model
  that `asave()` or `adelete()` refuses.
- Keys of the given objects that are deferred are loaded in one query, and the write router is asked once per call.
- With `bulk=False`, a save or delete receiver cannot lazy-load a relation of an object that `aremove()` or `aclear()` read: use `afetch()`.

## What to know about writes

- **Signals.** Inside your own `async_atomic` block no `post_save` receiver can use the block's
  transaction, so the usual "create a profile for a new user" receiver does not work there. A synchronous
  one runs in a thread on Django's own connection: a write raises `TransactionEscapeError`, and a read does not see
  the uncommitted row. `aget_or_create()` and `aupdate_or_create()` open such a block themselves. An `async def` one runs in a task of its own, so its query raises
  `ConcurrentQueryError`. Do such work after `await asave(...)`, or in the model's `asave()` after
  `asave_base()`. Outside a block, write the receiver as an `async def` one that uses Asyncopation.
- **`Field.pre_save()` and `get_db_prep_save()` run on the event loop**, while the statement is built. A
  query, a transaction or an `on_commit()` on the database being written raises
  `CompileOnlyConnectionError` there. A new upload in a
  `FileField` is written to its storage by `pre_save()`, which blocks the loop: save the file in a thread
  first (`await asyncio.to_thread(obj.file.save, name, content, save=False)`).
- **Password validators** hear of a user's new password (`password_changed()`) on the event loop, after the
  row is saved. One that queries the database raises there.
- **Deferred fields** that the save reads are loaded with one query each, when Django would load them.
- **Cancellation.** A cancelled save of one row may still be committed by the server, while the instance
  looks unsaved. Use `async_atomic` when that matters. A multi-table save is rolled back.
- **`aget_or_create()` is safe against a concurrent creation only with a unique constraint** on what it
  looks up, as in Django: the `IntegrityError` of the slower task is followed by a second read. Inside your
  own `async_atomic` block on a connection configured for `REPEATABLE READ` or stricter (Django's default is
  `READ COMMITTED`) that read may not see the other task's row, and the `IntegrityError` is raised.
- **`aupdate_or_create()`** locks the row it finds until the end of its transaction, or of your
  `async_atomic` block.
- The objects these methods return raise on lazy access, like the ones `aq()` loads.

## Deleting

```python
from asyncopation import adelete, aq

deleted, per_model = await aq(Book.objects.filter(published=False)).adelete()  # qs.delete()
await Book.aobjects.filter(pages__lt=10).adelete()
await adelete(book)  # book.delete()
await adelete(restaurant, keep_parents=True)  # keeps the row of its parent model, Place
```

Both return `(total, {"app.Model": count, ...})`, follow every `on_delete` rule of the models they reach, send `pre_delete` /
`post_delete` and reset the pks, as in Django ([ADR-0013](../adr/0013-async-collector-and-adelete.md)). Django's own
`QuerySet.adelete()` and `Model.adelete()` still run in a thread.

As on a Django manager there is no `adelete()` on `Book.aobjects` or `aq(Book.objects)` themselves: filter first, or call `.all()`.

**The deletion is one transaction.** First the related rows are collected, which only reads; then the rows are deleted in
`async_atomic(savepoint=False)`, which joins a block of yours.

- What refuses the deletion (`ProtectedError`, `RestrictedError`, something unsupported) is raised before anything is written.
  When you catch it, your own block stays usable.
- When the deletion itself fails (a database error, an exception in a receiver) and you catch that inside your own block, the block
  raises `TransactionManagementError` at its end ([Transactions](transactions.md#errors-and-cancellation)).

### Signal receivers of a deletion

- **Synchronous receivers** run in a thread on Django's own connection, outside the deletion's transaction. A write there raises
  `TransactionEscapeError`, and the deletion fails and rolls back. When the receiver is meant to write on its own,
  [allow it](transactions.md#leaving-the-block-on-purpose), in the receiver or around `adelete()`: what it writes
  is then not rolled back, and it can wait for row locks the deletion holds (set `lock_timeout` or
  `innodb_lock_wait_timeout`). Django's `transaction.on_commit` runs at once there.
- **`async def` receivers** cannot query the database of the deletion through Asyncopation, nor call `on_commit`:
  `ConcurrentQueryError`. On another database they can, but all receivers of one signal share a context, so only one at a time can
  have an `async_atomic` block there ([details](transactions.md#coroutines-that-share-a-context)).
- The instances they get raise on lazy relation access: use `afetch()`. The instance you pass to `adelete(obj)` keeps its own
  fetch mode.

### Your own code in a deletion

**`on_delete=SET(function)`**, a function as the default of a `SET_DEFAULT` field, and `on_delete` handlers of your own are called on the event loop. One that does not
query works as it is. One that queries needs an async version, which is declared next to it:

```python
from asyncopation import async_version_of


def get_sentinel_user():
    return User.objects.get_or_create(username="deleted")[0]


@async_version_of(get_sentinel_user)
async def aget_sentinel_user():
    user, _ = await User.aobjects.aget_or_create(username="deleted")
    return user


class Comment(models.Model):
    author = models.ForeignKey(User, on_delete=models.SET(get_sentinel_user))
```

The model and its migrations do not change, and Django's own `delete()` goes on using the synchronous function.
Without the declaration the query raises `SynchronousOnlyOperation`, with a note that names the function; nothing is deleted then.

A handler gets Django's arguments, and its async version the same ones:

```python
def protect_published(collector, field, sub_objs, using):
    handler = models.PROTECT if any(post.published for post in sub_objs) else models.CASCADE
    handler(collector, field, sub_objs, using)
```

- `sub_objs` is loaded already. Django's own handlers can be called from yours.
- `collector` only takes notes: `collect()`, `add_field_update()`, `add_restricted_objects()` and `add_dependency()` are carried out after your handler. So it cannot
  catch a `ProtectedError` they lead to, nor read `collector.data` after calling one of them. Everything else of Django's collector raises `NotImplementedError`.
- What an async version writes (the sentinel user) stays when the deletion fails afterwards, as in Django. Open `async_atomic` around the deletion to undo both.
- Do not catch `Exception` around the query of a synchronous function: that hides the missing declaration.

### What is refused

`NotImplementedError`, before anything is written:

- **a model that overrides `delete()`, or a QuerySet class that overrides `delete()` (a soft delete)**, without
  [an async version](#queryset-and-manager-classes-with-their-own-methods). Skipping the override would delete the rows for good;
- a related model whose base manager's QuerySet overrides `update()` without one, when the delete sets its foreign key;
- a QuerySet class that overrides `_raw_delete()`, also of a related model whose rows would be deleted without loading them;
- a `SET()` function, default or handler that is an `async def` itself: Django would never await it. Use `@async_version_of`;
- a third-party generic relation with its own `bulk_related_objects()`.

### Differences from Django

- `prefetch_related()`, `.defer()` and `.only()` on the deleted QuerySet are ignored. Django runs the prefetch queries and
  discards them.
- Parents of a multi-table child that were not loaded are read in batches from the database of the delete. Django reads
  each one from the read router's.
- An instance in Django's `FETCH_RAISE` mode can be deleted; its `obj.delete()` may raise `FieldFetchBlocked`.
- A related model that reads fields while an instance is built (a `post_init` receiver, an `__init__` or `from_db` override) is loaded
  whole, and so are the objects of a `ProtectedError` or `RestrictedError`: reading them runs no query.
- A missing `ContentType` row raises `ContentType.DoesNotExist` before anything is deleted. Django creates it.
