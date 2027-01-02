"""``prefetch_related`` over recording drivers (#17, no database): what ``alist()`` publishes when a
prefetch fails or is cancelled, concurrent evaluations, the loads of deferred keys, ``InScope`` and
the fetch modes of the loaded objects."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from django.apps.registry import Apps
from django.db import connections, models
from django.db.models import FETCH_ONE, Prefetch  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.fields.related_descriptors import ReverseManyToOneDescriptor

from asyncopation import AFETCH_ONE, AFETCH_PEERS, afetch, aq
from asyncopation.engine.prefetch import prefetch_core
from asyncopation.engine.runner import Core, InScope, run_scopeless_core
from harness.catalog.models import Author, Book
from tests.support.afetch_unit import peered, saved
from tests.support.compile_wrappers import make_wrapper
from tests.support.engine.evaluate import ALIAS, CompileEnv
from tests.support.engine.scopeless import (
    AUTHOR_ROWS,
    cached_relation,
    saved_author,
    three_books,
)
from tests.support.related_managers import isolated_content_type_cache

# (id, title, author_id) of `Book.objects.only("title", "author")`
BOOK_ROWS = [(1, "one", 10), (2, "two", 11), (3, "three", 10)]


def slim_books(*lookups: Any) -> Any:
    return Book.objects.only("title", "author").prefetch_related(*lookups)


@dataclass(frozen=True)
class Published:
    """What an ``alist()`` left on its QuerySet."""

    error: str | None
    cancelled: bool
    cache_filled: bool
    prefetch_done: bool
    statements: int


def _published(env: CompileEnv, queryset: Any, task: asyncio.Future[Any]) -> Published:
    cancelled = task.cancelled()
    error = None if cancelled else task.exception()
    return Published(
        type(error).__name__ if error else None,
        cancelled,
        queryset._result_cache is not None,
        queryset._prefetch_done,
        env.default.statement_calls,
    )


async def alist_whose_prefetch_fails(env: CompileEnv) -> tuple[Published, list[int]]:
    """An ``alist()`` whose prefetch statement fails, then another one of the same QuerySet that
    succeeds: the first one's state, the author pks of the second one's rows."""
    books = aq(slim_books("author"))  # a clone: its own QuerySet is the evaluated one
    env.default.queue(list(BOOK_ROWS))
    env.default.queue(RuntimeError("the prefetch failed"))
    task = asyncio.ensure_future(books.alist())
    await asyncio.wait([task])
    state = _published(env, books.queryset, task)
    env.default.queue(list(BOOK_ROWS))
    env.default.queue(list(AUTHOR_ROWS))
    return state, [book.author.pk for book in await books.alist()]


async def alist_cancelled_in_its_prefetch(env: CompileEnv) -> Published:
    """An ``alist()`` cancelled while its prefetch statement is in flight."""
    books = aq(slim_books("author"))
    env.default.queue(list(BOOK_ROWS))
    env.default.queue(list(AUTHOR_ROWS))
    task = await _cancelled_in_its_second_statement(env, books.alist())
    return _published(env, books.queryset, task)


async def _cancelled_in_its_second_statement(
    env: CompileEnv, call: Coroutine[Any, Any, Any]
) -> asyncio.Future[Any]:
    """The finished task of ``call``, cancelled while its second statement is in flight."""
    entered = asyncio.Event()
    started: list[None] = []

    async def hold() -> None:
        started.append(None)
        if len(started) == 2:
            entered.set()
            await asyncio.Event().wait()

    env.default.during = hold
    task = asyncio.ensure_future(call)
    waiter = asyncio.ensure_future(entered.wait())
    await asyncio.wait([task, waiter], return_when=asyncio.FIRST_COMPLETED)
    waiter.cancel()
    task.cancel()
    await asyncio.wait([task])
    return task


async def alist_of_a_filled_cache(env: CompileEnv) -> tuple[list[int], bool, int]:
    """``alist()`` twice of a QuerySet whose cache is filled and whose lookups have not run (as after
    ``bool(qs)`` failed in its prefetch): the author pks, whether the cached rows are answered, the
    statements."""
    books = three_books()
    queryset = Book.objects.prefetch_related("author")
    wrapper = aq(queryset)
    wrapper.queryset._result_cache = books
    env.default.queue(list(AUTHOR_ROWS))
    first = await wrapper.alist()
    await wrapper.alist()
    same = [id(book) for book in first] == [id(book) for book in books]
    return [book.author.pk for book in first], same, len(env.default.statements)


def answer_connections_with_wrappers(monkeypatch: Any) -> None:
    """``connections[alias]`` creates a never-connected wrapper: Django's related managers read its
    features while they build a QuerySet, and the fake engine of ``compile_env`` has none."""
    monkeypatch.setattr(connections, "create_connection", make_wrapper)


async def second_reader_of_a_filled_cache(env: CompileEnv) -> tuple[bool, bool]:
    """Two concurrent ``alist()`` of a filled cache whose two-level lookup has not run; the first one's
    second level stays in flight until the other one returned. Whether the other one's rows have both
    levels then, and whether the authors it answers are the first one's."""
    wrapper = aq(Book.objects.prefetch_related("author__publisher"))
    wrapper.queryset._result_cache = three_books()
    publishers = [(5, "pub", "US")]
    for rows in (AUTHOR_ROWS, AUTHOR_ROWS, publishers, publishers):
        env.default.queue(list(rows))
    started: list[None] = []
    other_returned = asyncio.Event()

    async def hold_the_third_statement() -> None:
        started.append(None)
        await (other_returned.wait() if len(started) == 3 else asyncio.sleep(0))

    env.default.during = hold_the_third_statement
    first = asyncio.ensure_future(wrapper.alist())
    second = asyncio.ensure_future(wrapper.alist())
    done, _ = await asyncio.wait([first, second], return_when=asyncio.FIRST_COMPLETED)
    seen = cached_relation(cached_relation(done.pop().result()[0], "author"), "publisher")
    complete = getattr(seen, "pk", None) == 5
    other_returned.set()
    rows, others = await asyncio.gather(first, second)
    return complete, [id(book.author) for book in rows] == [id(book.author) for book in others]


@dataclass(frozen=True)
class Gathered:
    same_books: bool
    author_pks: list[list[int]]


async def two_gathered_alists(env: CompileEnv) -> Gathered:
    """Two concurrent ``alist()`` of one QuerySet, both past the cache check."""
    queryset = slim_books("author")
    for rows in (BOOK_ROWS, BOOK_ROWS, AUTHOR_ROWS, AUTHOR_ROWS):
        env.default.queue(list(rows))

    async def let_the_other_run() -> None:
        await asyncio.sleep(0)

    env.default.during = let_the_other_run
    wrapper = aq(queryset)
    first, second = await asyncio.gather(wrapper.alist(), wrapper.alist())
    return Gathered(
        [id(book) for book in first] == [id(book) for book in second],
        [[book.author.pk for book in rows] for rows in (first, second)],
    )


async def prefetched_book_modes(env: CompileEnv) -> tuple[set[str], bool]:
    """The fetch modes of books loaded through a ``Prefetch`` whose QuerySet asks for ``FETCH_ONE``,
    and whether they share one peers list."""
    books = Book.objects.only("title", "author").fetch_mode(FETCH_ONE)  # ty: ignore[missing-attribute] - missing from django-types
    env.default.queue([(10, "ann"), (11, "bob")])
    env.default.queue(list(BOOK_ROWS))
    authors = await aq(
        Author.objects.only("name").prefetch_related(Prefetch("books", books))
    ).alist()
    loaded = [book for author in authors for book in author.books.all()]
    return (
        {type(book._state.fetch_mode).__name__ for book in loaded},
        len({id(book._state.peers) for book in loaded}) == 1,
    )


# -- deferred keys ----------------------------------------------------------------------------


def books_deferring_their_author() -> list[Book]:
    books = three_books()
    for book in books:
        del book.__dict__["author_id"]
    return books


@dataclass(frozen=True)
class KeyLoad:
    error: str | None
    author_pks: list[int | None]
    params: list[tuple[Any, ...]]


async def prefetch_with_deferred_keys(env: CompileEnv, *keys: tuple[int, int]) -> KeyLoad:
    """Prefetch the author of three books whose ``author_id`` is deferred; the key query answers
    ``keys`` (pk, author_id)."""
    books = books_deferring_their_author()
    env.default.queue(list(keys))
    env.default.queue(list(AUTHOR_ROWS))
    error = None
    try:
        await run_scopeless_core(prefetch_core(books, "author"))
    except Exception as exc:
        error = type(exc).__name__
    return KeyLoad(
        error,
        [getattr(cached_relation(book, "author"), "pk", None) for book in books],
        [tuple(statement.params or ()) for statement in env.default.statements],
    )


async def prefetch_of_a_book_rekeyed_in_its_key_load(env: CompileEnv, index: int) -> KeyLoad:
    """``prefetch_with_deferred_keys``, with book ``index`` given the pk 99 while the key query is in
    flight; a second key query answers the new pk."""
    books = books_deferring_their_author()
    env.default.queue([(1, 10), (2, 11), (3, 10)])
    env.default.queue([(99, 11)])
    env.default.queue(list(AUTHOR_ROWS))
    hold = env.default.hold_statements()
    task = asyncio.ensure_future(run_scopeless_core(prefetch_core(books, "author")))
    await hold.wait_entered()
    books[index].pk = 99
    hold.release()
    await asyncio.wait([task])
    error = task.exception()
    return KeyLoad(
        type(error).__name__ if error else None,
        [getattr(cached_relation(book, "author"), "pk", None) for book in books],
        [tuple(statement.params or ()) for statement in env.default.statements],
    )


# -- many-valued relations --------------------------------------------------------------------


async def books_cancelled_in_flight(env: CompileEnv) -> list[dict[str, Any]]:
    """The prefetched caches of two authors after their ``books`` prefetch was cancelled."""
    authors = [saved_author(10), saved_author(11)]
    hold = env.default.hold_statements()
    task = asyncio.ensure_future(run_scopeless_core(prefetch_core(authors, "books")))
    await hold.wait_entered()
    task.cancel()
    await asyncio.wait([task])
    assert task.cancelled()
    return [vars(author)["_prefetched_objects_cache"] for author in authors]


_registry = Apps()


class Shed(models.Model):
    class Meta:
        app_label = "prefetching"
        apps = _registry

    def __str__(self) -> str:
        return f"shed {self.pk}"


class Tool(models.Model):
    shed = models.ForeignKey(Shed, on_delete=models.CASCADE, related_name="tools")

    class Meta:
        app_label = "prefetching"
        apps = _registry

    def __str__(self) -> str:
        return f"tool {self.pk}"


class OwnManagerDescriptor(ReverseManyToOneDescriptor):
    """Overrides ``__get__``: the manager is not the one the port knows."""

    def __get__(self, instance: Any, cls: Any = None) -> Any:
        return super().__get__(instance, cls)


class OwnPrefetcher:
    """A prefetcher Django does not define: its QuerySets are built by user code."""

    def is_cached(self, instance: Any) -> bool:
        return False

    def get_prefetch_querysets(self, instances: Any, querysets: Any = None) -> Any:
        raise AssertionError("user code that may query ran")


async def prefetch_through(env: CompileEnv, kind: str) -> tuple[str, str, int]:
    """(error type, message, statements) of a prefetch through a descriptor that is not Django's own:
    a subclass ("overriding"), or a prefetcher of the user ("own")."""
    original = Shed.__dict__["tools"]
    replacement = {"overriding": lambda: OwnManagerDescriptor(original.rel), "own": OwnPrefetcher}
    Shed.tools = replacement[kind]()  # ty: ignore[missing-attribute]
    shed = Shed(pk=1)
    shed._state.db = ALIAS
    shed._state.adding = False
    try:
        await run_scopeless_core(prefetch_core([shed], "tools"))
    except Exception as exc:
        return type(exc).__name__, str(exc), len(env.default.statements)
    finally:
        Shed.tools = original  # ty: ignore[missing-attribute]
    return "none", "", len(env.default.statements)


async def prefetch_that_selects_for_update(env: CompileEnv) -> tuple[str, int]:
    """(error type, statements) of a ``Prefetch`` whose QuerySet locks its rows, outside a block."""
    authors = [saved_author(10)]
    lookup = Prefetch("books", Book.objects.select_for_update())
    try:
        await run_scopeless_core(prefetch_core(authors, lookup))
    except Exception as exc:
        return type(exc).__name__, len(env.default.statements)
    return "none", len(env.default.statements)


# -- the lookups a base manager adds ----------------------------------------------------------


class LockingManager(models.Manager):
    """Its QuerySets select for update."""

    def get_queryset(self) -> Any:
        return super().get_queryset().select_for_update()


class DepotManager(models.Manager):
    """Its QuerySets prefetch the depot."""

    def get_queryset(self) -> Any:
        return super().get_queryset().prefetch_related("depot")


def _meta(**options: Any) -> type:
    return type("Meta", (), {"app_label": "prefetching", "apps": _registry, **options})


class Depot(models.Model):
    Meta = _meta()

    def __str__(self) -> str:
        return f"depot {self.pk}"


class LockedDepot(models.Model):
    objects = LockingManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return f"locked depot {self.pk}"


class Crate(models.Model):
    """Following a relation to it prefetches its depot."""

    depot = models.ForeignKey(Depot, on_delete=models.CASCADE, related_name="+")

    objects = DepotManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return f"crate {self.pk}"


class LockedCrate(models.Model):
    """The same with a depot whose own base manager selects for update."""

    depot = models.ForeignKey(LockedDepot, on_delete=models.CASCADE, related_name="+")

    objects = DepotManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return f"locked crate {self.pk}"


class Parcel(models.Model):
    crate = models.ForeignKey(Crate, on_delete=models.CASCADE, related_name="+")
    locked_crate = models.ForeignKey(LockedCrate, on_delete=models.CASCADE, related_name="+")

    Meta = _meta()

    def __str__(self) -> str:
        return f"parcel {self.pk}"


class LockedParcel(models.Model):
    """Its own base manager, which loads its deferred fields, selects for update."""

    depot = models.ForeignKey(Depot, on_delete=models.CASCADE, related_name="+")

    objects = models.Manager()
    locking = LockingManager()

    Meta = _meta(base_manager_name="locking")

    def __str__(self) -> str:
        return f"locked parcel {self.pk}"


FETCH_MODES = {"peers": AFETCH_PEERS, "one": AFETCH_ONE}


def _parcels() -> list[Parcel]:
    """Two live peers, so that ``AFETCH_PEERS`` takes the many-path."""
    return peered([saved(Parcel(pk=pk, crate_id=5, locked_crate_id=5)) for pk in (1, 2)])


async def afetch_cancelled_in_an_added_lookup(env: CompileEnv, mode: str) -> tuple[bool, Any, Any]:
    """``afetch("crate")`` cancelled while the lookup of the crate's base manager runs: (cancelled,
    the parcel's crate, that crate's depot), ``"<missing>"`` for an empty relation cache."""
    parcel, _peer = _parcels()
    env.default.queue([(5, 9)])
    task = await _cancelled_in_its_second_statement(
        env, afetch(parcel, "crate", mode=FETCH_MODES[mode])
    )
    crate = cached_relation(parcel, "crate")
    depot = "<missing>" if crate == "<missing>" else cached_relation(crate, "depot")
    return task.cancelled(), str(crate), depot


async def afetch_whose_added_lookup_locks(env: CompileEnv, mode: str) -> tuple[str, int]:
    """(error type, statements) of an ``afetch()`` whose relation adds a lookup through a base manager
    that selects for update, outside a block."""
    parcel, _peer = _parcels()
    env.default.queue([(5, 9)])
    try:
        await afetch(parcel, "locked_crate", mode=FETCH_MODES[mode])
    except Exception as exc:
        return type(exc).__name__, len(env.default.statements)
    return "none", len(env.default.statements)


async def alist_with_a_deferred_key_behind_a_lock(env: CompileEnv) -> tuple[str, str, int]:
    """(error type, message, statements) of an ``alist()`` whose prefetch reads a deferred key that
    Django would load through a base manager that selects for update."""
    env.default.queue([(1,)])
    try:
        await aq(LockedParcel.objects.only("pk").prefetch_related("depot")).alist()
    except Exception as exc:
        return type(exc).__name__, str(exc), len(env.default.statements)
    return "none", "", len(env.default.statements)


async def generic_relation_without_its_content_type(env: CompileEnv) -> tuple[str, int]:
    """(error type, statements) of the prefetch of a ``GenericRelation`` whose model has no
    ContentType row."""
    env.default.queue([])
    try:
        with isolated_content_type_cache():
            await run_scopeless_core(prefetch_core(three_books(), "comments"))
    except Exception as exc:
        return type(exc).__name__, len(env.default.statements)
    return "none", len(env.default.statements)


# -- InScope ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class ScopeCall:
    answer: Any
    sees_the_wrapper: bool
    opened_first: bool


async def call_in_scope(env: CompileEnv, call: Callable[[Any], Any]) -> ScopeCall:
    seen: list[Any] = []

    def recording(wrapper: Any) -> Any:
        seen.append(connections[ALIAS] is wrapper)
        return call(wrapper)

    def core() -> Core[Any]:
        return (yield InScope(ALIAS, recording))

    answer = await run_scopeless_core(core())
    return ScopeCall(answer, seen == [True], all(env.opened_when_wrapper_asked))


async def failing_call_in_scope(env: CompileEnv) -> str:
    """The error an ``InScope`` call raised, as the core caught it."""

    def fail(wrapper: Any) -> None:
        raise LookupError("in scope")

    def core() -> Core[str]:
        try:
            yield InScope(ALIAS, fail)
        except LookupError as exc:
            return str(exc)
        return "not raised"

    return await run_scopeless_core(core())
