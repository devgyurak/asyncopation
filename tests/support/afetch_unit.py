"""`afetch()` over recording drivers (ADR-0010 Decisions 2, 3 and 8; no database): the dispatch,
the paths that need no statement, the errors, cancellation, values another task assigns or keys
it changes during the await, `AsyncFetch` and where the synchronous stretches run."""

from __future__ import annotations

import asyncio
import gc
import weakref
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from django.apps.registry import Apps
from django.db import models
from django.db.models.fields.related_descriptors import (
    ForwardManyToOneDescriptor,
    ReverseOneToOneDescriptor,
)

from asyncopation import AFETCH_ONE, AFETCH_PEERS, AsyncFetch, afetch
from asyncopation._django import fetch
from asyncopation._django import query as dq
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from harness.catalog.models import Author, AuthorProfile, Book, Comment, Place, Restaurant
from tests.support import connection_entry
from tests.support.engine.evaluate import ALIAS, CompileEnv

AUTHOR_ROWS = {
    99: (99, "dee", "dee@example.com", None, None),
    10: (10, "ann", "ann@example.com", date(1980, 5, 6), 5),
    11: (11, "bob", "bob@example.com", None, None),
    12: (12, "cyd", "cyd@example.com", None, None),
}
PROFILE_ROW = (1, 10, "bio of ann", "")
PLACE_ROW = (6, "place-6", 10)


def saved[M: models.Model](instance: M, mode: Any = FETCH_RAISE_PEERS, alias: str = ALIAS) -> M:
    """``instance`` as if loaded from ``alias`` in ``mode`` (no relation cached)."""
    instance._state.adding = False
    instance._state.db = alias
    instance._state.fetch_mode = mode  # ty: ignore[missing-attribute] - missing from django-types
    return instance


def live_peer_count(instance: Any) -> int:
    """How many live peers ``FetchPeers.fetch`` would see for ``instance`` (more than one: the
    many-path under ``AFETCH_PEERS``)."""
    return len(fetch.live_peers(instance))


def peered[M: models.Model](instances: list[M]) -> list[M]:
    """``instances`` sharing one peers list of all of them, as one evaluation leaves them."""
    peers = [weakref.ref(instance) for instance in instances]
    for instance in instances:
        dq.set_peers(instance, peers)
    return instances


def books(*author_ids: int | None, mode: Any = FETCH_RAISE_PEERS, alias: str = ALIAS) -> list[Book]:
    """Peered books 1, 2, ... by ``author_ids``, loaded from ``alias`` in ``mode``."""
    return peered(
        [
            saved(Book(pk=pk, title=f"book-{pk}", author_id=author_id), mode, alias)
            for pk, author_id in enumerate(author_ids, start=1)
        ]
    )


def without(instances: list[Any], *indexes: int) -> list[Any]:
    """``instances`` without the ones at ``indexes``, which are then collected: their weakrefs in the
    peers list are dead."""
    kept = [instance for index, instance in enumerate(instances) if index not in indexes]
    instances.clear()
    gc.collect()
    return kept


def sql_of(run_: Run, index: int = 0) -> str:
    return run_.statements[index].sql


def outside_its_own_peers(peers: list[Any]) -> Any:
    """``peers[0]``, given a peers list of the others only (only `_state` tampering does that)."""
    dq.set_peers(peers[0], [weakref.ref(peer) for peer in peers[1:]])
    return peers[0]


def loaded(instances: list[Any], name: str) -> list[Any]:
    """The distinct objects cached as ``name`` on ``instances``, in order (``None`` and missing
    entries left out)."""
    seen: dict[int, Any] = {}
    for instance in instances:
        obj = cached(instance, name)
        if isinstance(obj, models.Model):
            seen.setdefault(id(obj), obj)
    return list(seen.values())


def cached(instance: Any, name: str) -> Any:
    """The relation cache of ``name``, read without the descriptor; ``"<missing>"`` if absent."""
    return instance._state.fields_cache.get(name, "<missing>")


def cached_pks(instances: list[Any], name: str) -> tuple[Any, ...]:
    return tuple(getattr(obj, "pk", obj) for obj in (cached(i, name) for i in instances))


# The variants of the ported `ForwardManyToOneDescriptor.__get__` after `fetch()`, by
# `fetch.uses_6_1_4_get()`.
GET_VARIANTS = {False: fetch.forward_after_fetch_613, True: fetch.forward_after_fetch_614}


def book_with_cached_author(author: Author | None) -> tuple[fetch.Fetcher, Book]:
    """A book with a non-null key whose relation cache holds ``author``, and its fetcher."""
    book = saved(Book(pk=1, author_id=99))
    Book.author.field.set_cached_value(book, author)  # ty: ignore[missing-attribute]
    return fetch.resolve(book, "author"), book


# -- runs -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Run:
    """How one ``afetch()`` ended and what reached the driver."""

    value: Any = None
    error: BaseException | None = None
    statements: list[Any] = field(default_factory=list)
    cancelled: bool = False

    @property
    def error_type(self) -> str | None:
        return None if self.error is None else type(self.error).__name__

    @property
    def message(self) -> str:
        return str(self.error)

    @property
    def params(self) -> list[tuple[Any, ...]]:
        return [tuple(statement.params) for statement in self.statements]

    @property
    def value_pk(self) -> Any:
        return getattr(self.value, "pk", self.value)

    @property
    def attribute_error(self) -> tuple[Any, Any]:
        """``name`` and the ``obj``'s pk of the ``AttributeError`` raised."""
        return getattr(self.error, "name", None), getattr(
            getattr(self.error, "obj", None), "pk", None
        )


async def run(
    env: CompileEnv, instance: Any, name: str, *rows: Any, mode: Any = AFETCH_PEERS
) -> Run:
    """``await afetch(instance, name, mode=mode)``; each of ``rows`` answers one statement."""
    for result in rows:
        env.default.queue(list(result))
    try:
        value = await afetch(instance, name, mode=mode)
    except Exception as exc:
        return Run(error=exc, statements=list(env.default.statements))
    return Run(value=value, statements=list(env.default.statements))


async def run_on(
    driver: Any, env: CompileEnv, instance: Any, name: str, *rows: Any, mode: Any = AFETCH_PEERS
) -> Run:
    """``run`` with the rows queued on ``driver`` (another alias's recording driver)."""
    for result in rows:
        driver.queue(list(result))
    return await run(env, instance, name, mode=mode)


async def entered_or_failed(
    tasks: Sequence[asyncio.Future[Any]], entered: Awaitable[Any], what: str
) -> None:
    """Wait for ``entered``; when one of ``tasks`` ends first, fail at once with ``what`` (never
    wait for the global timeout)."""
    waiter = asyncio.ensure_future(entered)
    await asyncio.wait([*tasks, waiter], return_when=asyncio.FIRST_COMPLETED)
    if not waiter.done():
        waiter.cancel()
        ended = [_ended(task) for task in tasks if task.done()]  # retrieved: no loop noise
        pending = [task for task in tasks if not task.done()]
        for task in pending:  # never left blocked on the session's loop
            task.cancel()
        await asyncio.wait([waiter, *pending])
        raise AssertionError(f"{what}: {ended!r}")


def afetch_ends_at_once(monkeypatch: Any) -> None:
    """Make this module's `afetch` end without a statement (a stub), as `two_gathered_afetches`
    and `cancelled_run` call it."""
    import tests.support.afetch_unit as module

    async def stub(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(module, "afetch", stub)


async def nothing() -> None:
    """A coroutine that ends at once (a task that finishes first)."""


def _ended(task: asyncio.Future[Any]) -> Any:
    return "cancelled" if task.cancelled() else (task.exception() or task.result())


async def cancelled_run(env: CompileEnv, instance: Any, name: str, mode: Any) -> Run:
    """``afetch()`` cancelled while its statement is in flight."""
    hold = env.default.hold_statements()
    task = asyncio.ensure_future(afetch(instance, name, mode=mode))
    await entered_or_failed([task], hold.wait_entered(), "afetch() ended before its statement")
    task.cancel()
    await asyncio.wait([task])
    return Run(statements=list(env.default.statements), cancelled=task.cancelled())


async def run_while_another_task_assigns(
    env: CompileEnv, peers: list[Book], mode: Any
) -> tuple[Run, Author]:
    """``afetch(peers[0], "author")``; during its statement another task assigns that book's
    author (the key it was asked for)."""
    instance = peers[0]
    assigned = Author(pk=instance.author_id, name="assigned")

    async def assign() -> None:
        instance.author = assigned

    env.default.during = assign
    return await run(env, instance, "author", rows_for(peers, mode), mode=mode), assigned


def rows_for(peers: list[Book], mode: Any) -> list[Any]:
    """The author rows one load of ``peers[0]``'s author returns: every peer's under
    `AFETCH_PEERS`, the first's under `AFETCH_ONE`."""
    chosen = peers if mode is AFETCH_PEERS else peers[:1]
    return [AUTHOR_ROWS[author_id] for author_id in sorted({book.author_id for book in chosen})]


async def run_while_another_task_rekeys(
    env: CompileEnv, instance: Book, new_keys: list[int], rows: list[Any], mode: Any
) -> Run:
    """``afetch(book, "author")``; during the first ``len(new_keys)`` statements another task sets
    ``book.author_id`` to the next of ``new_keys`` (nothing cached)."""
    keys = list(new_keys)

    async def rekey() -> None:
        if keys:
            instance.author_id = keys.pop(0)

    env.default.during = rekey
    return await run(env, instance, "author", *rows, mode=mode)


@dataclass(frozen=True)
class Gathered:
    same_object: bool  # both calls return the very object the books cache
    statements: int


async def two_gathered_afetches(env: CompileEnv) -> Gathered:
    """Two ``afetch()`` of peers of one evaluation, both in flight before either ends."""
    peers = books(10, 11)
    hold = env.default.hold_statements()
    env.default.queue([AUTHOR_ROWS[10], AUTHOR_ROWS[11]])
    env.default.queue([AUTHOR_ROWS[10], AUTHOR_ROWS[11]])
    tasks = [asyncio.ensure_future(afetch(book, "author")) for book in peers]
    await entered_or_failed(
        tasks, hold.wait_entered(2), "an afetch() ended before both were in flight"
    )
    hold.release()
    first, second = await asyncio.gather(*tasks)
    return Gathered(
        first is cached(peers[0], "author") and second is cached(peers[1], "author"),
        len(env.default.statements),
    )


def modes_and_peers(objects: list[Any]) -> tuple[tuple[str, int], ...]:
    """The mode and the peers-list length of each of ``objects``."""
    return tuple((type(obj._state.fetch_mode).__name__, len(obj._state.peers)) for obj in objects)


def share_one_peers_list(objects: list[Any]) -> bool:
    return (
        len({id(obj._state.peers) for obj in objects}) == 1
        and [ref() for ref in objects[0]._state.peers] == objects
    )


# -- errors -----------------------------------------------------------------------------------

_registry = Apps()


def _meta(**options: Any) -> type:
    return type("Meta", (), {"app_label": "afetch_unit", "apps": _registry, **options})


SCOPES: list[bool] = []  # whether `compile_scope` was open when the base manager built a QuerySet


class ScopeRecordingManager(models.Manager):
    """A base manager that records whether its QuerySets are built inside `compile_scope`."""

    def get_queryset(self) -> Any:
        SCOPES.append(connection_entry.has_entry(ALIAS))
        return super().get_queryset()


class Writer(models.Model):
    name = models.CharField(max_length=50)

    objects = ScopeRecordingManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return self.name


class Essay(models.Model):
    writer = models.ForeignKey(Writer, on_delete=models.CASCADE, related_name="essays")

    afetch = AsyncFetch()

    Meta = _meta()

    def __str__(self) -> str:
        return f"essay {self.pk}"


class Note(models.Model):
    """A model that does not declare the descriptor (`AsyncFetch.attach` adds it)."""

    writer = models.ForeignKey(Writer, on_delete=models.CASCADE, related_name="notes")

    Meta = _meta()

    def __str__(self) -> str:
        return f"note {self.pk}"


WRITER_ROW = (7, "wren")


def essays(*writer_ids: int) -> list[Essay]:
    return peered(
        [saved(Essay(pk=pk, writer_id=wid)) for pk, wid in enumerate(writer_ids, start=1)]
    )


def _annotated_book() -> Book:
    book = saved(Book(pk=1, author_id=10))
    setattr(book, "num_tags", 3)  # an annotation  # noqa: B010
    return book


# name -> (instance, attribute, error type, a part of its message)
ERRORS: dict[str, tuple[Callable[[], Any], str, str, str]] = {
    "reverse-foreign-key": (
        lambda: saved(Author(pk=10)),
        "books",
        "TypeError",
        "aq(instance.books)",
    ),
    "many-to-many": (
        lambda: saved(Book(pk=1, author_id=10)),
        "tags",
        "TypeError",
        "aq(instance.tags)",
    ),
    "generic-relation": (
        lambda: saved(Book(pk=1, author_id=10)),
        "comments",
        "TypeError",
        "aq(instance.comments)",
    ),
    "unknown-name": (
        lambda: saved(Book(pk=1, author_id=10)),
        "nothing",
        "AttributeError",
        "'Book' object has no attribute 'nothing'",
    ),
    "method": (lambda: saved(Book(pk=1, author_id=10)), "save", "TypeError", "is neither"),
    "property": (lambda: saved(Book(pk=1, author_id=10)), "pk", "TypeError", "is neither"),
    "annotation": (_annotated_book, "num_tags", "TypeError", "is neither"),
    "generic-foreign-key": (
        lambda: saved(Comment(pk=1, content_type_id=1, object_id=10)),
        "target",
        "NotImplementedError",
        "issue #15",
    ),
}
ERROR_NAMES = list(ERRORS)


def error_case(name: str) -> tuple[Any, str]:
    build, attribute, _, _ = ERRORS[name]
    return build(), attribute


def expected_error(name: str) -> tuple[str, str]:
    _, _, error, fragment = ERRORS[name]
    return error, fragment


def deferring(instances: list[Any], attname: str, *indexes: int) -> list[Any]:
    """``instances`` with ``attname`` deferred on the ones at ``indexes``."""
    for index in indexes:
        del instances[index].__dict__[attname]
    return instances


def prepared(instances: list[Any]) -> tuple[bool, ...]:
    """Whether each instance got the ``_prefetched_objects_cache`` Django's prefetch sets."""
    return tuple(hasattr(instance, "_prefetched_objects_cache") for instance in instances)


# -- one-to-ones and multi-table inheritance ---------------------------------------------------


def restaurants(
    *pks: int, deferred_name: bool = False, owners: tuple[int, ...] = ()
) -> list[Restaurant]:
    """Peered restaurants ``pks`` owned by author 10, or by ``owners`` in order."""
    owner_ids = owners or (10,) * len(pks)
    instances = [
        saved(
            Restaurant(
                pk=pk, id=pk, place_ptr_id=pk, name=f"place-{pk}", owner_id=owner, serves_pizza=True
            )
        )
        for pk, owner in zip(pks, owner_ids, strict=True)
    ]
    if deferred_name:
        deferring(instances, "name", *range(len(instances)))
    return peered(instances)


def authors(*pks: int) -> list[Author]:
    return peered([saved(Author(pk=pk, name=f"author-{pk}", email=f"{pk}@x")) for pk in pks])


def profiles(*author_ids: int) -> list[AuthorProfile]:
    return peered(
        [
            saved(AuthorProfile(pk=pk, author_id=author_id, bio="", website=""))
            for pk, author_id in enumerate(author_ids, start=1)
        ]
    )


def parent_built_from(restaurant: Restaurant) -> Place:
    """The MTI parent `afetch(restaurant, "place_ptr", mode=AFETCH_ONE)` builds (no peers)."""
    return cached(restaurant, "place_ptr")


# -- reverse one-to-ones and other tasks -------------------------------------------------------


async def run_while_another_task_assigns_a_profile(
    env: CompileEnv, parents: list[Author], mode: Any
) -> tuple[Run, AuthorProfile]:
    """``afetch(parents[0], "profile")``; during its statement another task assigns that author's
    profile."""
    instance = parents[0]
    assigned = AuthorProfile(pk=5, author_id=instance.pk, bio="assigned", website="")

    async def assign() -> None:
        instance.profile = assigned  # ty: ignore[missing-attribute] - a reverse one-to-one

    env.default.during = assign
    return await run(env, instance, "profile", [PROFILE_ROW], mode=mode), assigned


async def run_while_another_task_changes_the_pk(
    env: CompileEnv, parents: list[Author], mode: Any
) -> Run:
    """``afetch(parents[0], "profile")``; during the first statement another task changes that
    author's pk to 12 (the reverse one-to-one's key)."""
    instance = parents[0]
    keys = [12]

    async def rekey() -> None:
        if keys:
            instance.pk = keys.pop(0)

    env.default.during = rekey
    return await run(
        env, instance, "profile", [PROFILE_ROW], [(2, 12, "bio of cyd", "")], mode=mode
    )


async def run_while_another_task_sets_none(env: CompileEnv, peers: list[Book], mode: Any) -> Run:
    """``afetch(peers[0], "author")``; during its statement another task runs
    ``book.author = None`` on that book (a non-null FK: the key becomes None and None is cached)."""
    instance = peers[0]

    async def clear() -> None:
        instance.author = None  # ty: ignore[invalid-assignment] - what Django's __set__ accepts

    env.default.during = clear
    return await run(env, instance, "author", rows_for(peers, mode), mode=mode)


# -- descriptor subclasses, select-for-update base managers, a non-MTI parent link -------------


class OverridingDescriptor(ForwardManyToOneDescriptor):
    """Overrides a method the port replaces: `afetch()` must refuse it."""

    def get_object(self, instance: Any) -> Any:
        return super().get_object(instance)


class FetchManyOverridingDescriptor(ForwardManyToOneDescriptor):
    def fetch_many(self, instances: Any) -> None:
        super().fetch_many(instances)  # ty: ignore[missing-attribute] - missing from django-types


class PrefetchOverridingDescriptor(ForwardManyToOneDescriptor):
    def get_prefetch_querysets(self, instances: Any, querysets: Any = None) -> Any:
        return super().get_prefetch_querysets(instances, querysets)  # ty: ignore[missing-attribute] - missing from django-types


class FetchOneOverridingReverseDescriptor(ReverseOneToOneDescriptor):
    def fetch_one(self, instance: Any) -> None:
        super().fetch_one(instance)  # ty: ignore[missing-attribute] - missing from django-types


class GetOnlyDescriptor(ForwardManyToOneDescriptor):
    """Overrides `__get__` only: accepted, not honoured (ADR-0010 Decision 2)."""

    def __get__(self, instance: Any, cls: Any = None) -> Any:
        return super().__get__(instance, cls)


class OverridingForeignKey(models.ForeignKey):
    forward_related_accessor_class = OverridingDescriptor


class GetOnlyForeignKey(models.ForeignKey):
    forward_related_accessor_class = GetOnlyDescriptor


class FetchManyOverridingForeignKey(models.ForeignKey):
    forward_related_accessor_class = FetchManyOverridingDescriptor


class PrefetchOverridingForeignKey(models.ForeignKey):
    forward_related_accessor_class = PrefetchOverridingDescriptor


class ReverseOverridingOneToOneField(models.OneToOneField):
    related_accessor_class = FetchOneOverridingReverseDescriptor


class LockingManager(models.Manager):
    """A base manager whose QuerySets select for update."""

    def get_queryset(self) -> Any:
        return super().get_queryset().select_for_update()


class LockedWriter(models.Model):
    name = models.CharField(max_length=50)

    objects = LockingManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return self.name


class Draft(models.Model):
    writer = OverridingForeignKey(Writer, on_delete=models.CASCADE, related_name="+")
    reviewer = GetOnlyForeignKey(Writer, on_delete=models.CASCADE, related_name="+")
    locked = models.ForeignKey(LockedWriter, on_delete=models.CASCADE, related_name="+")
    linked = models.ForeignKey(Writer, on_delete=models.CASCADE, related_name="+", parent_link=True)
    editor = FetchManyOverridingForeignKey(Writer, on_delete=models.CASCADE, related_name="+")
    owner = PrefetchOverridingForeignKey(Writer, on_delete=models.CASCADE, related_name="+")
    # its reverse accessor `Writer.overriding_draft` overrides `fetch_one`
    desk = ReverseOverridingOneToOneField(
        Writer, on_delete=models.CASCADE, related_name="overriding_draft"
    )

    Meta = _meta()

    def __str__(self) -> str:
        return f"draft {self.pk}"


def writers(count: int) -> list[Writer]:
    """Peered writers 7, 8, ..."""
    return peered([saved(Writer(pk=pk, name=f"writer-{pk}")) for pk in range(7, 7 + count)])


# name -> (instances, attribute, the ported method its descriptor overrides)
OVERRIDES: dict[str, tuple[Callable[[], list[Any]], str, str]] = {
    "get-object": (lambda: drafts(2), "writer", "get_object"),
    "fetch-many": (lambda: drafts(2), "editor", "fetch_many"),
    "prefetch-querysets": (lambda: drafts(2), "owner", "get_prefetch_querysets"),
    "reverse-fetch-one": (lambda: writers(2), "overriding_draft", "fetch_one"),
}
OVERRIDE_NAMES = list(OVERRIDES)


def override_case(name: str) -> tuple[list[Any], str, str]:
    build, attribute, method = OVERRIDES[name]
    return build(), attribute, method


def drafts(count: int) -> list[Draft]:
    """Peered drafts whose every relation points at row 7."""
    return peered(
        [
            saved(
                Draft(
                    pk=pk,
                    writer_id=7,
                    reviewer_id=7,
                    locked_id=7,
                    linked_id=7,
                    editor_id=7,
                    owner_id=7,
                    desk_id=7,
                )
            )
            for pk in range(1, count + 1)
        ]
    )


class LockedPlace(models.Model):
    """An MTI parent whose base manager selects for update."""

    name = models.CharField(max_length=50)

    objects = LockingManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return self.name


class LockedShop(LockedPlace):
    Meta = _meta()


def locked_shops(count: int) -> list[LockedShop]:
    """Peered MTI children of ``LockedPlace``, 1, 2, ... (their parents' columns loaded)."""
    return peered(
        [
            saved(LockedShop(pk=pk, id=pk, lockedplace_ptr_id=pk, name=f"shop-{pk}"))
            for pk in range(1, count + 1)
        ]
    )


# -- a one-path `get()` that finds no row while another task acts (Decision 8) -----------------


async def run_while_another_task_caches_another_key(
    env: CompileEnv, instance: Book, mode: Any
) -> tuple[Run, Author]:
    """``afetch(instance, "author")`` whose `get()` finds no row; during it another task assigns
    an author with another key (``book.author = x`` sets the key and caches ``x``)."""
    assigned = Author(pk=12, name="assigned meanwhile")

    async def assign() -> None:
        instance.author = assigned

    env.default.during = assign
    return await run(env, instance, "author", [], mode=mode), assigned


async def run_while_another_task_caches_the_same_key(
    env: CompileEnv, instance: Book, mode: Any
) -> tuple[Run, Author]:
    """``afetch(instance, "author")`` whose `get()` finds no row; during it another task assigns an
    author with the same key (as after creating that row)."""
    assigned = Author(pk=instance.author_id, name="created meanwhile")

    async def assign() -> None:
        instance.author = assigned

    env.default.during = assign
    return await run(env, instance, "author", [], mode=mode), assigned


@dataclass(frozen=True)
class CoreEnd:
    raised: str | None  # the exception type the core raised, if any
    cached: bool  # the relation cache has an entry afterwards


def fetch_one_core_after_a_miss(*, rekey: bool) -> CoreEnd:
    """``forward.fetch_one_core`` driven by hand: its `Evaluate` is answered with no row, the key
    changed meanwhile (``rekey``) or not."""
    from asyncopation.fetch import forward

    book = books(10)[0]
    core = forward.fetch_one_core(fetch.resolve(book, "author"), book)
    next(core)
    if rekey:
        book.author_id = 12
    try:
        core.send([])
    except StopIteration:
        return CoreEnd(None, cached(book, "author") != "<missing>")
    except Exception as exc:
        return CoreEnd(type(exc).__name__, cached(book, "author") != "<missing>")
    raise AssertionError("the core asked for another request")


def skip_every_assignment(monkeypatch: Any) -> None:
    """Make `_django.fetch.skips_assignment` answer True whatever happened during the await."""
    monkeypatch.setattr(fetch, "skips_assignment", lambda *args: True)


def both_one_path_assignments() -> tuple[bool, bool]:
    """Whether the forward and the reverse one-path assignment cache what they are given (an
    instance whose relation and key did not change)."""
    book = books(10)[0]
    fetch.forward_fetch_one_assign(fetch.resolve(book, "author"), book, (10,), Author(pk=10))
    author = authors(10)[0]
    profile = AuthorProfile(pk=1, author_id=10)
    fetch.reverse_fetch_one_assign(fetch.resolve(author, "profile"), author, (10,), profile)
    return cached(book, "author") != "<missing>", cached(author, "profile") != "<missing>"


async def run_while_another_task_caches_none(
    env: CompileEnv, instance: Book, rows: list[Any], mode: Any
) -> Run:
    """``afetch(instance, "author")`` on the one-path; during its `get()` another task caches None
    on the non-null relation without changing the key (as another task's many-path does for a
    dangling key)."""

    async def cache_none() -> None:
        Book.author.field.set_cached_value(instance, None)  # ty: ignore[missing-attribute]

    env.default.during = cache_none
    return await run(env, instance, "author", rows, mode=mode)


class FragileWriter(models.Model):
    """A model whose `from_db()` raises its own `DoesNotExist` (user code while rows are
    materialized)."""

    name = models.CharField(max_length=50)

    Meta = _meta()

    def __str__(self) -> str:
        return self.name

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any, **kwargs: Any) -> Any:
        raise cls.DoesNotExist("raised while materializing")


class Memo(models.Model):
    writer = models.ForeignKey(FragileWriter, on_delete=models.CASCADE, related_name="+")

    Meta = _meta()

    def __str__(self) -> str:
        return f"memo {self.pk}"


async def run_a_materialization_error_while_another_task_rekeys(
    env: CompileEnv,
) -> tuple[Run, Memo]:
    """``afetch(memo, "writer", mode=AFETCH_ONE)``: its row exists, but `from_db()` raises the
    related model's `DoesNotExist`; meanwhile another task changes the key."""
    memo = saved(Memo(pk=1, writer_id=7))

    async def rekey() -> None:
        memo.writer_id = 8

    env.default.during = rekey
    return await run(env, memo, "writer", [WRITER_ROW], mode=AFETCH_ONE), memo


class ProxyWriter(Writer):
    Meta = _meta(proxy=True)


class ProxyQuerySetDescriptor(ForwardManyToOneDescriptor):
    """Overrides `get_queryset` (called as it is): the `get()` runs on a proxy's QuerySet."""

    def get_queryset(self, *, instance: Any) -> Any:  # ty: ignore[incompatible-method-override]
        return ProxyWriter._base_manager.db_manager(hints={"instance": instance}).fetch_mode(  # ty: ignore[missing-attribute]
            instance._state.fetch_mode
        )


class ProxyQuerySetForeignKey(models.ForeignKey):
    forward_related_accessor_class = ProxyQuerySetDescriptor


class Letter(models.Model):
    writer = ProxyQuerySetForeignKey(Writer, on_delete=models.CASCADE, related_name="+")

    Meta = _meta()

    def __str__(self) -> str:
        return f"letter {self.pk}"


async def run_a_missing_row_through_a_proxy_queryset(env: CompileEnv) -> tuple[Run, Letter]:
    """``afetch(letter, "writer", mode=AFETCH_ONE)`` whose `get()` (on the proxy's QuerySet) finds
    no row."""
    letter = saved(Letter(pk=1, writer_id=7))
    return await run(env, letter, "writer", [], mode=AFETCH_ONE), letter


def is_proxy_writer_does_not_exist(error: BaseException | None) -> bool:
    return isinstance(error, ProxyWriter.DoesNotExist)


class AlwaysCachedDescriptor(ForwardManyToOneDescriptor):
    """Overrides `is_cached` (called as it is) to answer True whatever the cache holds."""

    def is_cached(self, instance: Any) -> bool:
        return True


class AlwaysCachedForeignKey(models.ForeignKey):
    forward_related_accessor_class = AlwaysCachedDescriptor


class Postcard(models.Model):
    writer = AlwaysCachedForeignKey(Writer, on_delete=models.CASCADE, related_name="+")

    Meta = _meta()

    def __str__(self) -> str:
        return f"postcard {self.pk}"


async def run_a_missing_row_with_an_overridden_is_cached(env: CompileEnv) -> Run:
    """``afetch(postcard, "writer", mode=AFETCH_ONE)`` whose `get()` finds no row, the descriptor's
    `is_cached` answering True although nothing is cached."""
    postcard = saved(Postcard(pk=1, writer_id=7))
    return await run(env, postcard, "writer", [], mode=AFETCH_ONE)


class AlwaysCachedReverseDescriptor(ReverseOneToOneDescriptor):
    """A reverse one-to-one whose `is_cached` answers True whatever the cache holds."""

    def is_cached(self, instance: Any) -> bool:
        return True


class AlwaysCachedReverseOneToOneField(models.OneToOneField):
    related_accessor_class = AlwaysCachedReverseDescriptor


class Badge(models.Model):
    # its reverse accessor `Writer.always_badge` answers True from `is_cached`
    writer = AlwaysCachedReverseOneToOneField(
        Writer, on_delete=models.CASCADE, related_name="always_badge"
    )

    Meta = _meta()

    def __str__(self) -> str:
        return f"badge {self.pk}"


async def run_a_missing_reverse_row_with_an_overridden_is_cached(env: CompileEnv) -> Run:
    """``afetch(writer, "always_badge", mode=AFETCH_ONE)`` whose `get()` finds no row."""
    writer = saved(Writer(pk=7, name="wren"))
    return await run(env, writer, "always_badge", [], mode=AFETCH_ONE)
