# Moving from Django's core async ORM

Django's `aget()`, `acreate()`, `asave()` and `async for` run the synchronous ORM in a thread
(`sync_to_async`), one at a time per request. Asyncopation runs the same QuerySets on an async driver.
Models, migrations, QuerySets and the admin stay as they are, and both ways work side by side, so you can move
one view at a time.

## Steps

1. Install and wrap the ASGI application ([setup](setup.md)).
2. Declare `aobjects = AsyncObjects()` on the models you query most, or use `aq(...)` around the
   QuerySets you have.
3. Change the calls with the table below.
4. Run the view. A relation or field that was not loaded raises `FieldFetchBlocked` and the message names it:
   add `select_related()` / `prefetch_related()`, or load it with [`afetch()`](relations.md).
5. Replace `sync_to_async` helpers around `transaction.atomic()` with [`async_atomic`](transactions.md).

## What to change

| Django | Asyncopation |
|---|---|
| `[b async for b in qs]` | `await aq(qs).alist()` |
| `async for b in qs` | `async for b in aq(qs)` |
| `qs.aiterator()` | `aq(qs).aiterator()`, closed with `contextlib.aclosing` |
| `await Book.objects.aget(pk=1)` | `await Book.aobjects.aget(pk=1)` |
| `afirst()`, `alast()`, `aearliest()`, `alatest()`, `acount()`, `aexists()`, `acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()` | the same name on `aq(qs)` or `aobjects` |
| `await sync_to_async(lambda: book.author)()` | `await afetch(book, "author")` |
| `await aprefetch_related_objects(books, "tags")` | the same with `from asyncopation import aprefetch_related_objects`; pass a list, not a QuerySet |
| `await Book.objects.acreate(...)` | `await Book.aobjects.acreate(...)` |
| `abulk_create()`, `abulk_update()`, `aupdate()`, `aget_or_create()`, `aupdate_or_create()` | the same name on `aq(qs)` or `aobjects` |
| `await book.asave()` | `await asave(book)`, or unchanged on an [`AsyncModel`](writing.md#asyncmodel-djangos-spelling) |
| `await qs.adelete()` | `await aq(qs).adelete()` |
| `await book.adelete()` | `await adelete(book)`, or unchanged on an `AsyncModel` |
| `await book.arefresh_from_db(fields=["price"])` | `await arefresh_from_db(book, fields=["price"])`, or unchanged on an `AsyncModel` |
| `async for book in Book.objects.raw(sql)` | `async for book in aq(Book.objects).raw(sql)` |
| `await author.books.acreate(...)` | `await aq(author.books).acreate(...)` |
| `await book.tags.aadd(tag)`, `aset()`, `aremove()`, `aclear()` | the same names on `aq(book.tags)` |
| `sync_to_async` around `transaction.atomic()` | `async with async_atomic():` |
| `transaction.on_commit(fn)` | `await on_commit(fn)` |
| `CaptureQueriesContext`, `assertNumQueries` | [`capture_queries()`, `assert_num_queries()`](testing.md) |

**The names on `objects` still run in a thread.** `await Book.objects.aget(pk=1)` raises nothing and does not
use Asyncopation; look for the `a*` methods on `objects`, related managers (`aadd()`, `aset()`, ...) and instances when you migrate. Inside an
`async_atomic` block their writes raise `TransactionEscapeError` and their reads warn
([transactions](transactions.md#djangos-own-methods-are-not-part-of-the-block) has a search for them).

## What behaves differently

- **Lazy access raises.** On objects Asyncopation loaded, `book.author` raises `FieldFetchBlocked` instead of
  `SynchronousOnlyOperation`, in synchronous code too. An object you pass on to code that relies on lazy
  loading (a template, a serializer) needs its relations loaded first.
- **Queries can really run at the same time.** `asyncio.gather()` over ten queries takes up to ten connections
  of the pool, where Django runs them one after another on one. Size the pool for it ([setup](setup.md)).
- **Django's own connection is another session.** What `transaction.atomic()` wrote and did not commit is invisible to
  Asyncopation, and the other way round. Do not mix both in one unit of work: synchronous signal
  receivers, `sync_to_async` helpers and third-party code inside an `async_atomic` block work outside its
  transaction, so a write there raises `TransactionEscapeError` unless you
  [allow it](transactions.md#leaving-the-block-on-purpose).
- **A block that hides a failure raises.** `async_atomic` raises `TransactionManagementError` where
  Django rolls back silently ([transactions](transactions.md)).
- **Your own `save()`, `delete()`, QuerySet and manager methods** are synchronous. A call that would skip one is refused until you say what the
  async version is (`@async_override`), a read such as `acount()` too. `on_delete=SET(function)` with a function that queries needs `@async_version_of` ([writing](writing.md)).
- **Tests.** Django's `TestCase` wraps a test in a transaction on Django's connection. Asyncopation does not see
  what the test created there, and what it writes is not rolled back. Use `RollbackTestCase`, and create the rows with `aobjects`
  ([testing](testing.md)). Tests with factories built on Django's ORM stay with `TransactionTestCase`.
- **MySQL and MariaDB login timeouts.** `OPTIONS["connect_timeout"]` also limits `init_command` and the probe query
  of `setup()` (and of the first query); a slow `init_command` longer than it fails with `OperationalError` 2013
  where Django's `connect_timeout` does not cover it ([MySQL](mysql.md#driver-and-options)).

## What stays with Django

Migrations, the admin, forms and synchronous
views keep using Django's connection, in a thread when called from async code. So do sessions and authentication (`request.auser()`, `aauthenticate()`), until you choose the
[session engine](sessions.md) and the [authentication backend](authentication.md) of Asyncopation. That is safe next to Asyncopation. `ATOMIC_REQUESTS` does not work with async views in Django either: use `@async_atomic` on the view.

## Known limitations

- Databases: PostgreSQL, MySQL, MariaDB and Oracle. SQLite is not supported. Oracle works in python-oracledb's Thin mode only and has
  [differences of its own](oracle.md#what-is-different-on-oracle).
- Django 6.1 only: Asyncopation uses internals of the ORM, so each Django minor needs its own release.
- ASGI only (or the server of [django-bolt](api-frameworks.md#django-bolt)): a pool belongs to an event loop, and under WSGI every async view runs in a loop of its own.
- Refused with `NotImplementedError`, because the async version would skip your code: overrides of `save()` and `delete()`, and of the read and write methods of a QuerySet or
  manager class, without a [declared async version](writing.md#queryset-and-manager-classes-with-their-own-methods), overrides of the internal steps `_insert()`, `_batched_insert()`, `_raw_delete()` and `_earliest()`, and relation
  descriptors of your own.
- Not called, without an error: a `count()` or another read method that a **manager** class overrides, and an `iterator()`: Django's `acount()` and `aiterator()` do not
  call them either. Three more are not called for the rows of a query, although **Django does call them**: an override of `_fetch_all()`, `_prefetch_related_objects()`, `__iter__()`, `aiterator()` or `__aiter__()` ([`manage.py check` names many of them](reading.md#classes-that-change-the-rows-while-they-are-read)), a method set on a QuerySet instance, and one that a package patches onto Django's `QuerySet` class itself. Check the packages that you use for them. `get_queryset()` and chaining methods of your own apply.
- A custom `on_delete` handler gets a collector that records, which has [a part of Django's methods](writing.md#your-own-code-in-a-deletion).
- A cancelled statement on MySQL and MariaDB goes on running on the server, unless you turn on
  `kill_on_cancel` ([MySQL](mysql.md)). On Oracle a statement that waits for a lock goes on too ([Oracle](oracle.md#cancelled-statements)).
- Django's deprecation warnings can point at a file of Asyncopation instead of yours
  ([reading](reading.md)).
- Changing passwords: `DATABASES[alias]["ASYNCOPATION"]["password"]` takes an async function for
  Asyncopation's connections; Django's own connections need a backend subclass in `ENGINE` and
  `ASYNCOPATION["engine"]`. Packages that read their own keys from `OPTIONS`, such as
  django-iam-dbauth, cannot be used on the same alias, and the IAM example was not tested against a
  real RDS instance ([setup](setup.md#passwords-from-a-function)).
