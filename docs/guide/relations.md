# Loading relations: `afetch()`

Reading a relation or a deferred field that `aq()` / `aobjects` did not load raises
`FieldFetchBlocked`. Load it with `afetch()`; afterwards plain attribute access works
([ADR-0010](../adr/0010-async-fetch-modes-afetch.md)):

```python
from asyncopation import AFETCH_ONE, AsyncFetch, AsyncObjects, afetch


class Book(models.Model):
    aobjects = AsyncObjects()
    afetch = AsyncFetch()  # optional: `await book.afetch("author")`
    author = models.ForeignKey(Author, on_delete=models.CASCADE)


books = await Book.aobjects.filter(published=True).alist()
author = await afetch(books[0], "author")  # the authors of every book in `books`: one query
books[1].author  # already loaded: no query, no error
profile = await afetch(author, "profile", mode=AFETCH_ONE)  # this author only
AsyncFetch.attach(User)  # `await user.afetch(...)` on a model you cannot edit

books = await Book.aobjects.only("id").alist()
title = await afetch(books[0], "title")  # every book's title: one query
author = await afetch(books[0], "author")  # loads the deferred `author_id` first: two queries
```

## One query for all of them

`await afetch(instance, name)` returns, or raises, what `instance.<name>` does in Django's fetch modes:

| `mode` | Django's | |
|---|---|---|
| `AFETCH_PEERS` (default) | `FETCH_PEERS` | loads the relation of every *peer* that lacks it, in one query |
| `AFETCH_ONE` | `FETCH_ONE` | loads it for this instance only |

**Peers** are the instances one query loaded and that are still alive: those of one `alist()`, of one
`select_related` level, of one earlier `afetch()`, or those the sync ORM loaded in `FETCH_PEERS`. An
instance without peers (an `aget()` result, an unpickled one, an MTI parent built from its child) loads its own.

What `afetch()` loads raises on lazy access too, and is peers again, so the next `afetch()` on those objects also
takes one query.

## What it loads

| `name` | Queries |
|---|---|
| a foreign key or one-to-one, in both directions of the one-to-one | one |
| a `GenericForeignKey` | one per content type among the peers, and one per `ContentType` row Django's cache does not hold |
| a deferred field, by name or attname (`"title"`, `"author_id"`) | one |
| a relation whose key column is deferred | two: the key, then the relation |
| anything already loaded or assigned | none |

Reverse foreign keys, many-to-many and `GenericRelation` raise `TypeError`: evaluate `aq(instance.<name>)` instead.

## When the row is gone

As in Django:

- **A foreign key:** alone, `DoesNotExist`. With peers the relation is cached as None: that
  read and the next ones raise `RelatedObjectDoesNotExist`, or give None if the foreign key is nullable.
- **A generic foreign key:** None, never `DoesNotExist`. A missing `ContentType` row raises `ContentType.DoesNotExist`; it is
  not created.
- **A deferred field:** `DoesNotExist`. A peer whose row is gone stays deferred.
- **An unsaved instance** raises Django's `AttributeError` for a deferred field.

## Details

- **Reloading a key alone** drops a cached relation that belongs to it, as Django's `refresh_from_db(fields=[...])`
  does: the author cached on a book whose `author_id` is reloaded.
- **`ContentType.objects.clear_cache()`** makes the next read of a loaded generic foreign key query again, which
  raises `SynchronousOnlyOperation` in a coroutine: call `afetch()` again.
- **Other tasks.** A relation another task caches, or a field value it writes, while the query runs is kept and returned.
  If the instance's key changes meanwhile, `afetch()` runs again for the new key. (A field reloaded for one
  instance refreshes the relation caches that depend on it, as in Django; the exact rules are in ADR-0010
  Decision 2.)
- **A cancelled `afetch()`** leaves relations and fields as they were. A key column it had already loaded stays loaded.
- **Your own code on the model.** A `refresh_from_db()` override is not called. A `from_db()` override that reads another
  deferred field after `super().from_db()` gets `FieldFetchBlocked`; `__init__` or a `post_init` handler that
  does gets `SynchronousOnlyOperation`, as with [`aq()`](reading.md).

## Not supported

These raise `NotImplementedError`:

- a related model whose base manager selects for update, when a query would load it, and a deferred field of such a model;
- a subclass of Django's relation descriptors that overrides `get_object`, `fetch_one`, `fetch_many` or
  `get_prefetch_querysets`. Another subclass works like its base class, without its own `__get__`;
- a subclass of `DeferredAttribute` that overrides `fetch_one`, `fetch_many` or `_check_parent_chain`. One that overrides
  `__get__` or `__set__`, as `FileDescriptor` does, is used as it is;
- a deferred key that is read through a descriptor class of your own;
- a deferred `ImageField` with `width_field` / `height_field`: its handler reads the dimensions synchronously.
