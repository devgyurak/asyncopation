"""`afetch()` of a generic foreign key over recording drivers (ADR-0010 Decisions 2, 7 and 8; no
database): comments on authors, on an isolated ContentType cache a scenario fills with `cache_type`."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from typing import Any

from django.apps.registry import Apps
from django.contrib.contenttypes.fields import (
    GenericForeignKey,
    GenericForeignKeyDescriptor,  # ty: ignore[missing-module-member] - missing from django-types
)
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.test import override_settings

from asyncopation import AFETCH_ONE, AFETCH_PEERS, afetch
from harness.catalog.models import Author, Comment
from tests.support.afetch_unit import (
    AUTHOR_ROWS,
    LockingManager,
    Run,
    cached,
    entered_or_failed,
    peered,
    run,
    saved,
)
from tests.support.engine import routers
from tests.support.engine.catalog import BOOK_ROWS
from tests.support.engine.evaluate import ALIAS, CompileEnv
from tests.support.related_managers import isolated_content_type_cache

AUTHOR_TYPE = (7, "catalog", "author")
BOOK_TYPE = (9, "catalog", "book")
BOOK_ROW = (10, *BOOK_ROWS[0][1:])
NOTE_TYPE = (30, "generic_unit", "lockednote")
PROXY_TYPE = (31, "generic_unit", "authorproxy")

_registry = Apps()


def _meta(**options: Any) -> type:
    return type("Meta", (), {"app_label": "generic_unit", "apps": _registry, **options})


def isolated_types() -> Iterator[None]:
    """The fixture body: an empty ContentType cache for one test."""
    with isolated_content_type_cache():
        yield


def cache_type(row: tuple[int, str, str] = AUTHOR_TYPE, alias: str = ALIAS) -> ContentType:
    ct = ContentType(id=row[0], app_label=row[1], model=row[2])
    ContentType.objects._add_to_cache(alias, ct)  # ty: ignore[missing-attribute] - missing from django-types
    return ct


def cached_types(alias: str = ALIAS) -> list[str]:
    """The ids and natural keys cached for ``alias``."""
    return sorted(map(str, ContentType.objects._cache.get(alias, {})))  # ty: ignore[missing-attribute] - missing from django-types


def cached_type(pk: int = 7, alias: str = ALIAS) -> Any:
    return ContentType.objects._cache[alias][pk]  # ty: ignore[missing-attribute] - missing from django-types


def comments(*author_ids: int | None, type_id: int | None = 7, alias: str = ALIAS) -> list[Comment]:
    """Peered comments 1, 2, ... on these authors, loaded from ``alias``."""
    return peered(
        [
            saved(Comment(pk=pk, content_type_id=type_id, object_id=author_id), alias=alias)
            for pk, author_id in enumerate(author_ids, start=1)
        ]
    )


def cache_target(comment: Comment, author: Author | None) -> None:
    Comment.target.field.set_cached_value(comment, author)  # ty: ignore[missing-union-attribute]


def author(pk: int, alias: str | None = ALIAS) -> Author:
    built = Author(pk=pk, name="cached")
    built._state.db = alias
    return built


def read_error(comment: Comment) -> str:
    """What the plain read of ``comment.target`` raises."""
    try:
        comment.target  # noqa: B018
    except Exception as exc:
        return type(exc).__name__
    return "none"


def target_pks(comments_: list[Comment]) -> list[Any]:
    """Plain attribute reads (the unit suite refuses a synchronous query)."""
    return [getattr(comment.target, "pk", None) for comment in comments_]


def tables(run_: Run) -> list[str]:
    """The table each statement reads, in order."""
    return [statement.sql.split('FROM "')[1].split('"')[0] for statement in run_.statements]


async def run_while(
    env: CompileEnv, during: list[Callable[[], Any]], comment: Comment, *rows: Any, mode: Any
) -> Run:
    """``afetch(comment, "target")``; another task runs the next of ``during`` in each statement."""
    steps = list(during)

    async def step() -> None:
        if steps:
            steps.pop(0)()

    env.default.during = step
    return await run(env, comment, "target", *rows, mode=mode)


def without(comment: Comment, attname: str) -> Comment:
    """``comment`` with ``attname`` deferred."""
    del comment.__dict__[attname]
    return comment


def two_aliases() -> list[Comment]:
    """Two peers with the key ``(7, 10)``: the first from ``default``, the last from ``other``."""
    first, last = comments(10, 10)
    last._state.db = "other"
    return [first, last]


def cached_types_of(objects: list[Any], name: str) -> list[str]:
    """The class name of what each object's relation ``name`` has cached."""
    return [type(cached(obj, name)).__name__ for obj in objects]


async def cancelled_in_the_target_type_statement(env: CompileEnv, comments_: list[Comment]) -> bool:
    """The many-path with every model read from ``other``, cancelled while the query for the loaded
    targets' own ContentType is in flight there."""
    env.other.queue([AUTHOR_ROWS[10], AUTHOR_ROWS[11]])
    env.other.queue([AUTHOR_TYPE])
    routers.script(["other"])
    with override_settings(DATABASE_ROUTERS=[routers.PATH]):
        return await cancelled_in_statement(env, comments_[0], at=2, driver=env.other)


async def cancelled_in_statement(
    env: CompileEnv, comment: Comment | Remark, *rows: Any, at: int, driver: Any = None
) -> bool:
    """``afetch(comment, "target")`` cancelled while ``driver``'s (``default``'s) statement number
    ``at`` is in flight."""
    held_driver = driver or env.default
    for result in rows:
        env.default.queue(list(result))
    held = asyncio.Event()
    seen = 0

    async def hold() -> None:
        nonlocal seen
        seen += 1
        if seen == at:
            held.set()
            await asyncio.Event().wait()

    held_driver.during = hold
    task = asyncio.ensure_future(afetch(comment, "target"))
    await entered_or_failed([task], held.wait(), "afetch() ended before its statement")
    task.cancel()
    await asyncio.wait([task])
    return task.cancelled()


async def run_routed_targets(env: CompileEnv, comments_: list[Comment], *types: Any) -> Run:
    """The many-path with a router that reads every model from ``other`` (the comments and their
    ContentType rows are on ``default``); ``types`` answers the ContentType query on ``other``."""
    env.other.queue([AUTHOR_ROWS[10], AUTHOR_ROWS[11]])
    env.other.queue(list(types))
    routers.script(["other"])
    with override_settings(DATABASE_ROUTERS=[routers.PATH]):
        return await run(env, comments_[0], "target", [AUTHOR_TYPE])


# -- fields and descriptors the port refuses ---------------------------------------------------


class FetchOneOverridingDescriptor(GenericForeignKeyDescriptor):
    def fetch_one(self, instance: Any) -> None:
        super().fetch_one(instance)


class QuerysetsOverridingDescriptor(GenericForeignKeyDescriptor):
    def get_prefetch_querysets(self, instances: Any, querysets: Any = None) -> Any:
        raise AssertionError("the port must refuse this descriptor")


class FetchManyOverridingDescriptor(GenericForeignKeyDescriptor):
    def fetch_many(self, instances: Any) -> Any:
        return super().fetch_many(instances)


class TypeOverridingForeignKey(GenericForeignKey):
    def get_content_type(self, *args: Any, **kwargs: Any) -> Any:
        return super().get_content_type(*args, **kwargs)


class LockedNote(models.Model):
    objects = LockingManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return f"locked note {self.pk}"


class AuthorProxy(Author):
    """A proxy a hand-written key names: ``for_concrete_model`` looks its concrete model up."""

    Meta = _meta(proxy=True)


class Remark(models.Model):
    """A model whose generic foreign keys override what the port replaces."""

    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE, related_name="+")
    object_id = models.PositiveBigIntegerField()
    target = GenericForeignKey()
    typed = TypeOverridingForeignKey()
    exact = GenericForeignKey(for_concrete_model=False)

    Meta = _meta()

    def __str__(self) -> str:
        return f"remark {self.pk}"


setattr(Remark, "one", FetchOneOverridingDescriptor(Remark._meta.get_field("target")))  # noqa: B010
setattr(Remark, "many", FetchManyOverridingDescriptor(Remark._meta.get_field("target")))  # noqa: B010

setattr(Remark, "prefetched", QuerysetsOverridingDescriptor(Remark._meta.get_field("target")))  # noqa: B010

# attribute -> the overridden method the refusal names
OVERRIDES = {
    "one": "fetch_one",
    "many": "fetch_many",
    "prefetched": "get_prefetch_querysets",
    "typed": "get_content_type",
}
MODES = {"peers": AFETCH_PEERS, "one": AFETCH_ONE}


def remarks(count: int) -> list[Remark]:
    return peered(
        [saved(Remark(pk=pk, content_type_id=30, object_id=pk)) for pk in range(1, count + 1)]
    )


def proxy_remark(author_id: int) -> Remark:
    """A remark whose key names ``AuthorProxy``."""
    return saved(Remark(pk=1, content_type_id=31, object_id=author_id))


def patch_type_model(monkeypatch: Any, model: type) -> None:
    """``ContentType.model_class()`` answers ``model`` (an unregistered test model)."""
    monkeypatch.setattr(ContentType, "model_class", lambda self: model)
