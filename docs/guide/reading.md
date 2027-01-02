# Reading data

`aq()` wraps any QuerySet or manager. Chain it as usual and await the evaluation: Django builds the SQL and a
native async driver runs it.

```python
from asyncopation import aq

books = await aq(Book.objects.filter(published=True).order_by("title")).alist()
book = await Book.aobjects.aget(pk=1)  # with `aobjects = AsyncObjects()` on the model
how_many = await Book.aobjects.filter(published=True).acount()
titles = await aq(Book.objects.values_list("title", flat=True)).alist()
```

The methods are `alist()`, `aget()`, `afirst()`, `alast()`, `aearliest()`, `alatest()`, `acount()`, `aexists()`,
`acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()`, `aiterator()` and `async for`, with
`select_related()` and `prefetch_related()`. [Related managers](#related-managers-and-generic-relations) work too.

## What raises instead of querying

- **A relation or field that was not loaded** raises `FieldFetchBlocked` when you read it, with Django's message and a
  note that names `afetch()`. Load it with the query (`select_related()`, `prefetch_related()`) or
  afterwards with [`afetch()`](relations.md).
- **A synchronous evaluation** (`list(aq(qs))`, `aq(qs).get()`, `len(...)`, `aq(qs).iterator()`, a slice with a step such
  as `aq(qs)[::2]`) raises `asyncopation.SyncEvaluationError`.
- **An `a*` method that a later Django adds** raises `NotImplementedError` until Asyncopation has it.

## How `aq()` treats your QuerySet

- It wraps a **clone**, so `alist()` never fills the cache of the QuerySet you pass: one kept in a class
  attribute returns no stale rows to later requests. Combinations follow the same rule
  (`aq(Book.objects.none()) | qs`, `.union(qs)`, where Django returns `qs` itself). A manager's own fresh QuerySet is used directly; `Manager.get_queryset()`
  and chaining methods of your own must return a new QuerySet, as Django's do.
- A QuerySet whose result cache is **already filled** (a prefetched related manager, one evaluated synchronously) is only
  read. Its instances keep the fetch mode they were loaded with, which may load lazily and synchronously.
- Keep the wrapper **on the left** of `|`, `&` and `^`. `QuerySet | aq(...)` runs Django's operator and returns a
  plain QuerySet without the raising mode.
- A wrapper **inside an argument** (`Prefetch(queryset=aq(...))`, a list, a `Q`) is not supported: pass its `.queryset`.
- A QuerySet that cannot match (`.none()`, `pk__in=[]`) runs no statement, but opens the database's pool the first
  time.

## The fetch mode of the instances

`aq()` and `aobjects` use Django's `FETCH_RAISE`, extended to remember which instances one query loaded
([ADR-0010](../adr/0010-async-fetch-modes-afetch.md)). That is how `afetch()` loads a relation for all of them in one
query. A QuerySet you pass in Django's `FETCH_RAISE` gets this mode too.

- An instance has the mode **only once it is constructed**. Code in `__init__`, in a `pre_init` / `post_init` handler or in a
  `from_db()` override before `super().from_db()` returns sees Django's default, so a lazy access there raises
  `SynchronousOnlyOperation` on the event loop, where the sync ORM would query.
- A **`from_db()` override** that accepts `fetch_mode` must pass it on to `super().from_db()`; otherwise its instances
  keep `FETCH_ONE`, as in Django. One that does not accept it still gets instances in the raising mode here (the sync ORM leaves them in
  `FETCH_ONE`), which replaces a mode the override sets itself.
- **Pickled** instances refer to the mode by its import path, so unpickling them needs Asyncopation installed.

## Reading many rows: `aiterator()`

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

## Pages: Django's `AsyncPaginator`

`django.core.paginator.AsyncPaginator` takes a QuerySet of `aobjects` or `aq()` as it is:

```python
from django.core.paginator import AsyncPaginator
from django.http import JsonResponse


async def book_list(request):
    paginator = AsyncPaginator(Book.aobjects.order_by("title", "pk"), per_page=25)
    page = await paginator.aget_page(request.GET.get("page"))
    books = await page.aget_object_list()
    return JsonResponse(
        {
            "books": [book.title for book in books],
            "page": page.number,
            "pages": await paginator.anum_pages(),
        }
    )
```

That takes two queries, the count and the rows, and those of `prefetch_related()` if there is one. When there are no rows, it is the count at most. A page that you read later from the same paginator does not count again. All methods of the paginator and of its pages work, and so does `async for` over either; `len(page)` and `page[0]` need `aget_object_list()` first.

- Give it a QuerySet, not the manager: `AsyncPaginator(Book.aobjects, 25)` raises `TypeError` when it reads a page, because a manager cannot be sliced.
  `Book.aobjects.order_by("pk")` is a QuerySet. Without an order, from `order_by()` or the model's `Meta.ordering`, Django warns (`UnorderedObjectListWarning`), since rows can then be missing or appear twice.
- A template cannot await, so read what it needs in the view and pass it on. After `aget_object_list()` a template can loop over the page itself, but `page.has_next` and the like do not exist there: with Django's default settings they show nothing, without an error.
- Django's `Paginator` is synchronous and raises `SyncEvaluationError` with these QuerySets. With a QuerySet of `Book.objects`, `AsyncPaginator` queries in a thread, on Django's connection.
- The API frameworks have paginators of their own: see [API frameworks](api-frameworks.md).

## Queries that run often: `declare()`

Django builds and compiles a query again for every evaluation. For one that every request runs, declare it once, with
a `Param` for each value that changes:

```python
from asyncopation import Param, declare

book_by_pk = declare(Book.objects.select_related("author").filter(pk=Param("pk")))
recent = declare(
    Book.objects.filter(author=Param("author"), pages__gte=Param("pages")).order_by("-pk")[:20]
)

book = await book_by_pk.aget(pk=1)
books = await recent.alist(author=1, pages=100)
```

`alist()`, `aget()` and `afirst()` give what they give for the QuerySet with those values, with Django's SQL, and take
about half the CPU time in this library. `prefetch_related()`, `values()`, `only()` and slices work as usual.

- A `Param` can be compared with a column by `=`, `__gt`, `__gte`, `__lt` and `__lte`. In a list (`__in`), a pattern, a boolean or JSON
  field, a transform (`__year`), an expression, a union or a `Prefetch` it raises `NotImplementedError`.
- `None` raises `ValueError`: `filter(field__isnull=True)` is another query. For a relation, pass the key and not the object.
- Everything but the `Param`s is fixed when `declare()` runs. A manager that filters by the current tenant or a
  `timezone.now()` in the QuerySet is evaluated once, at import: make it a `Param`.
- With a time-zone function (`TruncDate`, `__date`), a subquery, a union, a filter on a window function, an expression, relation or
  query class of your own, or a field class of your own in a constant or an expression, the result is right but the query is
  compiled every time. Such a field that is only selected, ordered by or compared with a `Param` does not matter unless it has a `select_format()`.

## `ain_bulk()`

`ain_bulk(field_name=...)` selects a `field_name` that `defer()` / `only()` left out together with the
rows, where Django loads it with one query per object. A relation as the key (`author`)
is not loaded for you (`FieldFetchBlocked`): add `select_related("author")`, or use its column (`author_id`).

## `prefetch_related()`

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

For objects you have already, `aprefetch_related_objects()` takes the same lookups. It is Django's `prefetch_related_objects()`:

```python
from asyncopation import aprefetch_related_objects

await aprefetch_related_objects(authors, "books__tags")
```

The objects can come from `aq()` or from Django's own ORM, and must be of one model. What is loaded already is not
loaded again, and what it loads raises on lazy access. Two differences from Django:

- Pass loaded objects, such as the list `alist()` returned. A QuerySet raises `SyncEvaluationError`, unless it is one of
  Django's that has its rows already.
- Your own objects keep their fetch mode. What is read from them on the way of a lookup raises when it is not loaded, where
  Django runs a query: a relation that a property of yours reads, or a generic foreign key whose object is loaded but whose key
  has changed since.

## QuerySet classes with their own `count()` or `get()`

Django's `acount()` calls the `count()` of your QuerySet class in a thread. `aq(qs).acount()` cannot, so it raises `NotImplementedError` until the class says what the async version is:

```python
from asyncopation import aq_base, async_override


class BookQuerySet(models.QuerySet):
    def count(self):
        return cache.get("books") or super().count()

    @async_override
    async def acount(self):
        return await cache.aget("books") or await aq_base(self).acount()
```

- `aq_base(self).acount()` stands for `super().count()`; `super().acount()` would run Django's, in a thread. The other rules are those of [the writes](writing.md#queryset-and-manager-classes-with-their-own-methods).
- It holds for `get`, `first`, `last`, `earliest`, `latest`, `count`, `exists`, `contains`, `aggregate`, `in_bulk` and `explain`, and where Django calls one of them inside: `acontains()` runs your `aexists()`;
  `aearliest()`, `alatest()`, `aget_or_create()` and `aupdate_or_create()` run your `aget()`. `afetch()` does so for the base manager of the model it loads, `arefresh_from_db()` for that of the object's model or for the QuerySet in `from_queryset=`.
- A prefetch, a delete or a write that has to load a key you deferred (`only()`, `defer()`) does it with one query for all objects. A base manager with a `get()` or a marked `aget()` of its own is refused there: select the key, or load it with `afetch(obj, "author_id")` before.
- A `count()` that only a **manager** class overrides is not called, as with Django's `acount()`. A marked `acount()` of a manager class is.
- A [declared query](#queries-that-run-often-declare) refuses `aget()` and `afirst()` when the class has its own: use `aq(qs)` there.

## Classes that change the rows while they are read

Some QuerySet classes override `_fetch_all()`, `_prefetch_related_objects()`, `__iter__()`, `aiterator()` or `__aiter__()` to change the rows that Django read.
Asyncopation does not call these methods for the rows of a query, and it raises no error, because some of them change nothing or only in some cases. The rows can then differ from Django's.
`manage.py check` warns about them (`asyncopation.W004`), and about a manager class with an `aiterator()` of its own, with the name of the model, the class and the method:

- Look at what the method does. Work that the SQL can do belongs in `get_queryset()` or `annotate()`, which apply. Otherwise do it after `alist()`, or read with Django's own QuerySet.
- When the override does not matter for what you read, silence the warning in the settings. Django silences it for all models:

```python
SILENCED_SYSTEM_CHECKS = ["asyncopation.W004"]
```

- The check looks at the managers of models with `aobjects` and of `AsyncModel`s, and calls a `get_queryset()` that they override. One that queries does so here too.
  An error in it is passed over. When it returns another class later, for a request for example, the check has not seen that one.
- It does not see code that only uses `aq()` on other models, a related model without `aobjects` that a prefetch reads, a manager that a descriptor makes when it is read (`history` of django-simple-history),
  a method set on a QuerySet instance, or a package that patches Django's `QuerySet` itself.

## Raw SQL: `raw()`

```python
books = await aq(Book.objects).raw("SELECT * FROM catalog_book WHERE pages > %s", [300]).alist()

async for book in Book.aobjects.raw("SELECT id, title, pages * 2 AS twice FROM catalog_book"):
    print(book.title, book.twice)
```

It takes the arguments of Django's `raw()` and answers the same objects ([ADR-0022](../adr/0022-raw-queries.md)). A column that is no field becomes an attribute. A field the
statement leaves out raises when you read it, until `afetch()` loads it. `prefetch_related()` and `using()` work, and `aq()` also takes a
`RawQuerySet` that you have. As in Django, pass values as parameters, never in the SQL text.

- All rows are loaded at once, also by `async for`. For a large result use [`aiterator()`](#reading-many-rows-aiterator) of a normal query.
- In a lookup, pass the rows: `filter(author__in=await authors.alist())`. The raw query itself raises `SyncEvaluationError` there.
- A statement that returns no rows runs, and then raises `TypeError`.
- A statement that writes and returns rows (`UPDATE ... RETURNING`) runs twice when two `alist()` calls run at the same time. A second call after the first has its
  rows, also after a failed `prefetch_related()`, does not write again.
- A subclass of `RawQuerySet` raises `NotImplementedError`.

## `aobjects`: the manager level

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

## Related managers and generic relations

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

## Django's deprecation warnings

Some of them point at an Asyncopation file instead of your line: `select_related()` without arguments, a `%` in a
column alias, JSONField `exact=None` and a `from_db()` override without `fetch_mode`. (For the first two, a
QuerySet or manager method of your own that makes the deprecated call is reported correctly.) With warnings turned on
(`-W default`, `python -X dev`) such a warning is therefore shown once per process, once per model for the `from_db()` one, and a
`filterwarnings` rule for your module does not match it. Filter by message or category, and run with `-W error`
to get a traceback that includes your line. This is a known limitation
([ADR-0006](../adr/0006-public-api-attachment.md) Decision 2, #84).
