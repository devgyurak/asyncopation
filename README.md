# Asyncopation

> **Status: pre-alpha.** The PostgreSQL and MySQL/MariaDB lifecycle (`INSTALLED_APPS`, `setup()` / `close()`, `LifespanApp`, the driver registry) and `asyncopation.testing` are usable, and `aq(qs)` (`alist` / `aget` / `afirst` / `acount` / `aexists` / `async for`) and the manager-level `aobjects` (the same evaluators except `async for`, plus async manager methods) read data on PostgreSQL, MySQL and MariaDB, including `aq()` of related managers (generic relations after `asyncopation.aprime_content_types()`), `afetch()` loads forward and generic foreign keys, one-to-ones, reverse one-to-ones and deferred fields of the instances they return, `asyncopation.observe()` reports every query to synchronous observers, `asyncopation.intercept()` wraps statements in an async chain, `asyncopation.testing.assert_num_queries()` counts them in tests, `async_atomic` / `on_commit` run transactions with savepoints and commit hooks on PostgreSQL, MySQL and MariaDB, `asave(obj)` / `acreate()` / `aget_or_create()` / `aupdate_or_create()` save with Django's signals, `aupdate()` / `abulk_create()` / `abulk_update()` write many rows, and `aq(qs).adelete()` / `adelete(obj)` delete with Django's cascade rules; many-to-many writes (`aadd()`, `aset()`) and `raw()` are not implemented yet. See the [plan](docs/design/plan.md).

Truly asynchronous execution for the Django ORM. Django still builds the SQL; Asyncopation
executes it on native async drivers (psycopg3 for PostgreSQL, asyncmy for MySQL/MariaDB)
instead of hopping to a thread with `sync_to_async`.

| | |
|---|---|
| PyPI | `django-asyncopation` |
| import | `asyncopation` |
| Requires | Python 3.12+, Django 6.1, asgiref 3.13+, ASGI |
| Name | *syncopation* (an off-beat rhythm) + *async*; a nod to Django Reinhardt |

```python
books = await Book.aobjects.filter(published=True).alist()  # native async I/O
await books[0].afetch("author")  # loads authors for all peers in one query
```

Translations: [Korean](README-KO.md)

## Setup

Add the app, so that `AppConfig.ready()` configures the async drivers from `DATABASES`, and wrap
the ASGI application so that the pools are opened at startup and closed at shutdown
(`LifespanApp` consumes the `lifespan` scope and does not pass it on; Django's ASGI handler cannot
handle it):

```python
# settings.py
INSTALLED_APPS = ["asyncopation", ...]

# asgi.py
from asyncopation.connection.asgi import LifespanApp
from django.core.asgi import get_asgi_application

application = LifespanApp(get_asgi_application())
```

Scripts and tests call `await asyncopation.setup()` and `await asyncopation.close(timeout=10)`
themselves. Using a database before `setup()` (the query path, e.g. `alist()`) opens its pool once, lazily, with a logged
warning that recommends the lifespan wrapper. `setup()` opens every database whose engine is
supported (`django.db.backends.postgresql` and `django.db.backends.mysql`, which covers MySQL and MariaDB) and skips the others.

To combine the pools with other startup/shutdown work, call `setup()` / `close()` from your own
lifespan handler instead of wrapping the app:

```python
from contextlib import asynccontextmanager

import asyncopation


@asynccontextmanager
async def lifespan(app):  # e.g. Starlette(lifespan=lifespan)
    await asyncopation.setup()
    try:
        yield
    finally:
        await asyncopation.close()
```

**In tests**, a test runner creates the test databases after `ready()` and renames `NAME`. Call
`asyncopation.configure()` once they exist (for example in a session fixture right after
`setup_databases`); until then opening a driver fails with `ImproperlyConfigured` instead of
connecting to the original database.

## Reading data

`aq()` wraps any QuerySet or Manager; chain it as usual and await the evaluation. Evaluation is
asynchronous end to end: Django builds the SQL, a native async driver runs it.

```python
from asyncopation import aq

books = await aq(Book.objects.filter(published=True).order_by("title")).alist()
book = await Book.aobjects.aget(pk=1)  # with `aobjects = AsyncObjects()` on the model
how_many = await Book.aobjects.filter(published=True).acount()
titles = await aq(Book.objects.values_list("title", flat=True)).alist()
```

`aq()` wraps a clone of the QuerySet you pass (the one exception is a QuerySet whose result cache is
already filled, which `alist()` only reads: a prefetched related manager, or a stored one that a user-defined method returns), so `alist()` fills the wrapper's own cache and never
yours: a QuerySet kept in a class attribute does not return stale rows to later requests. This holds for combinations too (`aq(Book.objects.none()) | qs`, `.union(qs)`, where Django returns `qs` itself): the result is a clone, and a user-defined chaining method must return a new QuerySet. A wrapper nested inside an argument (`Prefetch(queryset=aq(...))`, a list, a `Q`) is not unwrapped and is unsupported: pass its `.queryset`. Keep the wrapper on the left of `|`, `&` and `^`: `QuerySet | aq(...)` runs Django's operator, which never defers to the wrapper, and returns a plain QuerySet that does not get the raising fetch mode of `aq()`. Wrapping a QuerySet whose cache is already filled (a prefetched related manager, a QuerySet evaluated synchronously) keeps that cache's instances in their original fetch mode, which may lazy-load synchronously (it is not the raising mode of `aq()`). A
Manager's own fresh QuerySet is used directly (`Manager.get_queryset()` is assumed to return a
fresh QuerySet, as Django's and related managers do). `aq()` and `aobjects` apply a raising fetch mode: touching an
unloaded relation or a deferred field raises
`FieldFetchBlocked` (Django's message, plus a note naming `afetch()`) instead of querying synchronously.
An instance gets this mode only once it is constructed (Django's `from_db()` sets it after `__init__`):
code in `__init__`, in a `pre_init` / `post_init` handler or in a `from_db()` override before
`super().from_db()` returns sees Django's default `FETCH_ONE`, so a lazy access there raises
`SynchronousOnlyOperation` on the event loop, where the sync ORM queries.
The mode is Django's `FETCH_RAISE` that also tracks peers, like `FETCH_PEERS` (internal: `FETCH_RAISE_PEERS`, ADR-0010):
the instances one query loads share a peers list, so `afetch()` (below) loads a relation for all of them in
one query. Instances pickle the mode as a reference to `asyncopation._django.fetch_modes`, so unpickling them needs
Asyncopation installed. A QuerySet you pass in Django's `FETCH_RAISE` is cloned into that mode. Synchronous evaluators (`list(aq(qs))`,
`aq(qs).get()`, `len(...)`, `aq(qs).iterator()`, a slice with a step such as `aq(qs)[::2]`) raise
`asyncopation.SyncEvaluationError`. `raw()` raises `NotImplementedError` (it would return an unwrapped
`RawQuerySet`), and so would an `a*` method that a later Django adds, until Asyncopation has it. A `QuerySet` that cannot match (`.none()`, `pk__in=[]`) runs no statement, but the
read API still opens the alias's pool first (ADR-0004).
The read API on PostgreSQL, MySQL and MariaDB is `alist()`, `aget()`, `afirst()`, `alast()`, `aearliest()`, `alatest()`,
`acount()`, `aexists()`, `acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()`, `aiterator()` and `async for`,
with `select_related()` and `prefetch_related()`. Related managers: see below.

`async for` over an `aq()` QuerySet loads every row first and keeps them, as Django does. `aiterator()`
reads `chunk_size` rows at a time from the server and keeps none:

```python
import contextlib

async with contextlib.aclosing(aq(Book.objects.all()).aiterator(chunk_size=500)) as books:
    async for book in books:
        ...
```

- It holds one connection until the iteration ends. `aclosing` releases it at once when you leave
  the loop early; without it the event loop closes the generator some time later.
- A query in the loop takes a second connection from the pool. A pool where every connection is held by
  such a loop makes those queries wait until the pool's timeout: keep `max_size` above the number of
  loops that run at once.
- Inside `async_atomic` there is only the transaction's connection, so a query in the loop raises
  `ConcurrentQueryError`. With `prefetch_related()` there, `aiterator()` instead fetches all rows
  before the first chunk and keeps them until the end (their instances are still built a chunk at a
  time), and other queries can run in the loop. A nested block that ends closes a stream started in
  it; the rows fetched for `prefetch_related()` can still be read in the outer block.
- `prefetch_related()` and `afetch()` load relations for one chunk at a time.

`ain_bulk(field_name=...)` selects a `field_name` that `defer()` / `only()` left out together with the
rows, where Django loads it with one query per object. A relation as the key (`author`)
is not loaded for you (`FieldFetchBlocked`): add `select_related("author")`, or use its column (`author_id`).

`prefetch_related()` takes what Django's does: names, nested lookups, `Prefetch` objects with a
QuerySet (sliced ones too) and `to_attr`, `GenericPrefetch`, and every relation (foreign keys and
one-to-ones both ways, many-to-many, generic foreign keys and generic relations), and runs Django's
statements:

```python
authors = await Author.aobjects.prefetch_related(
    "books__tags",
    Prefetch("books", Book.objects.filter(published=True), to_attr="published"),
).alist()
[book.title for book in authors[0].published]  # no query
```

What differs from the sync ORM: keys deferred with `only()` / `defer()` are loaded with one query for
all the rows instead of one per row; the loaded objects raise on lazy access like every other object
Asyncopation loads (`await obj.afetch(...)`), whatever `fetch_mode()` the `Prefetch` QuerySet asks
for; and when the prefetch fails or is cancelled, the next `alist()` runs the whole QuerySet again. A
prefetcher of your own (an attribute with a `get_prefetch_querysets` method) and a subclass of
Django's related descriptors that overrides what builds its manager raise `NotImplementedError`.
Outside an evaluation (`prefetch_related_objects()`) there is no async function yet.

Some Django deprecation warnings raised through `aq()` or `aobjects` point at an Asyncopation file
instead of your line: `select_related()` without arguments, a `%` in a column alias, JSONField
`exact=None` and a `from_db()` override without `fetch_mode`. For the first two, a QuerySet or
manager method of your own that makes the deprecated call is not affected; the warning points at
it, as in Django. The message and the category are Django's. When you turn these warnings on
(`-W default`, `python -X dev`), every call site shares that one location, so the warning is shown
once per process (once per model for the `from_db()` one) instead of once per call site, and a
`filterwarnings` rule scoped to your module does not match it. Filter by message or category
instead, and run with `-W error` to get a traceback that includes your line. This is a known
limitation (ADR-0006 Decision 2, #84).
Instances of such a `from_db()` override still get the raising fetch mode through `aq()` and
`aobjects`, replacing a mode the override sets itself, so a lazy access raises `FieldFetchBlocked`
(the sync ORM leaves them in `FETCH_ONE`). An override that accepts `fetch_mode` must pass it on to
`super().from_db()`; otherwise its instances stay in `FETCH_ONE`, as in Django.

### `aobjects`: the manager level

A model that declares `aobjects = AsyncObjects()` (a third-party one gets it with
`AsyncObjects.attach(Model)`) has a manager-level object next to `objects` (ADR-0009). It is not a
Django `Manager` and never replaces `objects`. It is bound to the model's default manager and
behaves like it:

- QuerySet methods return an `AsyncQuerySet` (`Book.aobjects.filter(...)`, a custom QuerySet's
  methods), and so do methods defined only on the manager (`Book.aobjects.published()`).
  `Book.aobjects.all()` follows the manager's `all()` override, as `Book.objects.all()` does.
- The evaluators are there: `await Book.aobjects.aget(pk=1)`, `alist()`, `afirst()`, `acount()`,
  `aexists()`. Each call runs its own query, as on a manager.
- What a manager cannot do needs `.all()` first: slicing (`Book.aobjects.all()[:20]`), `|` / `&` /
  `^`, `.queryset` and `async for`.
- `Book.aobjects.db_manager("replica")` keeps your subclass, and `aq(Book.aobjects)` is a fresh
  `AsyncQuerySet`.
- Coroutines and async generators that a Django manager defines (`UserManager.acreate_user`,
  `aget_by_natural_key`) raise `NotImplementedError`, because they run on `sync_to_async` (a
  thread). So does a manager method that returns a coroutine or an async generator.
- Manager or QuerySet methods that query synchronously (`create_user`, `get_by_natural_key`,
  `return self.first().title`) still raise `SynchronousOnlyOperation`.

Write async manager logic on a subclass. It reaches the QuerySet API through `self` and does its
I/O with the evaluators, so there is no thread hop:

```python
from asyncopation import AsyncObjects


class BookAsyncObjects(AsyncObjects):
    async def apublished_by(self, author):
        return await self.filter(author=author, published=True).alist()

    async def aget(self, *args, **kwargs):  # evaluators can be overridden
        return await super().aget(*args, **kwargs)


class Book(models.Model):
    aobjects = BookAsyncObjects()  # third-party model: BookAsyncObjects.attach(Book)
```

Things to know about subclasses:

- `self.model` is the class the object was read from (a child or a proxy model binds its own), and
  `model` and `name` cannot be redefined (`TypeError`).
- Names starting with `_asyncopation_` are reserved for the binding machinery. This is not
  checked, so do not define such names on a subclass.
- `super()` reaches only what `AsyncObjects` defines (the evaluators). It does not reach proxied
  names. Call the manager's own method with `super().__getattr__("published")(...)`, or a QuerySet
  method with `aq(self).filter(...)`.
- An evaluator override applies to the manager-level call only. `Book.aobjects.filter(...).aget()`
  and `aq(Book.aobjects).aget()` go to the `AsyncQuerySet` and bypass it, just as overriding
  `Manager.get` does not change `Book.objects.filter().get()`. An override used for access control
  must cover the chaining methods too.

An async `create_user` is a subclass method such as
`return await self.acreate(username=username, password=make_password(password))`. `make_password`
hashes on the event loop, blocking it for the hash's CPU time.

`aobjects` does not refuse a swapped-out model; attach it to the model in use.

### Related managers and generic relations

`aq()` takes a related manager as it takes a QuerySet: reverse foreign keys, many-to-many in both
directions, composite-pk reverse foreign keys and generic relations, with every evaluator and any
chaining. A prefetched manager is read from its prefetch cache, with no statement, as the sync
manager reads it.

```python
books = await aq(author.books.filter(published=True)).alist()
tags = await aq(book.tags).acount()
has_editions = await aq(book.editions).aexists()  # composite-pk reverse foreign key
```

A generic relation (`GenericRelation`, such as `author.comments`) needs its ContentType before
`aq()` runs: Django's descriptor looks it up when `author.comments` is read, and on a cold
ContentType cache that lookup is a synchronous query, so in a coroutine it raises
`SynchronousOnlyOperation`. Fill Django's cache first with `aprime_content_types()`, which runs the
lookup on Asyncopation's own driver (ADR-0012):

```python
import asyncopation

# once, at startup (for example after `await asyncopation.setup()` in your lifespan handler):
# every ContentType row of the default database, one query
await asyncopation.aprime_content_types()

# or per model; a model already cached costs no query
await asyncopation.aprime_content_types(Author, Book)

# per database: the cache is per alias, and the descriptor reads the alias the instance came from
await asyncopation.aprime_content_types(Author, using="replica")
comments = await aq(author.comments).alist()  # author read from "replica"
```

- With no argument (also an empty unpacked list, `aprime_content_types(*[])`) it loads the alias's
  rows but **cannot report a missing row**: a model without a
  ContentType row still queries (and raises `SynchronousOnlyOperation`) when its generic relation
  is read. Pass the models to have that reported: a model without a row raises
  `ContentType.DoesNotExist` after the rows found are cached. The helper never creates rows
  (Django's own lookup would); run `migrate`.
- Passing an instance does not prime the alias it came from: pass `using=instance._state.db`.
- `using=None` primes the alias the router picks for ContentType, which is also the alias a join
  through a generic relation (`Book.objects.filter(comments__body=...)`) reads while Django builds
  the SQL; on a cold cache that join raises `CompileOnlyConnectionError`.
- The cache is process-global and Django empties it in `ContentType.objects.clear_cache()`
  (`flush`, `TransactionTestCase`, `remove_stale_contenttypes`): prime again after that.
- It needs `django.contrib.contenttypes` in `INSTALLED_APPS` (`ImproperlyConfigured` otherwise);
  `import asyncopation` never imports it.
## Loading relations: `afetch()`

Reading a relation or a deferred field that `aq()` / `aobjects` did not load raises
`FieldFetchBlocked`. Load it with `afetch()` (ADR-0010); afterwards plain attribute access works:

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

- `await afetch(instance, name)` returns, or raises, what `instance.<name>` does under Django's
  `FETCH_PEERS` (the default, `AFETCH_PEERS`) or `FETCH_ONE` (`AFETCH_ONE`), Django's exceptions and
  their messages included (`RelatedObjectDoesNotExist`, the `DoesNotExist` of a key whose row is
  gone).
- `AFETCH_PEERS` loads the relation of every peer that does not have it yet, in one query, when the
  instance has other live peers: the instances of one `alist()`, of one `select_related` level or of
  one earlier `afetch()` load, and the instances the sync ORM loaded in `FETCH_PEERS`. Otherwise it
  loads the instance's own relation (an `aget()` result, an unpickled instance, an MTI parent built
  from its child). Like Django, the two paths differ for a key whose row is gone: with peers the
  relation is cached as None (Django 6.1.3 returns None on that read and raises on the next; 6.1.4
  raises on both), alone it raises `DoesNotExist` and caches nothing.
- Supported names: generic foreign keys (below), forward foreign keys and one-to-ones (the MTI parent link too, which
  `AFETCH_ONE` builds from the child's columns without a query), reverse one-to-ones, and deferred
  fields by field name or attname (`"title"`, `"author_id"`). A relation or field that is already
  loaded (`select_related`, `only()`, an earlier `afetch()`, an assignment) costs no query.
  Reverse foreign keys, many-to-many and `GenericRelation` raise `TypeError`: evaluate
  `aq(instance.<name>)` instead.
- A `GenericForeignKey` (`await afetch(comments[0], "target")`) loads one query per content type
  among the peers, plus one per ContentType row that Django's cache does not hold; it fills that
  cache as Django does, so reading `comments[1].target` afterwards runs no query. A later
  `ContentType.objects.clear_cache()` makes such a read query again, which raises
  `SynchronousOnlyOperation` in a coroutine: call `afetch()` again. A ContentType row that does not
  exist is never created (`ContentType.DoesNotExist`). A target whose row is gone is None on both
  paths, as in Django (no `DoesNotExist`).
- A deferred field loads as Django's `DeferredAttribute` loads it: with peers, one `in_bulk()` query
  over every peer that lacks it (a peer whose row is gone stays deferred; if it is the instance
  itself, `DoesNotExist`); alone, Django's `refresh_from_db(fields=[...])` query, which raises
  `DoesNotExist` for a row that is gone and, like Django, drops a cached relation the reloaded
  columns belong to (the author cached on a book whose `author_id` is reloaded, the parent link of
  an MTI child). The MTI parent's pk comes from the child's link without a query. The value is read
  through the class attribute, so a `FileField` returns its `FieldFile`. An unsaved instance raises
  Django's `AttributeError`.
- A relation whose key column is deferred (`only("id")`, then `afetch(book, "author")`) loads the
  key first, then the relation, in Django's order and with the call's mode: two queries. A peer whose
  key is still missing when the relation is loaded for all peers (its row is gone) gets its own key
  load, and its `DoesNotExist` ends the call, as in Django. When the model's base manager follows
  the relation (`select_related`), the key's reload also brings a copy of the related object, as in
  Django; the relation's own query still runs, and its object is the one cached (a one-to-one points
  back at your instance). The copy is off the instance while that query runs (another `afetch()` of
  the relation loads it itself) and is put back if the call then fails.
- Every object `afetch()` loads raises on access too, whatever the mode of the instance it was
  called on, and the objects one query loads are peers of each other, so the next `afetch()` on
  them batches as well.
- With other tasks: a relation another task caches, or a field value it writes, while the query runs
  is kept and returned, except a relation cache that a field's one-instance reload
  (`refresh_from_db`'s write-back) refreshes: as in Django, the reload replaces or clears it (an MTI
  child's parent link, a non-concrete relation), and the relation loads again on its next access (if that task also
  wrote the key, the call keeps that key where Django uses the parent link's value; ADR-0010
  Decision 2); if another task changes the instance's key (for a field, its pk) meanwhile,
  `afetch()` runs again for the new key (a relation that task cached is returned without a query); a
  peer whose pk changed is left deferred. A cancelled `afetch()` leaves every relation cache and
  field as it was; a key column loaded before the relation's query stays loaded (with the related
  object its reload copied from a `select_related` base manager put back, as an interrupted Django
  access leaves it).
- Not supported: a related model whose base manager selects for update, wherever a query would load
  it (`NotImplementedError`; Django needs a transaction there; an MTI parent that `AFETCH_ONE` builds
  from the child's columns runs no query and is not refused; when the relation's key is deferred, its
  key query runs first, as in Django), and a subclass of Django's relation descriptors that overrides
  `get_object`, `fetch_one`, `fetch_many` or `get_prefetch_querysets` (`NotImplementedError`). Any
  other subclass is dispatched like its base class; its own `__get__` is not called. For fields: a
  model whose base manager selects for update, a
  subclass of `DeferredAttribute` that overrides `fetch_one`, `fetch_many` or `_check_parent_chain`
  (one that overrides `__get__` or `__set__`, as `FileDescriptor` does, is used as it is), and
  loading an `ImageField` with `width_field` / `height_field` (its `post_init` handler reads the
  deferred dimension fields synchronously; a loaded one is returned) raise `NotImplementedError`, and
  so does a relation or field whose deferred key Django would read through your own descriptor class
  (a class attribute that is no `DeferredAttribute`). A model's own `refresh_from_db()`
  override is not called; Django calls it on the one-instance path. A `from_db()` override that
  passes `fetch_mode` on to `super().from_db()` and, after it, reads another deferred field of the reloaded row gets `FieldFetchBlocked`
  (Django queries); code in `__init__` or a `post_init` handler that does it gets
  `SynchronousOnlyOperation`, as with `aq()` (above).

## Creating and saving data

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
`update()` and `bulk_update()` with the same arguments, results, statements, errors and `pre_save` / `post_save` signals ([ADR-0014](docs/adr/0014-async-writes.md)). `asave` is a function
because Django already defines `obj.asave()`, which saves in a thread on Django's own connection. So do
`QuerySet.acreate()`, `aget_or_create()` and the others: use `aq(...)` or `aobjects`.

**A model that overrides `save()`** is refused with `NotImplementedError`: that method is synchronous,
and skipping it would lose what it does. Give the model its async twin, and `asave(obj)`, `acreate()`,
`aget_or_create()` and `aupdate_or_create()` call it:

```python
from asyncopation import asave_base, asave_override


class Article(models.Model):
    def save(self, *args, **kwargs):
        self.slug = slugify(self.title)
        super().save(*args, **kwargs)

    @asave_override
    async def asave(self, *args, **kwargs):
        self.slug = slugify(self.title)
        await asave_base(self, *args, **kwargs)  # not super().asave(): Django's saves in a thread
```

An `asave()` without the decorator is refused, and so is a `save()` defined below the class whose
`asave()` it inherits. `AbstractBaseUser.save()` is supported as it is. A class that overrides an
internal step (`save_base()`, `_do_update()`, a base manager's `_update()`, ...), or a QuerySet or manager
class that overrides the method Django would run (`create()`, `update()`, `get_or_create()`, ...), is
refused too. As in Django, `aupdate()`, `abulk_create()` and `abulk_update()` call no `save()` and send no
signals.

What to know:

- **Signals.** Inside your own `async_atomic` block no `post_save` receiver can use the block's
  transaction, so the usual "create a profile for a new user" receiver does not work there. A synchronous
  one runs in a thread on Django's own connection, which does not see the uncommitted row: it fails or
  waits for a lock. An `async def` one runs in a task of its own, so its query raises
  `ConcurrentQueryError`. Do such work after `await asave(...)`, or in the model's `asave()` (above) after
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
- **Many-to-many** managers have no `acreate()`, `aget_or_create()` or `aupdate_or_create()` yet, nor
  `aadd()` / `aset()`: create the object, then the row of the `through` model.
- The objects these methods return raise on lazy access, like the ones `aq()` loads.

## Deleting data

`await aq(qs).adelete()` is `qs.delete()`: it returns `(total, {"app.Model": count, ...})`, follows
every `on_delete` rule of the models it reaches and sends `pre_delete` / `post_delete`
([ADR-0013](docs/adr/0013-async-collector-and-adelete.md)). As on a Django manager, the
manager level has no `adelete()`, and neither has the wrapper of a manager (`aq(Book.objects)`):
filter first, or call `.all()`. A QuerySet whose class overrides `delete()`, `adelete()` or
`_raw_delete()` (a soft delete) is refused with `NotImplementedError` before anything runs, and so
is a delete that reaches such a QuerySet of a related model as a fast delete: `adelete()` would
bypass the override and delete the rows; call your own method instead. A related model whose base
manager's QuerySet overrides `update()` is refused too, while the related rows are collected and
before any write, when the delete sets its foreign key (`SET_NULL`, `SET(value)`): Django calls that
`update()`.

```python
from asyncopation import aq

deleted, per_model = await aq(Book.objects.filter(published=False)).adelete()
await Book.aobjects.filter(pages__lt=10).adelete()  # Book.aobjects.adelete() does not exist
```

One instance is deleted with the function `adelete(obj)`, which is `obj.delete()`, with the same
keyword arguments (`using`, `keep_parents`), result, signals and pk reset. It has to be a function, because
Django already defines `obj.adelete()`:

```python
from asyncopation import adelete

deleted, per_model = await adelete(book)
await adelete(restaurant, keep_parents=True)  # keeps the row of its parent model, Place
```

A model that overrides `delete()` or `adelete()` is refused with `NotImplementedError` before
anything runs, for the same reason as such a QuerySet: call its own method. Inside that method,
`await aq(Model.objects.filter(pk=self.pk)).adelete()` deletes the row.

Django's own `QuerySet.adelete()` / `Model.adelete()` still run the sync ORM in a thread
(`sync_to_async`); use `aq(...)` and `adelete(obj)`. How it works and where it differs from Django:

- First the related rows are collected (reads only), then the deletion runs in one transaction
  (`async_atomic(savepoint=False)`; inside your own `async_atomic` block it joins it). Anything
  that refuses the deletion - `ProtectedError`, `RestrictedError` or an unsupported handler - is
  raised before anything is written, and catching it leaves your own block usable. A failure of the
  deletion itself (a database error, a signal receiver's exception) that you catch inside your own
  block leaves it marked, so the block raises `TransactionManagementError` at its exit (ADR-0011).
- Supported `on_delete`: `CASCADE`, `PROTECT`, `RESTRICT`, `SET_NULL`, `SET_DEFAULT`, `SET(value)`,
  `DO_NOTHING` and Django 6.1's `DB_CASCADE` / `DB_SET_NULL` / `DB_SET_DEFAULT` (left to the
  database). `SET(callable)` - Django's `on_delete=SET(get_sentinel_user)` idiom - and custom
  handlers raise `NotImplementedError` as soon as the deletion reaches that relation, even if no
  row references the deleted objects. A `SET_DEFAULT` default that queries the database raises
  `SynchronousOnlyOperation`.
- The parent rows of a multi-table inheritance child and the rows of a `GenericRelation` are deleted
  with it. Parents whose fields were not loaded are read with one query per batch on the database of
  the delete (Django: one query per child, on the read router's), also for an instance in Django's
  `FETCH_RAISE` mode, whose `obj.delete()` raises `FieldFetchBlocked` (as it does for any instance in
  that mode deferring a key a relation reads, which `adelete(obj)` loads). A missing `ContentType` row raises
  `ContentType.DoesNotExist` before anything is deleted (Django creates it), and a private field with
  its own `bulk_related_objects()` (a third-party generic relation) raises `NotImplementedError`.
- Receivers: sync receivers run in a thread on Django's own connection, outside the deletion's
  transaction (their writes are not rolled back with it, Django's `transaction.on_commit` runs at
  once there, and they can wait on row locks the deletion holds - set `lock_timeout` /
  `innodb_lock_wait_timeout`). Async receivers run in Django's `TaskGroup`, so inside the
  deletion's transaction they cannot query its database through asyncopation or call `on_commit`
  (`ConcurrentQueryError`). All async receivers of one signal share one context: one receiver's
  `async_atomic` block is visible to the others, which then get `ConcurrentQueryError` on that
  database (a second block on it is refused too). A receiver keeps its own block when another
  receiver awaits Django's native async methods (`acreate()`, `aget()`, ... run on
  `sync_to_async`) or a nested signal, but a task it creates between such an await and its next
  query does not inherit the block, and a block that ended may come back into the shared context
  (another receiver's later query on that database raises `ConcurrentQueryError`). After the
  deletion the caller's context is cleaned up; a `Signal.asend` you await yourself, or Django's own
  (see Concurrency and transactions), is not. The
  instances they get raise on lazy relation access: use `afetch()` (the instance you pass to
  `adelete(obj)` keeps its own fetch mode). Signals are only
  sent while a receiver is connected for the model; without receivers the deletion sends none.
- `prefetch_related()` on the deleted QuerySet, and on the base managers of related models, is
  ignored (Django runs the prefetch queries and discards them). The collected instances' pks are `None` afterwards, as in Django.
- `.defer()` / `.only()` on the deleted QuerySet are ignored, and a related model whose instances
  may read a field while they are built (a `post_init` receiver, an `__init__` or `from_db`
  override) is loaded whole: Django would load such fields with one query per instance. So are the
  objects of a `ProtectedError` / `RestrictedError`, so reading them after the error runs no query.

## MySQL / MariaDB

`django.db.backends.mysql` covers both servers; the driver is asyncmy (`pip install
"django-asyncopation[mysql]"`, which also installs `cryptography`, needed by MySQL 8's default
`caching_sha2_password` login). Asyncopation never imports mysqlclient (`MySQLdb`); note that Django itself still
loads its MySQL backend, and so mysqlclient, while it defines models under the stock `ENGINE`
(ADR-0008). `OPTIONS` are checked against `asyncmy.connect` (keys that only mysqlclient knows
raise `ImproperlyConfigured`, and so does a true `binary_prefix`, which asyncmy accepts but ignores), and values decode as they do with mysqlclient (`TIME` as
`datetime.time`, zero dates as `None`).

The pool is configured under a separate key, because Django's MySQL backend forwards every `OPTIONS`
key to `MySQLdb.connect` (PostgreSQL keeps using `OPTIONS["pool"]`, which its backend understands):

```python
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        ...,
        "ASYNCOPATION": {
            "pool": {"min_size": 1, "max_size": 10, "timeout": 30.0, "max_waiting": 0,
                     "max_idle": 3600},
        },
    }
}
```

`timeout` is the acquire timeout (`OperationalError`), `max_waiting` limits the acquires in
progress (0: no limit), `max_idle` is how many seconds a connection may stay idle before it is replaced (asyncmy's `pool_recycle`; not a total lifetime like PostgreSQL's `max_lifetime`). Using `ASYNCOPATION` on a PostgreSQL alias raises `ImproperlyConfigured` (PostgreSQL keeps `OPTIONS["pool"]`). Pool sizing defaults are
provisional until the #8 benchmark. A statement cancelled in flight costs a reconnect, and the server keeps running it (asyncmy
closes the socket and sends no `KILL QUERY`; the server notices when it next writes to the
socket, unless the wait itself checks the connection, so a write or a row-lock wait runs to its
end). A row-lock wait lasts until the lock is granted or `innodb_lock_wait_timeout` (50 s by
default) expires; on MySQL a metadata-lock wait lasts until `lock_wait_timeout` (MariaDB notices
within about 1 s); the locks the transaction already took stay held until then. `SLEEP()` returns
early within about 5 s and `GET_LOCK()` within about 1 s, but the statement goes on (a `SLEEP()` per
row still runs for every remaining row, each up to about 5 s; measured on MySQL 8.4 and MariaDB
11.8). A cancelled write outside a transaction may still commit, and the server session stays until
the cancelled statement ends, so the server can see more connections than `max_size`. Django's ASGI
handler cancels the view when the client disconnects, so a dropped request does this too. To bound
such statements, set a server-side limit in `OPTIONS["init_command"]`: MariaDB's
`max_statement_time` (seconds, e.g. `SET SESSION max_statement_time = 30`) applies to every
statement; MySQL's `max_execution_time` (milliseconds) applies only to `SELECT`, so on MySQL bound
writes through their lock waits
(`SET SESSION innodb_lock_wait_timeout = 10, lock_wait_timeout = 10`).

To stop such statements instead, set `"ASYNCOPATION": {"kill_on_cancel": True}` (default `False`). When a
cancelled statement, a dropped stream or a stream that was not read to its end in time closes a
connection, the driver ends its server session with `KILL CONNECTION`, sent by one background task over
one connection of its own next to the pool. Inside `async_atomic` it is sent when the outermost block is
left. The locks are free once the server has rolled the
transaction back, and a cancelled write commits only if it finished before that. A KILL that was not sent is a
WARNING on the `asyncopation.drivers.mysql` logger. Do not enable it behind a proxy or a load balancer:
the driver compares the server's identity first and turns the option off when it notices a proxy, but
it cannot notice every one. The database user needs no extra rights; do not give it
`CONNECTION_ADMIN` or `SUPER`, which would let it end sessions of other users.

Plan the server's `max_connections` for `max_size` per process and alias, plus the cancels per second
times the seconds a cancelled statement goes on (up to the lock-wait timeout). With `kill_on_cancel` it
is plus one and the cancels per second times the KILL and rollback time (usually under a second,
longer for large writes) ([ADR-0003](docs/adr/0003-driver-contract.md) has measurements). A slow
consumer of an `async for` loop can lose its connection to the server's `net_write_timeout`.

A stream left early by a `break` reads the rest of its result before the connection can run
anything else; one left by an error in the loop body does so only inside a transaction (outside one,
and whenever the loop was cancelled, the connection is dropped at once and replaced; with
`DISABLE_SERVER_SIDE_CURSORS` the result is read when the query runs, so a single query leaves
nothing to drain or drop; a `CALL`'s further results are still read at the close). Inside a
transaction that read has no time limit, so its length does not lose the transaction unless the task
is being cancelled (below), but after an error in the loop body a drain that the server ends with an
error other than the statement time limit (`max_execution_time` / `max_statement_time`) or
`KILL QUERY`, such as a deadlock or a lock wait timeout, loses it (the server may have rolled it
back; a lock wait timeout too, although the server may have kept it): the loop's error gets a
note, and the block's next statement raises the broken-transaction `TransactionManagementError`. A long drain logs
one WARNING on the `asyncopation.drivers.mysql` logger once it passes 5 s, and a large remainder takes as long as reading it, so bound the query (slicing,
`LIMIT`) when a loop may stop early. Outside a transaction a `break` drains for at most 5 s, then
the connection is replaced. When an `async_atomic` block is cancelled or fails with an unbuffered
stream (the default) still open, its ROLLBACK closes the connection instead of reading the rest (the
server rolls back as soon as it notices; the next borrow opens a new connection): the outermost
block's ROLLBACK does not wait. With `DISABLE_SERVER_SIDE_CURSORS` it closes the stream first, as
any close (below), then sends the ROLLBACK. While a task is
being cancelled - including cleanup code in `except asyncio.CancelledError:` or a `finally`, and a
task that swallowed a cancellation without `Task.uncancel()` - a drain inside a transaction stops
after 5 s too, and the transaction is then lost (`OperationalError`). So when a nested block is cut
by `asyncio.timeout` and the outer block catches the `TimeoutError` and goes on, a remainder that
takes longer than 5 s to read loses the outer transaction on MySQL / MariaDB (its next statement
raises `TransactionManagementError`), while PostgreSQL closes its cursor at once and the outer
block commits. A stream held by an async generator that you leave without closing it is closed
later by the event loop in another task. With unbuffered streams the outermost block's ROLLBACK
does not wait for that close, and a COMMIT or savepoint request does (up to 5 s once the task is
being cancelled, and a cancellation during the wait rolls back at once: `TransactionManagementError`
past 5 s); with `DISABLE_SERVER_SIDE_CURSORS` the ROLLBACK, a COMMIT and a savepoint request all
wait for it, with no time limit. So close such a
generator in the task that iterates it: `async with contextlib.aclosing(gen()) as rows:`. A
`LOCK TABLES` that is not ended with `UNLOCK TABLES` stays on the pooled connection when it is
returned (the driver does not track it), and so does any other session state you set yourself.

## Connection proxies

Tested with PgBouncer 1.26 and ProxySQL 3.0 in front of the supported servers
([ADR-0015](docs/adr/0015-connection-proxies.md); every measured detail is in
[docs/proxy-measurements.md](docs/proxy-measurements.md)):

| Proxy | Works | What to set |
|---|---|---|
| PgBouncer, session pooling | yes | `default_pool_size` for `max_size` × processes: every open connection of the pool, idle or not, holds a server connection. No `OPTIONS["options"]`: PgBouncer refuses it by default |
| PgBouncer, transaction pooling | yes | `"DISABLE_SERVER_SIDE_CURSORS": True`; no `OPTIONS["assume_role"]` and no session-wide `SET` in your code: they leak to other clients (`SET LOCAL` in a transaction is fine); no `OPTIONS["options"]`; with `server_side_binding` and a `prepare_threshold`, keep PgBouncer's `max_prepared_statements` above 0, or a statement can return another client's rows |
| PgBouncer, statement pooling | no | it refuses transactions |
| ProxySQL (MySQL, MariaDB) | yes, with one hostgroup and no query rules; a read/write split was not tested | `transaction_persistent=1` for the user (the default), `mysql-server_version` and the default charset as on the server; the default collation too if you compare strings with it (tested on MariaDB with `utf8mb4_general_ci` in the proxy). Leave `kill_on_cancel` off: it turns itself off there. ProxySQL stops a cancelled statement itself by default; a cancelled write outside a transaction may still have been applied. A stream arrives once 4 MiB of it are there or the statement ended |
| Amazon RDS Proxy and others | not tested | [what to check first](docs/proxy-measurements.md#rds-proxy-a-manual-checklist) |

Other PostgreSQL poolers that pool per transaction need at least the settings of PgBouncer's transaction mode.
Asyncopation does not detect a proxy. Size the proxy's client limit for `max_size` per process and alias.
When a PostgreSQL session is lost behind PgBouncer, the next transaction (session mode) or the `COMMIT`
raises `InternalError` instead of `OperationalError`, as with Django's own backend: code that checks for a
lost connection has to expect both.

## Concurrency and transactions

Outside a transaction every statement borrows its own pooled connection, so statements run under
`asyncio.gather` execute in parallel. `async_atomic` is the async `transaction.atomic`
([ADR-0011](docs/adr/0011-async-atomic.md)): nested blocks use savepoints, `savepoint=False` and
`durable=True` behave as in Django, and an exception rolls the block back.

```python
from asyncopation import async_atomic, on_commit


async def transfer(request):
    async with async_atomic():  # BEGIN ... COMMIT, one pinned connection
        ...  # aq() / aobjects reads see the block's own writes
        async with async_atomic():  # SAVEPOINT ... RELEASE SAVEPOINT
            ...
        await on_commit(notify)  # sync or async callable; must be awaited


@async_atomic  # or @async_atomic(using="other", durable=True)
async def create_order(payload): ...
```

A block groups the reads of `aq()` / `aobjects`, the writes (`asave(obj)`, `acreate()`,
`aupdate()`, ...), the deletes and the commit hooks.

- One connection is pinned to the task that opened the block. Using it from another task (a
  `gather` or `TaskGroup` child, a task created inside the block), re-entrantly while a statement
  or stream is in flight, or after the block ended raises `asyncopation.ConcurrentQueryError` (a
  `RuntimeError`, not a `DatabaseError`, so retry loops do not swallow it). Run concurrent work
  outside the transaction. Another alias has its own, independent block.
- `@async_atomic` only decorates coroutine functions (`async def`); anything else raises
  `TypeError`. Each call of the decorated function is its own block.
- `await on_commit(fn, using=None, robust=False)` registers `fn` for after the outermost block
  commits, or runs it now outside a transaction. **It must be awaited**: `on_commit(fn)` without
  `await` registers nothing (Python only warns that the coroutine was never awaited). Hooks run in
  registration order once the block has returned its connection to the pool, one at a time, and an
  awaitable result is awaited; hooks registered inside a savepoint that rolls back are dropped. A
  failing hook propagates out of the block (the data is already committed) and the remaining hooks
  do not run; with `robust=True` its `Exception` is logged on `django.db.backends.base` and the next
  one runs. Hooks are at most once: a cancellation after the COMMIT drops the hooks not yet run.
- **Divergence from Django:** a block that ends *without* an exception although an earlier error
  marked its transaction for rollback (an inner `async_atomic(savepoint=False)` that failed and
  whose exception you caught, or a statement that was cancelled) is rolled back as in Django and
  then raises `TransactionManagementError` - Django rolls back silently (after a lost connection in
  a block not marked for rollback, Django's COMMIT fails instead and the block ends with its
  `OperationalError`). While the transaction is marked, queries raise `TransactionManagementError`,
  as in Django.
- Cancellation inside a block rolls it back and returns (or discards) the connection; it is never
  swallowed.
- An async generator that holds a block must be closed in the task that iterates it (`async with
  contextlib.aclosing(gen()) as rows:`). `async for ... break` does not close it: a generator left
  suspended inside its block makes the enclosing block roll back and raise `RuntimeError` instead of
  committing, a block the generator opened serves only the generator's body (while the generator is
  suspended - in the `async for` body too, unlike sync Django - and until it is closed, the
  iterating task's queries, blocks and `on_commit` calls on that alias raise `ConcurrentQueryError`;
  to use the alias in the loop body, wrap the loop in an outer `async_atomic()` block - the
  generator's block becomes a savepoint of it - and still close the generator with `aclosing`), and
  one finalized by the event loop in another task leaves its block without committing. Run all steps of
  such a generator in one task: a step another task runs inside the block (`create_task(anext(gen))`,
  a fixture torn down in another task) raises `ConcurrentQueryError` on that alias. A block in an
  `@asynccontextmanager` generator serves its `async with` body too; only the generator's own code
  after its `yield` must run in the task that entered it. A
  shared instance (a module-level `async_atomic()` used by several requests) cannot be exited from
  another task at all: its connection is returned only once the task that opened the block has
  ended. Closing another task's generator that holds the same shared instance, even from inside your
  own block on it, raises that `RuntimeError` too; your block stays open.
- Coroutines that share one context - the async receivers of one `Signal.asend`, or tasks you
  create with `context=` - each keep their own block even when one of them awaits code that copies
  the context and writes it back (a nested signal, `sync_to_async`, Django's native `acreate()` /
  `aget()` ...); a second block on the same database in that shared context raises
  `ConcurrentQueryError`. A task one of them creates between such an await and its next query does
  not inherit the block. Such a write-back can bring a block that already ended back into the
  shared context: the next query on that database there then raises `ConcurrentQueryError` (it
  never runs outside a transaction). `aq(qs).adelete()` cleans its own signal sends up, but nothing
  else does - a `Signal.asend` you await, or Django's own: the ASGI handler awaits
  `request_started.asend` before it starts the request, so a block a `request_started` receiver
  left behind that way makes that request's queries on that database raise until the request opens
  a block there. Avoid `async_atomic` blocks in receivers of signals that asyncopation does not
  send itself.

## Observing queries

`asyncopation.observe(fn)` calls a synchronous `fn(event)` for every statement, stream and
transaction-control call the current task (and the tasks it starts, such as `gather` children)
runs until the block exits (ADR-0005; a task that outlives the block stops reporting to it then). Each call gives a `query_started` event right before the
driver call (before the interceptor chain, when there is one) and a `query_finished` event when it returns, fails or is cancelled (a stream: when it
closes), with `alias`, `kind` (`query`, or `transaction` for BEGIN/COMMIT/ROLLBACK), `sql`,
`params`, `many`, `rowcount`, `error`, `queue_time`, `query_time` and `total_time` (seconds).
There is one event per executor call on every backend: statements a driver runs internally (on
MySQL/MariaDB the `DO 0` status refresh, the `SET autocommit` switch and restore, and the chunked or
per-row statements of one `execute_many`) are not reported; an `execute_many` reports the summed
`rowcount`.
Parameters are only included for an observer registered with `params=True`, or for all while
`settings.DEBUG` is true. An observer that raises an `Exception` is logged and never fails the
query; a `BaseException` (a cancellation, `KeyboardInterrupt`, `pytest.fail`) propagates once the
other observers got the event. Observers
run inline on the event loop for every query, so they must not block (no file or network I/O);
an async consumer registers an `asyncopation.connection.QueueObserver(maxsize=1000)` (created
inside the running loop) and drains it with `await queue.get()` or `async for`; when it is full,
new events are dropped and counted in `dropped`. Process-wide observers use
`asyncopation.connection.add_observer(fn)` / `remove_observer(fn)`.

```python
import asyncopation

slow = []


def record_slow(event):
    if event.name == "query_finished" and event.total_time > 0.1:
        slow.append((event.sql, event.total_time, event.error))


with asyncopation.observe(record_slow):
    books = await Book.aobjects.filter(published=True).alist()
```

`asyncopation.intercept(fn)` wraps every `fetch_all` / `execute` / `execute_many` the current task
tree runs in an async chain shaped like Django's `execute_wrapper`: `await fn(execute, sql,
params, many, context)`, where `context` is `{"alias", "method", "pinned"}`. Call
`await execute(sql, params, many, context)` to go on, or return a list of rows (`fetch_all`) or an
`ExecResult` without calling it to replace the query (test doubles). Streams and transaction
control are not interceptable. Observers still see a replaced query, with the original SQL. The
connection is acquired before the chain runs, so an interceptor that awaits holds it. An
interceptor's own error propagates to the caller; inside a transaction it does not break the
transaction unless the driver call itself failed. An interceptor that runs a query itself is
intercepted again (guard against recursion) and, outside a transaction, borrows a second pooled
connection while holding the first. Process-wide interceptors use
`asyncopation.connection.add_interceptor(fn)` / `remove_interceptor(fn)`.

```python
import asyncopation
from asyncopation.testing import ExecResult


async def no_writes(execute, sql, params, many, context):
    if context["method"] == "fetch_all":
        return await execute(sql, params, many, context)
    return ExecResult(rowcount=0)  # pretend every write touched nothing


with asyncopation.intercept(no_writes):
    books = await Book.aobjects.filter(published=True).alist()
```

## Counting queries in tests

`asyncopation.testing.capture_queries()` and `assert_num_queries(n)` are the async counterparts of
Django's `CaptureQueriesContext` and `assertNumQueries`, built on the observers. Both work with
`with` and with `async with`. They count what Django 6.1 counts: every statement and stream, every
SAVEPOINT / RELEASE SAVEPOINT / ROLLBACK TO SAVEPOINT and every BEGIN / COMMIT / ROLLBACK,
including a failed query and one an interceptor answered. `assert_num_queries` raises
`AssertionError` with the text Django's `assertNumQueries` raises (`"2 != 1 : 2 queries executed,
1 expected\nCaptured queries were:\n1. ..."`) unless the block raised, in which case its own
exception propagates. In a coroutine that shares its context with others (an async signal receiver), a task
started right after one of them wrote its context back is counted only once the block's own coroutine has
run a query.

```python
from asyncopation.testing import assert_num_queries, capture_queries


async def test_book_list_runs_one_query():
    async with assert_num_queries(1):
        books = await Book.aobjects.filter(published=True).alist()

    with capture_queries(params=True) as captured:  # using="default"
        await Book.aobjects.aget(pk=books[0].pk)
    assert len(captured) == 1
    assert captured[0].params is not None
```

Each entry is a frozen `CapturedQuery` (`sql`, `params`, `many`, `rowcount`, `error`, `time`).
Differences from Django:

- The scope is the task tree of the block, not a connection: queries of `gather` children are
  captured, and a capture inside a child sees only that child. In a context that coroutines share
  (the async receivers of one signal) a capture also sees the queries of the others.
- Only queries asyncopation runs are captured. The sync ORM and Django core async (`aget()` on a
  plain QuerySet runs the sync ORM in a thread) are not.
- `sql` is the statement with its placeholders, and transaction control has a descriptive text
  (`SAVEPOINT s1`). Compare counts, not SQL text, with Django.
- `params` is `None` unless you pass `params=True` (or `settings.DEBUG` is true).
- A statement (or stream / savepoint call) `async_atomic` refuses because the transaction needs
  a rollback (for example, the `TransactionManagementError` after an error in a nested block
  without a savepoint) is not counted: it is refused before it runs. Django logs such a
  statement, so `assertNumQueries` counts it.
- When a statement, stream or savepoint call inside `async_atomic` loses the connection or is
  cancelled while it runs, the transaction is broken and the server rolls it back by itself: no
  COMMIT, ROLLBACK or savepoint call follows or is counted, and a later call in the block is refused
  and not counted. When the outermost COMMIT or ROLLBACK is the first call to find the connection
  lost, that call is counted once (it failed). Django counts the ROLLBACK it still tries after a
  lost connection, or the COMMIT and then the ROLLBACK when the block exits without an exception and
  is not marked for rollback (and, on MySQL / MariaDB, the later calls in the block and the setup
  statement of the reconnection it makes as the block exits). For a block that ran one query before
  the connection was lost: 4 queries in Django on PostgreSQL (5 on MySQL / MariaDB) and 3 here when
  a statement or stream finds the loss, 5 (6) and 3 when the block caught its error, 5 (7) and 4
  when a nested block's RELEASE SAVEPOINT finds it, 4 (5) and 3 when the COMMIT does, 3 (4) and 3
  when the ROLLBACK does.
- On MySQL / MariaDB a ROLLBACK that ends the transaction by closing the connection (a stream was
  still open, see [MySQL / MariaDB](#mysql--mariadb)) is still counted once, like Django's.
- Inside Django's `TestCase`, the sync `atomic()` is a savepoint of the test's transaction, while
  `async_atomic` runs its own transaction on its own connection, outside the test's transaction: a
  block that rolls back counts 4 queries in Django (SAVEPOINT, the query, ROLLBACK TO SAVEPOINT,
  RELEASE SAVEPOINT) and 3 here (BEGIN, the query, ROLLBACK). A block that commits counts the same.
- The capture is frozen when the block exits, also when it raised. A stream still open at exit
  counts once, with `time` and `rowcount` left `None`.
- A capture is single use (entering it again raises `RuntimeError`). An alias missing from
  `DATABASES` raises `ConnectionDoesNotExist`. `using` is keyword-only in `assert_num_queries`,
  and the callable form `assertNumQueries(n, func)` is not provided.

## Testing upper layers without a database

`asyncopation.testing.RecordingDriver` implements the `AsyncDriver` protocol in memory: queue the
results a test needs, run the code under test, then inspect the statement log. `Capabilities` and
`ExecResult` are re-exported from `asyncopation.testing`. `Capabilities.rollback_discards_open_streams`
(default `False`) tells the pinned executor that the driver's `rollback()` ends a transaction with
streams still open without reading them.

```python
import asyncio

from asyncopation.testing import ExecResult, RecordingDriver


async def main() -> None:
    driver = RecordingDriver()
    await driver.open()
    driver.queue([(1, "a"), (2, "b")], ExecResult(rowcount=1))  # FIFO, one per statement
    async with driver.connection() as conn:
        rows = await conn.fetch_all("SELECT id, name FROM t WHERE id > %s", [0])
        await conn.execute("DELETE FROM t WHERE id = %s", [1])
    assert rows == [(1, "a"), (2, "b")]
    assert [s.kind for s in driver.statements] == ["fetch_all", "execute"]
    await driver.close()


asyncio.run(main())
```

## Development

Requirements: [uv](https://docs.astral.sh/uv/), Docker. MySQL differential tests also need the
`mysqlclient` build dependencies (`brew install mysql-client pkg-config` or
`apt install libmysqlclient-dev`) and `uv sync --group mysql-sync`. With mysqlclient installed also
run `ASYNCOPATION_REQUIRE_MYSQLDB=1 uv run pytest tests/unit/django_drift tests/unit/compile`: the
MySQL wrapper drift suite and the "no `MySQLdb` is loaded" checks only mean something there (CI runs
them in the integration and Django-main jobs).

```bash
uv sync --group mysql-sync   # dev + e2e groups + mysqlclient (a plain `uv sync` removes it)
make db-up                  # PostgreSQL, MySQL, MariaDB via docker compose (tmpfs)
make check                  # ruff + ty + import-linter + guards + agent config sync + unit tests
make test-int               # integration tests (ASYNCOPATION_DB=postgresql|mysql|mariadb)
make proxy-up && make test-proxy  # PgBouncer session/transaction mode: measurements + suite subset
make proxysql-up && make test-proxysql  # the same for ProxySQL in front of MySQL and MariaDB
make test-e2e               # boots uvicorn on the harness site (ASYNCOPATION_DB as above)
make bench-micro            # in-process micro-benchmarks
make bench                  # k6 load test: WSGI vs ASGI core vs Asyncopation
make help                   # everything else
```

`harness/settings.py` reads `ASYNCOPATION_DB`, `ASYNCOPATION_DB_HOST`, `ASYNCOPATION_DB_NAME`,
`ASYNCOPATION_DB_USER`, `ASYNCOPATION_CONN_MAX_AGE`, `ASYNCOPATION_DB_POOL` and `ASYNCOPATION_LOG_LEVEL`. On MySQL/MariaDB the
e2e lifespan tests log the server in, and the `kill_on_cancel` tests the driver, as a user of its own, created through the container's root
account (`ASYNCOPATION_DB_ROOT_PASSWORD`, default `asyncopation`; see the `test-db` skill).

Tooling: uv, pytest (+ pytest-asyncio, pytest-django, pytest-timeout, Hypothesis), ruff (format + lint),
ty (types), import-linter (layers), project guards in `tools/guards`, k6 (load).

## Working with coding agents

The repository is set up for Claude Code, Codex and Pi as first-class citizens. Start with
[docs/workflow.md](docs/workflow.md); agents read [AGENTS.md](AGENTS.md) (Claude Code via
[CLAUDE.md](CLAUDE.md)).

## Documentation

- [docs/design/plan.md](docs/design/plan.md) - background, design, roadmap
- [docs/architecture.md](docs/architecture.md) - layers and invariants
- [docs/adr/](docs/adr/) - architecture decision records
- [docs/proxy-measurements.md](docs/proxy-measurements.md) - measured behaviour behind connection proxies (PgBouncer, ProxySQL; issue #89)
- [docs/workflow.md](docs/workflow.md) - the agentic development workflow
- English is the source language; translated documents use a `-<LANG>` suffix (`README-KO.md`),
  see [docs/i18n.toml](docs/i18n.toml).
