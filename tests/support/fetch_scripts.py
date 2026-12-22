"""Isolated-interpreter checks of the fetch API without `django.contrib.contenttypes` in
`INSTALLED_APPS` (ADR-0010 Decision 2: the GenericForeignKey classes are imported only when the app
is installed, because `contenttypes.fields` imports its models)."""

from __future__ import annotations

from typing import Any

from tests.support.lifecycle_scripts import _HEAD

_MODELS = """
from django.apps.registry import Apps
from django.db import models
registry = Apps()
class Author(models.Model):
    name = models.CharField(max_length=100)
    class Meta:
        app_label = "no_contenttypes"
        apps = registry
        db_table = "catalog_author"
        managed = False
class Book(models.Model):
    title = models.CharField(max_length=200)
    author = models.ForeignKey(Author, on_delete=models.DO_NOTHING, related_name="books")
    class Meta:
        app_label = "no_contenttypes"
        apps = registry
        db_table = "catalog_book"
        managed = False
"""

_REPORT = """
print(
    "django.contrib.contenttypes" in settings.INSTALLED_APPS,
    "django.contrib.contenttypes.fields" in sys.modules,
)
"""


def _settings(database: dict[str, Any]) -> str:
    return f"""
from django.conf import settings
settings.configure(
    DATABASES={{"default": {database!r}}}, USE_TZ=True, TIME_ZONE="UTC",
    INSTALLED_APPS=["asyncopation"],
)
import django
django.setup()
"""


def import_and_refuse_script() -> str:
    """Import `asyncopation.fetch` and let `afetch()` refuse a related manager (no database)."""
    database = {"ENGINE": "django.db.backends.postgresql", "NAME": "x"}
    return (
        _HEAD
        + _settings(database)
        + _MODELS
        + """
import asyncio
import asyncopation.fetch
from asyncopation import afetch
author = Author(pk=1)
author._state.adding = False
try:
    asyncio.run(afetch(author, "books"))
except TypeError as exc:
    print("TypeError", "aq(instance.books)" in str(exc))
"""
        + _REPORT
    )


def afetch_script(database: dict[str, Any]) -> str:
    """`alist()` three books of the seed, then `afetch()` the first one's author (the peers'
    authors load in one query) on ``database`` (the test database's settings)."""
    return (
        _HEAD
        + _settings(database)
        + _MODELS
        + """
import asyncio
from asyncopation import aq, afetch, close
async def main():
    books = await aq(Book.objects.order_by("pk")[:3]).alist()
    author = await afetch(books[0], "author")
    print(type(author).__name__, all("author" in book._state.fields_cache for book in books))
    await close()
asyncio.run(main())
"""
        + _REPORT
    )


def database_settings(settings_dict: dict[str, Any]) -> dict[str, Any]:
    """The connection settings of ``settings_dict`` a subprocess needs to reach the same database."""
    keys = ("ENGINE", "NAME", "USER", "PASSWORD", "HOST", "PORT", "OPTIONS")
    return {key: settings_dict[key] for key in keys if settings_dict.get(key) not in (None, "")}
