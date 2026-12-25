"""The cases of ``asave(obj)`` and ``adelete(obj)`` through ``AsyncModel``'s methods (ADR-0019)."""

from __future__ import annotations

import functools
from dataclasses import dataclass
from typing import Any

from django.apps.registry import Apps

import asyncopation
from asyncopation import AsyncModel, async_atomic
from harness.catalog.models import Book, Kiosk, Market, Tag, Venue
from tests.support.deletion import live as deletion
from tests.support.seeded import in_sync
from tests.support.writes import live as writes

_registry = Apps()


@functools.cache
def _with_the_mixin(model: Any) -> Any:
    """A proxy of ``model`` that has the methods, for the same rows."""
    meta = type("Meta", (), {"proxy": True, "app_label": "spelled", "apps": _registry})
    return type(model.__name__, (AsyncModel, model), {"__module__": __name__, "Meta": meta})


@dataclass
class _Saved(writes.Save):
    async def ours(self) -> Any:
        return await self.obj.asave(**self.options)


def _spelled(build: Any) -> writes.Save:
    call = build()
    call.obj.__class__ = _with_the_mixin(type(call.obj))
    return _Saved(call.obj, call.options)


async def compare_save(name: str, *, receivers: bool = False, mode: str = "autocommit") -> Any:
    """Save case ``name``: ``save()`` beside ``asave()`` of the same class."""
    build = functools.partial(_spelled, writes.SAVES[name])
    return await writes.compare_build(build, receivers=receivers, mode=mode)


async def compare_delete(name: str, monkeypatch: Any) -> Any:
    """Deletion case ``name``: ``delete()`` beside ``AsyncModel.adelete()``. The cascade is found through the
    model's own registry, so the method is called on the model of the case."""

    async def method(obj: Any, **options: Any) -> Any:
        return await vars(AsyncModel)["adelete"](obj, **options)

    monkeypatch.setattr(asyncopation, "adelete", method, raising=False)
    return await deletion.compare_instance(name, receivers=True)


async def kiosk_s_life() -> list[Any]:
    """A child of an ``AsyncModel`` created, changed, reloaded and deleted, and the rows after each step."""
    seen: list[Any] = []

    def rows() -> Any:
        return [
            list(Venue.objects.filter(name__startswith="life").values_list("name", flat=True)),
            Kiosk.objects.filter(name__startswith="life").count(),
        ]

    market = await in_sync(lambda: Market.objects.create(name="life"))
    kiosk: Any = Kiosk(name="life-1", market=market)
    await kiosk.asave()
    seen.append(await in_sync(rows))
    kiosk.name = "life-2"
    await kiosk.asave(update_fields=["name"])
    kiosk.name = "changed"
    await kiosk.arefresh_from_db()
    seen.append((kiosk.name, await in_sync(rows)))
    await kiosk.adelete()
    seen.append((kiosk.pk, await in_sync(rows)))
    return seen


async def error_of_an_unknown_alias(name: str) -> str:
    """The message of ``asave()`` or ``adelete()`` with an alias that is not configured."""
    venue: Any = await in_sync(lambda: Venue(pk=-1, name="nowhere"))
    try:
        await getattr(venue, name)(using="nowhere")
    except Exception as raised:
        return str(raised)
    return "no error"


async def rolled_back() -> list[str]:
    """The rows two methods wrote in a block that fails."""
    try:
        async with async_atomic():
            await _with_the_mixin(Tag)(name="rolled-back").asave()
            await (await in_sync(lambda: _tagged(Book.objects.earliest("pk")))).asave()
            raise LookupError
    except LookupError:
        return await in_sync(
            lambda: (
                list(Tag.objects.filter(name="rolled-back").values_list("name", flat=True))
                + list(Book.objects.filter(title="rolled-back").values_list("title", flat=True))
            )
        )


async def undone() -> tuple[Any, Any]:
    """In a block that fails, a row is changed, reloaded and deleted by the methods: the name the reload saw, and
    the names afterwards."""
    await in_sync(lambda: Tag.objects.create(name="kept"))
    tag: Any = await in_sync(lambda: Tag.objects.get(name="kept"))
    tag.__class__ = _with_the_mixin(Tag)
    seen = None
    try:
        async with async_atomic():
            tag.name = "changed"
            await tag.asave()
            tag.name = "forgotten"
            await tag.arefresh_from_db()
            seen = tag.name
            await tag.adelete()
            raise LookupError
    except LookupError:
        names = Tag.objects.filter(name__in=["kept", "changed"]).values_list("name", flat=True)
        return seen, await in_sync(lambda: list(names))


def _tagged(book: Any) -> Any:
    book.__class__ = _with_the_mixin(Book)
    book.title = "rolled-back"
    return book
