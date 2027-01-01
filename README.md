<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/branding/logo/asyncopation-horizontal-on-dark.svg">
    <img alt="Asyncopation" src="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/branding/logo/asyncopation-horizontal-color.svg" width="440">
  </picture>
</p>

**Truly asynchronous execution for the Django ORM**

[Website](https://asyncopation.devgyurak.com/) · [Quick start](#quick-start) · [Guide](#guide) · [Moving from Django's async ORM](docs/guide/migration.md) · [API reference](docs/guide/reference.md) · [Spanish](README-ES.md) · [Korean](README-KO.md) · [Portuguese](README-PT.md)

[![CI](https://github.com/devgyurak/asyncopation/actions/workflows/ci.yml/badge.svg?branch=develop)](https://github.com/devgyurak/asyncopation/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-4A515B)](pyproject.toml)
[![Django 6.1](https://img.shields.io/badge/django-6.1-4A515B)](docs/guide/migration.md#known-limitations)
[![License: BSD-3-Clause](https://img.shields.io/badge/license-BSD--3--Clause-4A515B)](LICENSE)

<br>

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/docs/images/gather-dark.svg">
    <img alt="Three queries in one asyncio.gather(): Django's async ORM runs them one after another in one thread, Asyncopation runs them at the same time, each on its own connection" src="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/docs/images/gather-light.svg" width="760">
  </picture>
</p>

<sub>Three queries in one <code>asyncio.gather()</code>. A sketch, not a measurement.</sub>

<br>

</div>

Django still builds the SQL. Asyncopation runs it on native async drivers (psycopg 3 for PostgreSQL, asyncmy for MySQL
and MariaDB, python-oracledb for Oracle) instead of a thread with `sync_to_async`.

```python
books = await Book.aobjects.filter(published=True).alist()  # native async I/O
await books[0].afetch("author")  # loads the authors of all these books in one query
```

> [!WARNING]
> **Status: alpha.** Reading, relations, writing, deleting and transactions work and are tested against
> Django's own results on PostgreSQL, MySQL, MariaDB and Oracle. The API may still change. See the [known limitations](docs/guide/migration.md#known-limitations)
> and the [plan](docs/design/plan.md).

## Highlights

- **Queries that really run at the same time.** Outside a transaction, every query in an `asyncio.gather()`
  gets its own connection from the pool.
- **The ORM you know.** Models, migrations, managers and QuerySets stay, and results are compared with the synchronous ORM on
  PostgreSQL, MySQL, MariaDB and Oracle.
- **No hidden queries.** A relation you did not load raises. `afetch()` loads it for all objects of the result in one query.
- **Async transactions.** `async_atomic` has savepoints and `on_commit`, and a write of Django's own that would escape the
  block raises.
- **One view at a time.** It works next to the synchronous ORM, and `aq()` wraps any QuerySet, also of models you cannot edit.

## Quick start

**1. Install it.** You need Python 3.12+, Django 6.1 (6.1.4 or later), asgiref 3.13+ and an ASGI server.
The PostgreSQL extra needs `psycopg-pool>=3.3`.

```bash
pip install "django-asyncopation[postgresql]"  # or [mysql], for MySQL and MariaDB, or [oracle]
```

**2. Add the app and wrap the ASGI application.**

```python
# settings.py: DATABASES stays as it is
INSTALLED_APPS = ["asyncopation", ...]

# asgi.py: opens the connection pools at startup and closes them at shutdown
from asyncopation.asgi import get_asgi_application
from asyncopation.connection.asgi import LifespanApp

application = LifespanApp(get_asgi_application())
```

Run it with an ASGI server, in development too (`uvicorn mysite.asgi:application --reload`): `manage.py runserver` is WSGI and
opens a new pool for every request ([setup](docs/guide/setup.md)).

**3. Give your models the async managers.**

```python
# models.py
from asyncopation import AsyncFetch, AsyncObjects
from django.db import models


class Book(models.Model):
    title = models.CharField(max_length=200)
    author = models.ForeignKey("Author", on_delete=models.CASCADE)

    objects = models.Manager()  # the synchronous ORM stays
    aobjects = AsyncObjects()
    afetch = AsyncFetch()
```

**4. Query.**

```python
# views.py
import asyncio

from asyncopation import aq, asave, async_atomic


async def dashboard(request):
    books, total = await asyncio.gather(  # two queries at the same time, on two connections
        Book.aobjects.select_related("author").order_by("-id")[:20].alist(),
        Book.aobjects.acount(),
    )
    ...


async def rename(request, pk):
    async with async_atomic():
        book = await aq(Book.objects.select_for_update()).aget(pk=pk)
        book.title = request.POST["title"]
        await asave(book)
    ...
```

A model you cannot edit works with `aq(User.objects.filter(...))`. What was not loaded raises instead of querying
behind your back: `book.author` needs `select_related("author")` or `await book.afetch("author")`.

> [!IMPORTANT]
> **Write `await asave(book)`, not `await book.asave()`.** The second one is Django's: it saves on another connection, so inside
> `async_atomic` it raises `TransactionEscapeError`. The same goes for `book.adelete()`, `Book.objects.acreate()` and `book.tags.aadd()`
> ([transactions](docs/guide/transactions.md#djangos-own-methods-are-not-part-of-the-block)). To keep Django's spelling for the instance
> methods, declare the model as `class Book(AsyncModel, models.Model)` ([writing](docs/guide/writing.md#asyncmodel-djangos-spelling)). Django's `TestCase` does not work with
> Asyncopation for the same reason: use `RollbackTestCase` ([testing](docs/guide/testing.md)).

## Guide

The guide is also on **[asyncopation.devgyurak.com](https://asyncopation.devgyurak.com/)**, with search.

| Page | |
|---|---|
| [Setup](docs/guide/setup.md) | installation, ASGI, connection pools |
| [Moving from Django's core async ORM](docs/guide/migration.md) | what to change, what behaves differently, known limitations |
| [Reading data](docs/guide/reading.md) | `aq()`, `aobjects`, streaming, prefetching, related managers |
| [Loading relations](docs/guide/relations.md) | `afetch()` |
| [Writing and deleting](docs/guide/writing.md) | `asave()`, `acreate()`, bulk writes, signals, `adelete()` |
| [Transactions](docs/guide/transactions.md) | `async_atomic`, `on_commit`, concurrency |
| [Sessions](docs/guide/sessions.md) | database sessions without a thread |
| [Authentication](docs/guide/authentication.md) | users, permissions and logins on Asyncopation's connections |
| [API frameworks](docs/guide/api-frameworks.md) | django-modern-rest, django-ninja, django-bolt and adrf, with adapters for their pagination and generic views |
| [MySQL and MariaDB](docs/guide/mysql.md) | mysqlclient, options, cancelled statements |
| [Oracle](docs/guide/oracle.md) | Thin mode, options, cancelled statements, what is different |
| [Connection proxies](docs/guide/proxies.md) | PgBouncer, ProxySQL |
| [Observing queries](docs/guide/observing.md) | logging, metrics, interceptors |
| [Testing](docs/guide/testing.md) | tests that roll back, counting queries, tests without a database |
| [API reference](docs/guide/reference.md) | every public name and setting |

## Benchmarks

Requests per second and p95 latency of one Django site, 50 concurrent clients, median of five runs on one machine:

| PostgreSQL | WSGI, sync ORM | ASGI, Django async | ASGI, Django async + its pool | ASGI, Asyncopation |
|---|---|---|---|---|
| One row by primary key | 3,923 / 26 ms | 1,014 / 77 ms | 3,080 / 23 ms | 7,906 / 11 ms |
| Three independent queries (only Asyncopation runs them at the same time) | 2,583 / 32 ms | 875 / 98 ms | 2,039 / 40 ms | 3,894 / 24 ms |
| 20 rows and a relation | 2,469 / 42 ms | 1,006 / 79 ms | 1,787 / 41 ms | 3,297 / 24 ms |
| Insert in a transaction | 2,434 / 47 ms | 1,006 / 76 ms | 1,994 / 39 ms | 4,270 / 22 ms |
| Database connections (peak) | 39-40 | 44-49 | 40 | 36-40 |
| Memory, MB | 272-275 | 333-342 | 337-342 | 330-332 |

| MySQL | WSGI, sync ORM | ASGI, Django async | ASGI, Asyncopation |
|---|---|---|---|
| One row by primary key | 4,158 / 25 ms | 711 / 107 ms | 7,703 / 12 ms |
| Three independent queries (only Asyncopation runs them at the same time) | 2,933 / 31 ms | 683 / 115 ms | 3,653 / 41 ms |
| 20 rows and a relation | 2,680 / 33 ms | 778 / 97 ms | 2,998 / 44 ms |
| Insert in a transaction | 3,116 / 27 ms | 661 / 104 ms | 3,065 / 39 ms |
| Database connections (peak) | 40 | 43-49 | 35-40 |
| Memory, MB | 317-321 | 393-476 | 288-328 |

- On PostgreSQL, Asyncopation has 1.8-2.6 times the throughput of Django's async ORM with Django's pool. The ORM gives 1.2-1.4 times, our ASGI
  handler the rest, and only without synchronous middlewares: this site has none. "Django async" without the pool opens a connection per request.
- Django has no pool for MySQL and MariaDB, so there the difference contains the cost of those connections. The MySQL table is from before a change
  that shortened the p95 of Asyncopation when requests wait for a connection.
- It mostly has more throughput than WSGI here (on MySQL not for the insert, and on MySQL its p95 is mostly higher), but that is no reason to move to ASGI: it takes a site without synchronous middlewares, and on a machine with 4 CPUs, before we
  had the handler, WSGI was faster. Asyncopation is for applications that need ASGI.
- On Oracle, measured on machines with 4 CPUs, it has 1.9-2.6 times the throughput of Django's async ORM with Django's pool, and about that of WSGI.
- The database ran on the same machine, in memory and without waiting for the disk, so writes are faster than on a real server.
- The machine was busy and single runs differ a lot. The ranges, MariaDB, Oracle and the method are in [docs/benchmarks.md](docs/benchmarks.md).

## Development

Requirements: [uv](https://docs.astral.sh/uv/), Docker and the build dependencies of `mysqlclient`
(`brew install mysql-client pkg-config` or `apt install libmysqlclient-dev`).

```bash
uv sync --group mysql-sync   # dev + e2e groups + mysqlclient (a plain `uv sync` removes it)
make db-up                  # PostgreSQL, MySQL, MariaDB via docker compose (tmpfs)
make check                  # ruff + ty + import-linter + guards + agent config sync + unit tests
make test-int               # integration tests (ASYNCOPATION_DB=postgresql|mysql|mariadb)
make proxy-up && make test-proxy  # PgBouncer session/transaction mode: measurements + suite subset
make proxysql-up && make test-proxysql  # the same for ProxySQL in front of MySQL and MariaDB
make oracle-up && make test-oracle  # Oracle Database Free (7 GB of disk), about 40 minutes
make test-e2e               # boots uvicorn on the harness site and the API framework examples (ASYNCOPATION_DB as above)
make bench-micro            # in-process micro-benchmarks
make bench                  # k6 load test: WSGI vs ASGI core vs Asyncopation
make bench-external-wait    # connections while requests wait for another service (PostgreSQL)
make website                # the website from the guide, with its links checked (needs node)
make help                   # everything else
```

<details>
<summary>More about the setup: mysqlclient, environment variables, tools</summary>
<br>

mysqlclient is for the MySQL differential tests. With it installed also
run `ASYNCOPATION_REQUIRE_MYSQLDB=1 uv run pytest tests/unit/django_drift tests/unit/compile`: the
MySQL wrapper drift suite and the "no `MySQLdb` is loaded" checks only mean something there (CI runs
them in the integration and Django-main jobs).

`harness/settings.py` reads `ASYNCOPATION_DB`, `ASYNCOPATION_DB_HOST`, `ASYNCOPATION_DB_NAME`, `ASYNCOPATION_TEST_DB_NAME`,
`ASYNCOPATION_DB_USER`, `ASYNCOPATION_CONN_MAX_AGE`, `ASYNCOPATION_DB_POOL` and `ASYNCOPATION_LOG_LEVEL`. On MySQL/MariaDB the
e2e lifespan tests log the server in, and the `kill_on_cancel` tests the driver, as a user of its own, created through the container's root
account (`ASYNCOPATION_DB_ROOT_PASSWORD`, default `asyncopation`; see the `test-db` skill).

Tooling: uv, pytest (+ pytest-asyncio, pytest-django, pytest-timeout, pytest-xdist, Hypothesis), ruff (format + lint),
ty (types), import-linter (layers), project guards in `tools/guards`, k6 (load).

</details>

The repository is set up for Claude Code, Codex and Pi as first-class citizens. Start with
[docs/workflow.md](docs/workflow.md); agents read [AGENTS.md](AGENTS.md) (Claude Code via
[CLAUDE.md](CLAUDE.md)).

## Project documents

- [docs/design/plan.md](docs/design/plan.md) - background, design, roadmap
- [docs/architecture.md](docs/architecture.md) - layers and invariants
- [docs/adr/](docs/adr/) - architecture decision records
- [docs/proxy-measurements.md](docs/proxy-measurements.md) - measured behaviour behind connection proxies (PgBouncer, ProxySQL; issue #89)
- [docs/benchmarks.md](docs/benchmarks.md) - load benchmarks: numbers and method
- [docs/free-threading.md](docs/free-threading.md) - threads against processes on Python without the GIL, measured
- [docs/workflow.md](docs/workflow.md) - the agentic development workflow
- [branding/](branding/README.md) - the logo: files, colours and how to use them
- English is the source language; translated documents use a `-<LANG>` suffix (`README-KO.md`),
  see [docs/i18n.toml](docs/i18n.toml).

## The name

*Syncopation* is an off-beat rhythm; with *async* in front it is also a nod to the guitarist Django Reinhardt, after whom Django is named.

## License

[BSD-3-Clause](LICENSE). Code adapted from other projects is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
