"""`aprime_content_types` scenarios over a recording driver (no database), and a proxy model in a
private app registry for the cache keys (ADR-0012)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.apps.registry import Apps
from django.db import models

from harness.catalog.models import Author, Book, Comment
from tests.support.engine.evaluate import CompileEnv
from tests.support.related_managers import isolated_content_type_cache

registry = Apps()
LABEL = "content_types_unit"


class Gadget(models.Model):
    class Meta:
        app_label = LABEL
        apps = registry

    def __str__(self) -> str:
        return f"gadget {self.pk}"


class GadgetProxy(Gadget):
    class Meta:
        app_label = LABEL
        apps = registry
        proxy = True


# (id, app_label, model): the columns of a ContentType SELECT, in order.
ROWS = {
    "author": (7, "catalog", "author"),
    "book": (8, "catalog", "book"),
    "comment": (9, "catalog", "comment"),
    "gadget": (20, LABEL, "gadget"),
    "gadgetproxy": (21, LABEL, "gadgetproxy"),
}
MODELS: dict[str, Any] = {
    "author": Author,
    "book": Book,
    "comment": Comment,
    "gadget": Gadget,
    "gadgetproxy": GadgetProxy,
}


@dataclass(frozen=True)
class Primed:
    statements: list[Any]
    cached: dict[str, set[Any]]  # alias -> the cache keys
    error: str


def _cache() -> dict[str, dict[Any, Any]]:
    from django.contrib.contenttypes.models import ContentType

    return ContentType.objects._cache  # ty: ignore[missing-attribute] - missing from django-types


def precache(alias: str, *names: str) -> None:
    """Put ContentType rows into the cache as a sync lookup would have left them."""
    from django.contrib.contenttypes.models import ContentType

    for name in names:
        pk, app_label, model = ROWS[name]
        ContentType.objects._add_to_cache(  # ty: ignore[missing-attribute] - missing from django-types
            alias, ContentType(id=pk, app_label=app_label, model=model)
        )


async def prime(
    env: CompileEnv,
    *names: str,
    rows: tuple[str, ...] = (),
    precached: tuple[str, ...] = (),
    precached_on: str | None = None,
    instance: bool = False,
    **kwargs: Any,
) -> Primed:
    """`aprime_content_types(<models of names>, **kwargs)` on an isolated cache, the driver
    answering `rows`: the statements it ran, the cache keys per alias afterwards, the error."""
    from asyncopation import aprime_content_types

    alias = kwargs.get("using") or "default"
    if alias in env.drivers:
        env.drivers[alias].queue([ROWS[name] for name in rows])
    targets = [MODELS[name](pk=1) if instance else MODELS[name] for name in names]
    with isolated_content_type_cache():
        precache(precached_on or alias, *precached)
        error = "none"
        try:
            await aprime_content_types(*targets, **kwargs)
        except Exception as exc:
            error = f"{type(exc).__qualname__}: {exc}"
        cached = {name: set(keys) for name, keys in _cache().items()}
    statements = list(env.drivers[alias].statements) if alias in env.drivers else []
    return Primed(statements, cached, error)


def statement_sql(primed: Primed) -> str:
    (statement,) = primed.statements
    return statement[1]


async def prime_in_pin(env: CompileEnv) -> tuple[int, int]:
    """`aprime_content_types(Author)` inside `pin("default")`: (statements, borrows). A borrowed
    executor would borrow a second connection; the pinned one keeps the pin's."""
    from asyncopation import aprime_content_types
    from asyncopation.connection.executor import pin

    env.default.queue([ROWS["author"]])
    with isolated_content_type_cache():
        async with pin("default"):
            await aprime_content_types(Author)
    return len(env.default.statements), env.default.borrows


@dataclass(frozen=True)
class Routed:
    router_reads: list[str]
    cached_aliases: set[str]


async def prime_routed(env: CompileEnv, answer: str) -> Routed:
    """`aprime_content_types(Author)` with `using=None` under a router that sends reads to
    `answer`: what the router was asked and which aliases got cache entries."""
    from django.test import override_settings

    from asyncopation import aprime_content_types
    from tests.support.engine import routers

    env.drivers[answer].queue([ROWS["author"]])
    with isolated_content_type_cache(), override_settings(DATABASE_ROUTERS=[routers.PATH]):
        routers.script([answer])
        await aprime_content_types(Author)
        cached = set(_cache())
    return Routed(list(routers.ScriptedRouter.reads), cached)


async def prime_interrupted(env: CompileEnv, how: str) -> tuple[str, dict[str, Any]]:
    """A prime of `Author`, with `book` cached already, whose statement fails (`error`) or whose
    task is cancelled while the statement waits (`cancel`): (the outcome, the cache keys
    afterwards)."""
    import asyncio

    from django.db import OperationalError

    from asyncopation import aprime_content_types

    outcome = "completed"
    with isolated_content_type_cache():
        precache("default", "book")
        if how == "error":
            env.default.queue(OperationalError("server gone"))
            try:
                await aprime_content_types(Author)
            except OperationalError:
                outcome = "OperationalError"
        else:
            hold = env.default.hold_statements()
            task = asyncio.ensure_future(aprime_content_types(Author))
            await hold.wait_entered()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                outcome = "CancelledError"
        return outcome, {alias: set(entries) for alias, entries in _cache().items()}


# The source of `ContentTypeManager.get_for_models` that `_django.contenttypes.plan_natural_keys`
# was ported from (Django 6.1), as a digest of `ast.unparse` of its definition: comments and
# formatting do not count, code and docstring changes do, and the value is the same on every
# supported Python (`ast.dump` output differs between 3.12 and 3.13). A change upstream fails the
# drift test, so the port is re-read (ledger `ported = true` entry).
GET_FOR_MODELS_AST_SHA256 = "0c76289114bf7c39bbeab45726a76d756e965c748890fb89f25cba150870ec12"


def get_for_models_ast_sha256() -> str:
    import ast
    import hashlib
    import inspect

    from django.contrib.contenttypes import models as contenttypes_models

    module = ast.parse(inspect.getsource(contenttypes_models))
    (manager,) = (
        node
        for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == "ContentTypeManager"
    )
    (method,) = (
        node
        for node in manager.body
        if isinstance(node, ast.FunctionDef) and node.name == "get_for_models"
    )
    return hashlib.sha256(ast.unparse(method).encode()).hexdigest()


def statement_params(primed: Primed) -> set[Any]:
    """The parameters of the one statement, as a set (Django groups the models through a set)."""
    (statement,) = primed.statements
    return {getattr(param, "obj", param) for param in statement[2]}


def planned_keys(model: type[Any], for_concrete_models: bool) -> frozenset[tuple[str, str]]:
    """The keys `plan_natural_keys` asks for, for one uncached model (no I/O)."""
    from asyncopation._django import contenttypes

    content_types = contenttypes.manager()
    with isolated_content_type_cache():
        return contenttypes.plan_natural_keys(
            content_types, "default", [model], for_concrete_models
        ).keys


# ------------------------------------------------------------------------------ drift pins
# Each lookup runs against a cache filled with `_add_to_cache` only; the unit tests block the
# database, so a lookup that missed the cache would raise instead of answering.
def _cached_row(alias: str, name: str = "author") -> Any:
    from django.contrib.contenttypes.models import ContentType

    pk, app_label, model = ROWS[name]
    ct = ContentType(id=pk, app_label=app_label, model=model)
    ContentType.objects._add_to_cache(alias, ct)  # ty: ignore[missing-attribute] - missing from django-types
    return ct


def _generic_relation() -> Any:
    """`Author.comments` as a field: what a join through it asks for its ContentType."""
    return Author._meta.get_field("comments")


def _lookups() -> dict[str, Any]:
    from django.contrib.contenttypes.models import ContentType

    def descriptor(alias: str) -> Any:
        author = Author(pk=1)
        author._state.db = alias
        return author.comments.content_type

    return {
        "get_for_model": lambda alias: ContentType.objects.db_manager(alias).get_for_model(Author),
        "get_for_models": lambda alias: ContentType.objects.db_manager(alias).get_for_models(
            Author
        )[Author],
        "get_for_id": lambda alias: ContentType.objects.db_manager(alias).get_for_id(7),
        "descriptor": descriptor,
        "generic-relation-join": lambda _alias: _generic_relation().get_content_type(),
    }


def lookup_after_add_to_cache(lookup: str, cached_alias: str, alias: str) -> bool:
    """Whether `lookup` (read through `alias`) answers with the very row `_add_to_cache` put under
    `cached_alias`."""
    with isolated_content_type_cache():
        ct = _cached_row(cached_alias)
        return _lookups()[lookup](alias) is ct


def routed_join_lookup_hits(alias: str) -> bool:
    """With a router that sends ContentType reads to `alias` and the row cached under `alias`
    only, whether a join through a generic relation finds that row (it asks the router)."""
    from django.test import override_settings

    from tests.support.engine import routers

    with isolated_content_type_cache(), override_settings(DATABASE_ROUTERS=[routers.PATH]):
        routers.script([alias])
        ct = _cached_row(alias)
        return _generic_relation().get_content_type() is ct


def cache_after_clear() -> dict[str, Any]:
    """The cache after `clear_cache()` when rows were cached under two aliases."""
    from django.contrib.contenttypes.models import ContentType

    with isolated_content_type_cache():
        _cached_row("default")
        _cached_row("other")
        ContentType.objects.clear_cache()
        return dict(ContentType.objects._cache)  # ty: ignore[missing-attribute] - missing from django-types


def db_manager_shares_the_cache() -> bool:
    from django.contrib.contenttypes.models import ContentType

    return ContentType.objects.db_manager("other")._cache is ContentType.objects._cache  # ty: ignore[missing-attribute] - missing from django-types


async def prime_all_over_a_cached_row(env: CompileEnv) -> tuple[bool, bool]:
    """`aprime_content_types()` (every row) when `author` is cached already: (the cached author
    object is the one that was there, the book row got cached)."""
    from django.contrib.contenttypes.models import ContentType

    from asyncopation import aprime_content_types

    env.default.queue([ROWS["author"], ROWS["book"]])
    with isolated_content_type_cache():
        precache("default", "author")
        before = _cache()["default"][("catalog", "author")]
        await aprime_content_types()
        entries = ContentType.objects._cache["default"]  # ty: ignore[missing-attribute] - missing from django-types
        return entries[("catalog", "author")] is before, ("catalog", "book") in entries
