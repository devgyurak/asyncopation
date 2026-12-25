<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/branding/logo/asyncopation-horizontal-on-dark.svg">
    <img alt="Asyncopation" src="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/branding/logo/asyncopation-horizontal-color.svg" width="440">
  </picture>
</p>

**Truly asynchronous execution for the Django ORM**

[Quick start](#quick-start) · [Guide](#guide) · [Moving from Django's async ORM](docs/guide/migration.md) · [API reference](docs/guide/reference.md) · [Korean](README-KO.md)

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
and MariaDB) instead of a thread with `sync_to_async`.

```python
books = await Book.aobjects.filter(published=True).alist()  # native async I/O
await books[0].afetch("author")  # loads the authors of all these books in one query
```

> [!WARNING]
> **Status: pre-alpha.** Reading, relations, writing, deleting and transactions work and are tested against
> Django's own results on PostgreSQL, MySQL and MariaDB. Many-to-many writes (`aadd()`, `aset()`) and `raw()` are not
> implemented yet. The API may still change. See the [known limitations](docs/guide/migration.md#known-limitations)
> and the [plan](docs/design/plan.md).

## Highlights

- **Queries that really run at the same time.** Outside a transaction, every query in an `asyncio.gather()`
  gets its own connection from the pool.
- **The ORM you know.** Models, migrations, managers and QuerySets stay, and results are compared with the synchronous ORM on
  PostgreSQL, MySQL and MariaDB.
- **No hidden queries.** A relation you did not load raises. `afetch()` loads it for all objects of the result in one query.
- **Async transactions.** `async_atomic` has savepoints and `on_commit`, and a write of Django's own that would escape the
  block raises.
- **One view at a time.** It works next to the synchronous ORM, and `aq()` wraps any QuerySet, also of models you cannot edit.

## Quick start

**1. Install it.** You need Python 3.12+, Django 6.1, asgiref 3.13+ and an ASGI server.

```bash
pip install "django-asyncopation[postgresql]"  # or [mysql], for MySQL and MariaDB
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
> Asyncopation for the same reason ([testing](docs/guide/testing.md)).

## Guide

| Page | |
|---|---|
| [Setup](docs/guide/setup.md) | installation, ASGI, connection pools |
| [Moving from Django's core async ORM](docs/guide/migration.md) | what to change, what behaves differently, known limitations |
| [Reading data](docs/guide/reading.md) | `aq()`, `aobjects`, streaming, prefetching, related managers |
| [Loading relations](docs/guide/relations.md) | `afetch()` |
| [Writing and deleting](docs/guide/writing.md) | `asave()`, `acreate()`, bulk writes, signals, `adelete()` |
| [Transactions](docs/guide/transactions.md) | `async_atomic`, `on_commit`, concurrency |
| [MySQL and MariaDB](docs/guide/mysql.md) | mysqlclient, options, cancelled statements |
| [Connection proxies](docs/guide/proxies.md) | PgBouncer, ProxySQL |
| [Observing queries](docs/guide/observing.md) | logging, metrics, interceptors |
| [Testing](docs/guide/testing.md) | counting queries, test databases, tests without one |
| [API reference](docs/guide/reference.md) | every public name and setting |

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
make test-e2e               # boots uvicorn on the harness site (ASYNCOPATION_DB as above)
make bench-micro            # in-process micro-benchmarks
make bench                  # k6 load test: WSGI vs ASGI core vs Asyncopation
make help                   # everything else
```

<details>
<summary>More about the setup: mysqlclient, environment variables, tools</summary>
<br>

mysqlclient is for the MySQL differential tests. With it installed also
run `ASYNCOPATION_REQUIRE_MYSQLDB=1 uv run pytest tests/unit/django_drift tests/unit/compile`: the
MySQL wrapper drift suite and the "no `MySQLdb` is loaded" checks only mean something there (CI runs
them in the integration and Django-main jobs).

`harness/settings.py` reads `ASYNCOPATION_DB`, `ASYNCOPATION_DB_HOST`, `ASYNCOPATION_DB_NAME`,
`ASYNCOPATION_DB_USER`, `ASYNCOPATION_CONN_MAX_AGE`, `ASYNCOPATION_DB_POOL` and `ASYNCOPATION_LOG_LEVEL`. On MySQL/MariaDB the
e2e lifespan tests log the server in, and the `kill_on_cancel` tests the driver, as a user of its own, created through the container's root
account (`ASYNCOPATION_DB_ROOT_PASSWORD`, default `asyncopation`; see the `test-db` skill).

Tooling: uv, pytest (+ pytest-asyncio, pytest-django, pytest-timeout, Hypothesis), ruff (format + lint),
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
- [docs/workflow.md](docs/workflow.md) - the agentic development workflow
- [branding/](branding/README.md) - the logo: files, colours and how to use them
- English is the source language; translated documents use a `-<LANG>` suffix (`README-KO.md`),
  see [docs/i18n.toml](docs/i18n.toml).

## The name

*Syncopation* is an off-beat rhythm; with *async* in front it is also a nod to the guitarist Django Reinhardt, after whom Django is named.

## License

[BSD-3-Clause](LICENSE). Code adapted from other projects is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
