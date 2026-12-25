<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/branding/logo/asyncopation-horizontal-on-dark.svg">
    <img alt="Asyncopation" src="https://raw.githubusercontent.com/devgyurak/asyncopation/develop/branding/logo/asyncopation-horizontal-color.svg" width="440">
  </picture>
</h1>

Truly asynchronous execution for the Django ORM. Django still builds the SQL; Asyncopation runs it on native async
drivers (psycopg 3 for PostgreSQL, asyncmy for MySQL and MariaDB) instead of a thread with `sync_to_async`.

```python
books = await Book.aobjects.filter(published=True).alist()  # native async I/O
await books[0].afetch("author")  # loads the authors of all these books in one query
```

> **Status: pre-alpha.** Reading, relations, writing, deleting and transactions work and are tested against
> Django's own results on PostgreSQL, MySQL and MariaDB. Many-to-many writes (`aadd()`, `aset()`) and `raw()` are not
> implemented yet. The API may still change. See the [known limitations](docs/guide/migration.md#known-limitations)
> and the [plan](docs/design/plan.md).

| | |
|---|---|
| PyPI | `django-asyncopation` |
| import | `asyncopation` |
| Requires | Python 3.12+, Django 6.1, asgiref 3.13+, ASGI |
| Name | *syncopation* (an off-beat rhythm) + *async*; a nod to Django Reinhardt |

Translations: [Korean](README-KO.md)

## Quick start

```bash
pip install "django-asyncopation[postgresql]"  # or [mysql], for MySQL and MariaDB
```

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

> **Write `await asave(book)`, not `await book.asave()`.** The second one is Django's: it saves on another connection, so inside
> `async_atomic` it raises `TransactionEscapeError`. The same goes for `book.adelete()`, `Book.objects.acreate()` and `book.tags.aadd()`
> ([transactions](docs/guide/transactions.md#djangos-own-methods-are-not-part-of-the-block)). Django's `TestCase` does not work with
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
- [branding/](branding/README.md) - the logo: files, colours and how to use them
- English is the source language; translated documents use a `-<LANG>` suffix (`README-KO.md`),
  see [docs/i18n.toml](docs/i18n.toml).
