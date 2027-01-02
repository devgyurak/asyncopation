# API reference

Every public name, with the page that explains it. Anything else, and every module or attribute that starts
with an underscore, is internal and may change without notice.

## `asyncopation`

| Name | What it does |
|---|---|
| `aq(queryset_or_manager)` | an [`AsyncQuerySet`](reading.md) around a QuerySet, a manager or a related manager |
| `AsyncObjects()` | [`aobjects = AsyncObjects()`](reading.md#aobjects-the-manager-level) on a model; `AsyncObjects.attach(Model)` for one you cannot edit; subclass it for your own async manager methods. `manage.py check` warns about [classes that change the rows while they are read](reading.md#classes-that-change-the-rows-while-they-are-read) (`asyncopation.W004`) |
| `AsyncQuerySet` | the type `aq()` returns; never created by hand |
| `declare(queryset)` | a [query compiled once](reading.md#queries-that-run-often-declare) and evaluated with other values |
| `Param(name)` | the place of a value in it |
| `DeclaredQuery` | what `declare()` returns: `await q.alist(**values)`, `q.aget(**values)`, `q.afirst(**values)` |
| `AsyncRawQuerySet` | the type [`raw()`](reading.md#raw-sql-raw) returns, and `aq()` for a `RawQuerySet` |
| `await afetch(instance, name, *, mode=AFETCH_PEERS)` | loads a [relation or deferred field](relations.md) and returns it |
| `await aprefetch_related_objects(instances, *lookups)` | [`prefetch_related()`](reading.md#prefetch_related) for objects that are loaded already |
| `AFETCH_PEERS`, `AFETCH_ONE` | load for every object of the same query, or for this one only |
| `AsyncFetch()` | `afetch = AsyncFetch()` on a model gives `await obj.afetch(name)`; `AsyncFetch.attach(Model)` |
| `await asave(obj, *, force_insert, force_update, using, update_fields)` | [`obj.save()`](writing.md) |
| `await asave_base(obj, ..., behind=None)` | what a model's own `asave()` calls instead of `super().save()` |
| `await adelete_base(obj, ..., behind=None)` | what a model's own `adelete()` calls instead of `super().delete()` |
| `aq_base(queryset_or_manager, *, behind=None)` | what the async version of a [QuerySet or manager method](writing.md#queryset-and-manager-classes-with-their-own-methods) uses instead of `super()` |
| `@async_version_of(function)` | declares the async version of a [`SET()` function, a default or an `on_delete` handler](writing.md#your-own-code-in-a-deletion) |
| `@async_override` | marks an `async def a<name>()` of a model, QuerySet or manager class as the async version of its `<name>()`; for `save()` [`manage.py check`](writing.md#models-that-override-save) reports a model that lacks one as `asyncopation.W001` |
| `await arefresh_from_db(obj, *, using=None, fields=None, from_queryset=None)` | [`obj.refresh_from_db()`](writing.md#reloading-an-instance) |
| `AsyncModel` | a mixin, `class Book(AsyncModel, models.Model)`: [`obj.asave()`, `obj.adelete()` and `obj.arefresh_from_db()`](writing.md#asyncmodel-djangos-spelling) on Asyncopation's connection; `manage.py check` reports overrides without an `async def` version as `asyncopation.W001` and `asyncopation.W002` |
| `await adelete(obj, *, using=None, keep_parents=False)` | [`obj.delete()`](writing.md#deleting) |
| `async_atomic(using=None, savepoint=True, durable=False)` | [`transaction.atomic`](transactions.md): `async with`, or a decorator for coroutine functions |
| `await on_commit(func, using=None, robust=False)` | runs `func` after the outermost block commits |
| `await aprime_content_types(*models, using=None, for_concrete_models=True)` | fills Django's ContentType cache for [generic relations](reading.md#related-managers-and-generic-relations) |
| `await setup(aliases=None)` | opens the pools of the running event loop ([setup](setup.md)) |
| `await close(timeout=None)` | closes them; 10 seconds by default |
| `configure()` | reads `DATABASES` again; `AppConfig.ready()` does it at startup |
| `observe(fn, *, params=False)` | `with observe(fn):` reports [every query](observing.md) to a function |
| `intercept(fn)` | `with intercept(fn):` wraps every statement in an async function |
| `allow_django_connection()` | `with allow_django_connection():` lets [Django's own connection](transactions.md#leaving-the-block-on-purpose) write inside an open block |
| `ConcurrentQueryError` | a connection that belongs to one task was used by another, or while busy |
| `SyncEvaluationError` | a synchronous evaluation (`list()`, `len()`, `get()`) of an `aq()` QuerySet, or a QuerySet given to `aprefetch_related_objects()` |
| `TransactionEscapeError` | Django's own connection was about to [write inside an open block](transactions.md#djangos-own-methods-are-not-part-of-the-block), or, in a test that rolls back, to [load or delete a stored session](sessions.md#in-tests) |
| `TransactionEscapeWarning` | it read there; a `RuntimeWarning` |

## `AsyncQuerySet` and `AsyncObjects`

| | Methods |
|---|---|
| Read | `alist()`, `aget()`, `afirst()`, `alast()`, `aearliest()`, `alatest()`, `acount()`, `aexists()`, `acontains()`, `aaggregate()`, `ain_bulk()`, `aexplain()`, `aiterator()` |
| Raw SQL | [`raw()`](reading.md#raw-sql-raw), an `AsyncRawQuerySet` with `alist()`, `async for`, `prefetch_related()`, `using()` |
| Write | `acreate()`, `abulk_create()`, `aget_or_create()`, `aupdate_or_create()`, `aupdate()`, `abulk_update()` |
| Related managers only | [`aadd()`, `aremove()`, `aclear()`, `aset()`](writing.md#adding-to-a-relation) on `aq(book.tags)` |
| `AsyncQuerySet` only | `adelete()`, `async for`, slicing, `\|`, `&`, `^`, `.queryset` (the Django QuerySet inside) |

Except `alist()`, which returns the rows as a list, each has the arguments and the result of the
Django method of the same name. Everything else (`filter()`, `order_by()`, your own QuerySet and manager
methods) is Django's, and a QuerySet it returns is wrapped again.

## `asyncopation.connection`

| Name | What it does |
|---|---|
| `asyncopation.asgi.get_asgi_application()` | Django's, with a handler that starts a thread only for a request that needs one ([setup](setup.md)) |
| `asyncopation.connection.asgi.LifespanApp(app)` | opens the pools at the server's startup and closes them at its shutdown |
| `add_observer(fn, *, params=False)`, `remove_observer(fn)` | observers for the whole process |
| `add_interceptor(fn)`, `remove_interceptor(fn)` | interceptors for the whole process |
| `QueueObserver(maxsize=1000)` | hands the events to an async consumer |
| `QueryEvent` | what an observer gets |
| `pool_stats(alias="default")` | connections in use, idle and waited for in the pool of this event loop, as a `PoolStats` ([observing](observing.md#pool-numbers)) |

`setup`, `close`, `configure`, `observe` and `intercept` are here too.

## `asyncopation.testing`

| Name | What it does |
|---|---|
| `capture_queries(using="default", *, params=False)` | the queries of a block ([testing](testing.md)); returns a `QueryCapture` of `CapturedQuery` |
| `assert_num_queries(n, *, using="default")` | fails when a block runs another number of queries |
| `rolled_back(*aliases, timeout=5.0)` | an async context manager: rolls back what the test writes ([testing](testing.md#tests-that-roll-back)) |
| `AsyncClient()` | Django's `AsyncClient`, for tests that roll back: it saves the [session](sessions.md#in-tests) of a request, and a [login](authentication.md#in-tests), in the transaction of the test. `RollbackTestCase.async_client` is one |
| `RollbackTestCase` | a Django `TestCase` whose async tests roll back, with `asyncSetUp()`, `asyncTearDown()` and the attribute `rollback_timeout` (5.0) |
| `RecordingDriver(capabilities=None)` | a driver without a database: queued results in, a log of `Statement`s out; its connections are `RecordingConnection`s |
| `ExecResult`, `Capabilities` | a statement's result, and what a driver can do |
| `NoQueuedResult` | a statement ran and no result was queued for it |

## `asyncopation.auth`

| Name | What it does |
|---|---|
| `await alogin(request, user, backend=None)` | [`django.contrib.auth.alogin()`](authentication.md) that writes `last_login` on Asyncopation's connection |
| `backends.ModelBackend` | Django's `ModelBackend` with async methods on Asyncopation's connections, for `AUTHENTICATION_BACKENDS`; [subclass it](authentication.md#a-user-model-or-backend-of-your-own) to change who may log in |

## Settings

| Setting | Database | |
|---|---|---|
| `DATABASES[alias]["OPTIONS"]["pool"]` | PostgreSQL | options of `psycopg_pool.AsyncConnectionPool` ([setup](setup.md)) |
| `DATABASES[alias]["OPTIONS"]["connect_timeout"]` | MySQL, MariaDB | seconds for each login of `setup()` / lazy open, 10 by default; covers `init_command` and the probe query ([MySQL](mysql.md#driver-and-options)) |
| `DATABASES[alias]["ASYNCOPATION"]["pool"]` | MySQL, MariaDB, Oracle | `min_size`, `max_size`, `timeout`, `max_waiting`, `max_idle` ([MySQL](mysql.md), [Oracle](oracle.md)) |
| `DATABASES[alias]["ASYNCOPATION"]["kill_on_cancel"]` | MySQL, MariaDB | stops the statement of a cancelled task on the server |
| `DATABASES[alias]["ASYNCOPATION"]["password"]` | all | async function called for every connection; returns a `str` ([setup](setup.md#passwords-from-a-function)) |
| `DATABASES[alias]["ASYNCOPATION"]["engine"]` | all | canonical engine beside a project backend in `ENGINE` ([setup](setup.md#a-backend-of-your-project)) |
| `DATABASES[alias]["CONN_HEALTH_CHECKS"]` | all | checks a connection at every borrow, one more round trip ([setup](setup.md#connection-pools)) |
| `DATABASES[alias]["DISABLE_SERVER_SIDE_CURSORS"]` | all | as in Django; needed [behind some poolers](proxies.md) |
| `SESSION_ENGINE = "asyncopation.sessions.db"` | all | [database sessions](sessions.md) on Asyncopation's connections |
| `AUTHENTICATION_BACKENDS = ["asyncopation.auth.backends.ModelBackend", ...]` | all | [users and permissions](authentication.md) on Asyncopation's connections |
