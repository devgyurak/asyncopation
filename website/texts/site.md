# Texts of the website

What the pages of the website say beside the documents of the repository. `scripts/content.mjs` reads it: one text per line, and the same names in every language.

## Landing page

- `landing.lead`: Django still writes the SQL. Asyncopation just runs it async.
- `landing.leadEnd`: No threads, only the event loop.
- `landing.start`: Get started
- `landing.alpha`: alpha
- `landing.database`: Database
- `landing.copy`: Copy
- `landing.copied`: Copied
- `landing.django`: Django’s async ORM
- `landing.djangoHow`: one thread, one after another
- `landing.oursHow`: event loop, a connection each
- `landing.done`: done
- `landing.time`: time
- `landing.sketch`: Three queries in one <code>asyncio.gather()</code>. A sketch, not a measurement.
- `landing.replay`: Play again
- `landing.times`: the requests per second of “{config}”
- `landing.rate`: requests per second
- `landing.latency`: p95 latency
- `landing.config`: Set-up
- `landing.noPool`: Django has no connection pool for MySQL, so its async ORM opens a connection for every request.
- `landing.fair`: This is the best case for Asyncopation: the site has no synchronous middlewares, and the database runs in memory on the same machine. Asyncopation is for applications that need ASGI.
- `landing.notes`: How to read these numbers
- `landing.method`: Method, ranges, MariaDB and Oracle
- `landing.compare`: The same view, without the thread
- `landing.compareText`: Your QuerySets stay. What changes is the call that runs them.
- `landing.compareLink`: Every call and its replacement
- `landing.highlights`: What you get
- `landing.guide`: Guide
- `landing.releases`: Release notes
- `landing.latest`: Latest version
- `landing.decisions`: Design decisions
- `landing.license`: BSD-3-Clause license

## Menu

- `menu.start`: Start
- `menu.orm`: The ORM
- `menu.apis`: Django and APIs
- `menu.databases`: Databases
- `menu.operations`: Testing and operations
- `menu.reference`: Reference

## Search engines

- `search.name`: Asyncopation for Django
- `search.home.title`: Asyncopation: truly async execution for the Django ORM
- `search.home`: Django still writes the SQL. Asyncopation just runs it async, on PostgreSQL, MySQL, MariaDB and Oracle. No threads, only the event loop.
- `search.share`: Asyncopation: truly asynchronous execution for the Django ORM
- `search.releases`: All releases of Asyncopation, the async execution layer for the Django ORM: new features, fixes, security notes and breaking changes.
- `search.setup`: Install Asyncopation for PostgreSQL, MySQL, MariaDB or Oracle, wrap the ASGI application of your Django project, and size the connection pools.
- `search.migration`: Move a Django project from aget(), asave() and sync_to_async to Asyncopation, one view at a time: what to change and what behaves differently.
- `search.reading`: Run any Django QuerySet without a thread: await aq(queryset).alist(), stream many rows with aiterator(), prefetch relations, and run raw SQL.
- `search.relations`: Load relations and deferred fields in async Django code with afetch(): one query for many objects, and an error instead of a hidden query.
- `search.writing`: Create, save, update and delete Django models in async views with acreate(), asave(), bulk writes and adelete(), including many-to-many relations.
- `search.transactions`: async_atomic is transaction.atomic for async Django: savepoints, on_commit, errors and cancellation. Outside a block, asyncio.gather runs queries in parallel.
- `search.sessions`: Read and write Django's database sessions in async views without a thread: one setting keeps them on the async connections of Asyncopation.
- `search.authentication`: Read the user, check permissions and log in from async Django views on async connections, with a replacement for Django's ModelBackend.
- `search.api-frameworks`: Use Asyncopation with django-ninja, adrf (Django REST framework), django-modern-rest and django-bolt: tested examples and pagination adapters.
- `search.mysql`: The async Django ORM on MySQL and MariaDB with asyncmy: driver options, cancelled statements and kill_on_cancel, streams and session state.
- `search.oracle`: The async Django ORM on Oracle with python-oracledb in Thin mode: installation, options, cancelled statements, and what is different on Oracle.
- `search.proxies`: Run async Django with Asyncopation behind PgBouncer or ProxySQL: which pooling modes work, tested versions, and the settings each of them needs.
- `search.observing`: See every query of your async Django code: observers for slow query logs and metrics, and interceptors that run around each query.
- `search.testing`: Test async Django code that uses Asyncopation: RollbackTestCase undoes each test, queries can be counted, and upper layers need no database.
- `search.reference`: Every public name and setting of Asyncopation: aq, AsyncObjects, afetch, async_atomic, observe, the testing helpers, and the options in DATABASES.

## Alert boxes

- `box.important`: Important
- `box.warning`: Warning
- `box.caution`: Caution

## Starlight

- `starlight.i18n.untranslatedContent`: The release notes are in English only.
- `starlight.pagefind.clear_search`: Clear
- `starlight.pagefind.load_more`: Load more results
- `starlight.pagefind.search_label`: Search this site
- `starlight.pagefind.filters_label`: Filters
- `starlight.pagefind.zero_results`: No results for [SEARCH_TERM]
- `starlight.pagefind.many_results`: [COUNT] results for [SEARCH_TERM]
- `starlight.pagefind.one_result`: [COUNT] result for [SEARCH_TERM]
- `starlight.pagefind.alt_search`: No results for [SEARCH_TERM]. Showing results for [DIFFERENT_TERM] instead
- `starlight.pagefind.search_suggestion`: No results for [SEARCH_TERM]. Try one of the following searches:
- `starlight.pagefind.searching`: Searching for [SEARCH_TERM]...
