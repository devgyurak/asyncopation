"""Edges of the ``prefetch_related`` core that no seeded QuerySet reaches (#17, no database): instances
of two models or two aliases in one level, keys that are deferred where Django reads them early, the
connection a request names, and what a run leaves on the caller's own objects."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from unittest import mock

import pytest
from django.apps import AppConfig
from django.apps.registry import Apps
from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import FETCH_ONE, Prefetch  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation import aq
from asyncopation._django import prefetch as ported_prefetch
from asyncopation._django import reads
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation._django.release import AFTER_6_1
from asyncopation.engine.deferred import load_keys_core
from asyncopation.engine.prefetch import prefetch_core
from asyncopation.engine.runner import BatchSize, Core, InScope, run_scopeless_core
from harness.catalog.models import AuthorProfile, Book, Comment, Tag
from tests.support.afetch_unit import saved
from tests.support.compile_wrappers import make_wrapper
from tests.support.engine.evaluate import CompileEnv
from tests.support.engine.prefetching import BOOK_ROWS, slim_books
from tests.support.engine.scopeless import (
    AUTHOR_ROWS,
    OTHER,
    cached_relation,
    saved_author,
    saved_book,
)
from tests.support.related_managers import isolated_content_type_cache

AUTHOR_TYPE, BOOK_TYPE = 71, 72


def through_rows(*rows: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    """What the query of a many-to-many prefetch answers. Each of ``rows`` begins with the key in the join table,
    which is an ``extra()`` column of 6.1; later it is an annotation, behind the columns of the model."""
    return [(*columns, key) if AFTER_6_1 else (key, *columns) for key, *columns in rows]


WRITTEN = datetime(2026, 1, 2, tzinfo=UTC)

APP_LABEL = "prefetch_edges"


def _registry_with_an_app() -> Apps:
    """An isolated registry that lists its models: without an app config a model does not see the
    many-to-many relations that point at it."""
    registry = Apps()
    config = AppConfig(APP_LABEL, sys.modules[__name__])
    config.apps = registry
    config.models = registry.all_models[APP_LABEL]
    registry.app_configs[APP_LABEL] = config
    return registry


_registry = _registry_with_an_app()


def _meta(**options: Any) -> type:
    return type("Meta", (), {"app_label": APP_LABEL, "apps": _registry, **options})


class Label(models.Model):
    Meta = _meta()

    def __str__(self) -> str:
        return f"label {self.pk}"


class Slot(models.Model):
    """Its many-to-many matches on ``code``, which ``only()`` can defer."""

    code = models.CharField(max_length=10, unique=True)
    labels = models.ManyToManyField(Label, through="Tagging", related_name="slots")

    Meta = _meta()

    def __str__(self) -> str:
        return f"slot {self.pk}"


class Tagging(models.Model):
    slot = models.ForeignKey(Slot, on_delete=models.CASCADE, to_field="code", related_name="+")
    label = models.ForeignKey(Label, on_delete=models.CASCADE, related_name="+")

    Meta = _meta()

    def __str__(self) -> str:
        return f"tagging {self.pk}"


class Vehicle(models.Model):
    Meta = _meta()

    def __str__(self) -> str:
        return f"vehicle {self.pk}"


class Car(Vehicle):
    Meta = _meta()


class Part(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name="parts")

    Meta = _meta()

    def __str__(self) -> str:
        return f"part {self.pk}"


class Note(models.Model):
    """Its object ids are text, the primary keys they name integers."""

    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE, related_name="+")
    object_id = models.CharField(max_length=20)
    target = GenericForeignKey("content_type", "object_id")

    Meta = _meta()

    def __str__(self) -> str:
        return f"note {self.pk}"


class Board(models.Model):
    notes = GenericRelation(Note)

    Meta = _meta()

    def __str__(self) -> str:
        return f"board {self.pk}"


class OwnAttribute:
    """A class attribute of the user in the place of a field's ``DeferredAttribute``."""

    def __get__(self, instance: Any, cls: Any = None) -> Any:
        if instance is None:
            return self
        raise AssertionError("the user's descriptor ran")


def _without(instance: Any, *attnames: str) -> Any:
    """``instance`` with ``attnames`` deferred."""
    for attname in attnames:
        del instance.__dict__[attname]
    return instance


def _pks(instance: Any, name: str) -> list[int]:
    """The pks of the prefetched rows of ``instance.<name>``."""
    return [row.pk for row in instance._prefetched_objects_cache[name]._result_cache]


def _params(driver: Any) -> list[tuple[Any, ...]]:
    return [tuple(statement.params or ()) for statement in driver.statements]


def _comment_row(pk: int, content_type_id: int, object_id: int) -> tuple[Any, ...]:
    return (pk, content_type_id, object_id, "body", WRITTEN)


# -- what a run publishes ------------------------------------------------------------------------


async def prefetch_done_after_alist(env: CompileEnv) -> bool:
    books = aq(slim_books("author"))  # a clone: its own QuerySet is the evaluated one
    env.default.queue(list(BOOK_ROWS))
    env.default.queue(list(AUTHOR_ROWS))
    await books.alist()
    return books.queryset._prefetch_done


async def prefetch_done_of_a_related_queryset(env: CompileEnv) -> tuple[bool, int]:
    """Whether the QuerySet cached for ``author.books`` counts as prefetched when its ``Prefetch`` has
    lookups of its own, and the statements."""
    author = saved_author(10)
    env.default.queue([BOOK_ROWS[0]])
    env.default.queue([])
    books = Book.objects.only("title", "author").prefetch_related("orders")
    await run_scopeless_core(prefetch_core([author], Prefetch("books", books)))
    cached: Any = author
    done = cached._prefetched_objects_cache["books"]._prefetch_done
    return done, len(env.default.statements)


async def lookup_of_a_property(env: CompileEnv) -> tuple[str, str]:
    """The error of a lookup whose last part exists on the model and is no relation."""
    try:
        await run_scopeless_core(prefetch_core([saved_book(1, 10)], "pk"))
    except Exception as exc:
        return type(exc).__name__, str(exc)
    return "none", ""


async def nested_prefetch_object_after_a_run(env: CompileEnv) -> tuple[str, str]:
    """The paths of a ``Prefetch`` the caller nested in another one's QuerySet, after a run."""
    nested = Prefetch("orders", to_attr="sales")
    env.default.queue([])
    lookup = Prefetch("books", Book.objects.prefetch_related(nested))
    await run_scopeless_core(prefetch_core([saved_author(10)], lookup))
    return nested.prefetch_through, nested.prefetch_to


async def below_an_already_prefetched_relation(env: CompileEnv) -> list[tuple[Any, ...]]:
    """The parameters of the second of two runs, which descends through the lists the first loaded."""
    authors = [saved_author(10), saved_author(11)]
    slim = Prefetch("books", Book.objects.only("title", "author"))
    env.default.queue(list(BOOK_ROWS))
    await run_scopeless_core(prefetch_core(authors, slim))
    env.default.queue([])
    await run_scopeless_core(prefetch_core(authors, "books__orders"))
    return _params(env.default)[1:]


# -- what another task did while the level's statement was in flight -------------------------------

SENTINEL: list[Any] = []  # recognised by identity


def _cache_books(author: Any) -> None:
    author._prefetched_objects_cache["books"] = SENTINEL


def _set_shelf(author: Any) -> None:
    author.shelf = SENTINEL


def _rekey(author: Any) -> None:
    author.pk = 99


MEANWHILE: dict[str, Callable[[Any], None]] = {
    "cached": _cache_books,
    "to-attr": _set_shelf,
    "rekeyed": _rekey,
}


async def many_valued_level(
    env: CompileEnv, meanwhile: str, to_attr: str | None
) -> tuple[str, list[int]]:
    """Prefetch the books of authors 10 and 11 while ``MEANWHILE[meanwhile]`` changes the first one:
    what the first one holds ("kept": what was put there, "nothing", "loaded"), the second's books."""
    authors: list[Any] = [saved_author(10), saved_author(11)]
    env.default.queue(list(BOOK_ROWS))
    lookup = Prefetch("books", Book.objects.only("title", "author"), to_attr=to_attr)
    hold = env.default.hold_statements()
    task = asyncio.ensure_future(run_scopeless_core(prefetch_core(authors, lookup)))
    await hold.wait_entered()
    MEANWHILE[meanwhile](authors[0])
    hold.release()
    await task

    def held(author: Any) -> Any:
        if to_attr is not None:
            return vars(author).get(to_attr)
        return author._prefetched_objects_cache.get("books")

    first = {id(SENTINEL): "kept", id(None): "nothing"}.get(id(held(authors[0])), "loaded")
    return first, [book.pk for book in held(authors[1])]


async def descent_past_a_rekeyed_book(env: CompileEnv) -> tuple[list[tuple[Any, ...]], Any]:
    """``author__publisher`` of two books; while the authors load another task caches the first one's
    author and re-keys the second. (parameters of each statement, the publisher the first one's author
    holds)."""
    books: list[Any] = [saved_book(1, 10), saved_book(2, 11)]
    env.default.queue(list(AUTHOR_ROWS))
    env.default.queue([(5, "pub", "US")])
    hold = env.default.hold_statements()
    task = asyncio.ensure_future(run_scopeless_core(prefetch_core(books, "author__publisher")))
    await hold.wait_entered()
    author = saved_author(10)
    author.publisher_id = 5
    books[0].author = author
    books[1].author_id = 12
    hold.release()
    await task
    publisher = cached_relation(books[0].author, "publisher")
    return _params(env.default), getattr(publisher, "pk", None)


async def many_to_many_by_release(env: CompileEnv, *, after_6_1: bool) -> list[list[int]]:
    """The tags of two books, prefetched with the branch for Django 6.1 or the one for what comes after it. Both
    run on both: only an ``extra()`` column of 6.1 comes first in the row."""
    books: list[Any] = [saved_book(1, 10), saved_book(2, 11)]
    rows: list[tuple[Any, ...]] = [(7, "x", 1), (8, "y", 2)]
    if not (after_6_1 or AFTER_6_1):
        rows = [(key, *columns) for *columns, key in rows]
    env.default.queue(rows)
    with mock.patch.object(ported_prefetch, "AFTER_6_1", after_6_1):
        await run_scopeless_core(prefetch_core(books, "tags"))
    return [_pks(book, "tags") for book in books]


def refusal_of_an_object_without_a_key(*, after_6_1: bool) -> str:
    """The message of ``contains()`` for an object that has no primary key, by release."""
    with (
        mock.patch.object(reads, "AFTER_6_1", after_6_1),
        pytest.raises(ValueError, match="cannot be used on") as caught,
    ):
        reads.contains_queryset(Tag.objects.all(), Tag())
    return str(caught.value)


async def many_to_many_rekeyed_while_its_alias_opens(
    env: CompileEnv,
) -> tuple[bool, dict[str, Any], list[int]]:
    """Prefetch the tags (of ``other``, not open yet) of two books, the first given the pk 99 before
    any statement ran: whether that was so, the first one's prefetched caches, the second's tags."""
    books: list[Any] = [saved_book(1, 10), saved_book(2, 11)]
    env.other.queue(through_rows((1, 7, "x"), (2, 8, "y")))
    lookup = Prefetch("tags", Tag.objects.using(OTHER))
    task = asyncio.ensure_future(run_scopeless_core(prefetch_core(books, lookup)))
    await asyncio.sleep(0)
    before_any_statement = not task.done() and not env.other.statements
    books[0].pk = 99
    await task
    return before_any_statement, books[0]._prefetched_objects_cache, _pks(books[1], "tags")


# -- the connection is read inside a scope only ---------------------------------------------------


async def tags_of_two_books(env: CompileEnv, *, sliced: bool) -> list[list[int]]:
    """``alist()`` with a many-to-many ``Prefetch``, without wrappers behind ``connections[alias]``."""
    tags = Tag.objects.order_by("name")
    lookup = Prefetch("tags", tags[:1] if sliced else tags, to_attr="labels")
    env.default.queue([(1, "one"), (2, "two")])
    env.default.queue(through_rows((1, 7, "x"), (2, 8, "y")))
    books: list[Any] = await aq(Book.objects.only("title").prefetch_related(lookup)).alist()
    return [[tag.pk for tag in book.labels] for book in books]


async def lookups_run_before_the_back_pointers(env: CompileEnv) -> tuple[bool, list[Any]]:
    """Prefetch the books of an author loaded with ``only("name")``, with a lookup back to the author:
    whether each book's author is the instance the prefetch started from, and the author's email."""
    author: Any = _without(saved_author(10), "email")
    env.default.queue([BOOK_ROWS[0]])
    env.default.queue([AUTHOR_ROWS[0]])
    books = Book.objects.only("title", "author").prefetch_related("author")
    await run_scopeless_core(prefetch_core([author], Prefetch("books", books)))
    loaded = [book.author for book in author.books.all()]
    return loaded == [author] and loaded[0] is author, [vars(one).get("email") for one in loaded]


# -- instances of two models and two aliases ------------------------------------------------------


@dataclass(frozen=True)
class MixedLevel:
    author_comments: list[int]
    book_comments: list[int]
    default_statements: int
    other_statements: int


async def generic_relation_of_two_models_on_two_aliases(env: CompileEnv) -> MixedLevel:
    """Prefetch ``comments`` of an author of ``default`` and a book of ``other`` that share a pk, on a
    cold ContentType cache: Django looks both types up on the first instance's alias for the query and
    each on its own instance's alias for the assignment."""
    author, book = saved_author(10), saved_book(10, None, OTHER)
    env.default.queue([(AUTHOR_TYPE, "catalog", "author")])
    env.default.queue([(BOOK_TYPE, "catalog", "book")])
    env.default.queue([_comment_row(1, AUTHOR_TYPE, 10), _comment_row(2, BOOK_TYPE, 10)])
    env.other.queue([(BOOK_TYPE, "catalog", "book")])
    with isolated_content_type_cache():
        await run_scopeless_core(prefetch_core([author, book], "comments"))
    return MixedLevel(
        _pks(author, "comments"),
        _pks(book, "comments"),
        len(env.default.statements),
        len(env.other.statements),
    )


def _drive(core: Core[Any], rows: list[list[Any]]) -> list[Any]:
    """The requests of ``core``: a batch covers every object, an ``InScope`` call gets a compile-only
    wrapper, an ``Evaluate`` the next of ``rows`` (nothing once they are used up)."""
    requests: list[Any] = []
    answers = iter(rows)
    try:
        request = next(core)
        while True:
            requests.append(request)
            if isinstance(request, BatchSize):
                answer: Any = request.count
            elif isinstance(request, InScope):
                answer = request.call(make_wrapper(request.alias))
            else:
                answer = next(answers, [])
            request = core.send(answer)
    except StopIteration:
        return requests


def deferred_author_ids_of(kind: str) -> tuple[list[tuple[str, str]], list[int]]:
    """Load the deferred ``author_id`` of two instances: of two aliases, or of two models. The first
    query also answers a row with the second instance's pk, which is another object's. ((model, alias)
    of each query, the loaded values)."""
    first = _without(saved_book(1, 10), "author_id")
    second = {
        "aliases": lambda: saved_book(2, 11, OTHER),
        "models": lambda: saved(AuthorProfile(pk=2, author_id=11)),
    }[kind]()
    instances = [first, _without(second, "author_id")]
    core = load_keys_core(
        instances, lambda obj: None if "author_id" in vars(obj) else "author_id", "author"
    )
    requests = _drive(core, [[(1, 10), (2, 99)], [(2, 11)]])
    queries = [
        (request.queryset.model.__name__, request.queryset.db)
        for request in requests
        if not isinstance(request, BatchSize)
    ]
    return queries, [vars(instance)["author_id"] for instance in instances]


# -- deferred keys --------------------------------------------------------------------------------


async def many_to_many_on_a_deferred_key(env: CompileEnv) -> tuple[list[tuple[Any, ...]], Any]:
    """Prefetch a many-to-many whose match key is deferred: building the first instance's manager
    already reads it. (parameters of each statement, the labels of each slot)."""
    slots = [_without(saved(Slot(pk=pk, code="")), "code") for pk in (1, 2)]
    env.default.queue([(1, "a"), (2, "b")])
    env.default.queue(through_rows(("a", 5), ("b", 6)))
    await run_scopeless_core(prefetch_core(slots, "labels"))
    return _params(env.default), [_pks(slot, "labels") for slot in slots]


async def reverse_relation_of_a_child_without_its_parent_pk(
    env: CompileEnv,
) -> tuple[list[tuple[Any, ...]], list[int]]:
    """Prefetch the parent model's relation of a child whose parent pk is deferred: its value is the
    child's own link. (parameters of each statement, the parts)."""
    car = _without(saved(Car(id=3, vehicle_ptr_id=3)), "id")
    env.default.queue([(8, 3)])
    await run_scopeless_core(prefetch_core([car], "parts"))
    return _params(env.default), _pks(car, "parts")


async def deferred_key_behind_an_own_attribute(
    env: CompileEnv, monkeypatch: Any
) -> tuple[str, str, int]:
    """(error type, message, statements) of a prefetch that needs a deferred key whose class attribute
    is the user's own descriptor."""
    part = _without(saved(Part(pk=1, vehicle_id=3)), "vehicle_id")
    monkeypatch.setattr(Part, "vehicle_id", OwnAttribute())
    try:
        await run_scopeless_core(prefetch_core([part], "vehicle"))
    except Exception as exc:
        return type(exc).__name__, str(exc), len(env.default.statements)
    return "none", "", len(env.default.statements)


async def to_attr_of_authors_with_one_filled(env: CompileEnv) -> list[tuple[Any, ...]]:
    """The parameters of a ``to_attr`` prefetch on a deferred key when the second of two slots has its
    ``to_attr`` already: its key is not needed."""
    slots = [_without(saved(Slot(pk=pk, code="")), "code") for pk in (1, 2)]
    slots[1].held = []
    env.default.queue([(1, "a")])
    env.default.queue(through_rows(("a", 5)))
    await run_scopeless_core(prefetch_core(slots, Prefetch("labels", to_attr="held")))
    return _params(env.default)


async def labels_of_slots_with_one_filled(env: CompileEnv) -> list[tuple[Any, ...]]:
    """The parameters of a prefetch on a deferred key when the second of two slots has the relation
    cached already: its key is not needed."""
    slots = [_without(saved(Slot(pk=pk, code="")), "code") for pk in (1, 2)]
    slots[1]._prefetched_objects_cache = {"labels": SENTINEL}
    env.default.queue([(1, "a")])
    env.default.queue(through_rows(("a", 5)))
    await run_scopeless_core(prefetch_core(slots, "labels"))
    return _params(env.default)


class Crate(models.Model):
    """Its many-to-many has no ``related_name``: the reverse side is read as ``crate_set`` and cached
    as ``crate``."""

    labels = models.ManyToManyField(Label)
    slot = models.ForeignKey(Slot, null=True, on_delete=models.CASCADE, related_name="+")

    Meta = _meta()

    def __str__(self) -> str:
        return f"crate {self.pk}"


class Bin(models.Model):
    """The same on ``Slot``, matched on its ``code``."""

    slots = models.ManyToManyField(Slot, through="Filing")

    Meta = _meta()

    def __str__(self) -> str:
        return f"bin {self.pk}"


class Filing(models.Model):
    bin = models.ForeignKey(Bin, on_delete=models.CASCADE, related_name="+")
    slot = models.ForeignKey(Slot, on_delete=models.CASCADE, to_field="code", related_name="+")

    Meta = _meta()

    def __str__(self) -> str:
        return f"filing {self.pk}"


def _hold(instance: Any, row: Any) -> None:
    """Fill the unnamed reverse many-to-many of ``instance`` with ``row``."""
    rows: Any = type(row).objects.all()
    rows._result_cache = [saved(row)]
    instance._prefetched_objects_cache = {row._meta.model_name: rows}


def _hold_crate_9(label: Any) -> None:
    _hold(label, Crate(pk=9, slot_id=3))


async def unnamed_reverse_many_to_many(env: CompileEnv, when: str) -> tuple[list[int], list[int]]:
    """Prefetch ``crate_set`` of two labels, the first one's relation filled with crate 9 ``before`` the
    prefetch or ``meanwhile``: the crates each one holds."""
    labels: list[Any] = [saved(Label(pk=pk)) for pk in (1, 2)]
    env.default.queue(through_rows((1, 5, None), (2, 6, None)))
    hold = env.default.hold_statements()

    def fill() -> None:
        _hold_crate_9(labels[0])

    if when == "before":
        fill()
    task = asyncio.ensure_future(run_scopeless_core(prefetch_core(labels, "crate_set")))
    await hold.wait_entered()
    if when == "meanwhile":
        fill()
    hold.release()
    await task
    first, second = ([crate.pk for crate in label.crate_set.all()] for label in labels)
    return first, second


async def level_below_an_unnamed_reverse_many_to_many(
    env: CompileEnv,
) -> tuple[list[tuple[Any, ...]], list[Any]]:
    """``crate_set__slot`` of two labels, the first one's crates filled meanwhile and the second one's
    before: the parameters of each statement, the code of the slot each label's crates hold."""
    labels: list[Any] = [saved(Label(pk=pk)) for pk in (1, 2)]
    _hold(labels[1], Crate(pk=8))
    env.default.queue(through_rows((1, 5, 4), (2, 6, 4)))
    env.default.queue([(3, "c"), (4, "d")])
    hold = env.default.hold_statements()
    task = asyncio.ensure_future(run_scopeless_core(prefetch_core(labels, "crate_set__slot")))
    await hold.wait_entered()
    _hold_crate_9(labels[0])
    hold.release()
    await task
    held = [crate for label in labels for crate in label.crate_set.all()]
    return _params(env.default), [cached_relation(crate, "slot").code for crate in held]


async def unnamed_reverse_many_to_many_filled_during_the_key_load(
    env: CompileEnv,
) -> tuple[bool, list[int]]:
    """Prefetch ``bin_set`` of a slot whose ``code`` is deferred, the bins filled while ``code`` loads:
    whether it was still deferred then, the bins the slot holds."""
    slot: Any = _without(saved(Slot(pk=1, code="c")), "code")
    env.default.queue([(1, "c")])
    env.default.queue(through_rows(("c", 5)))
    hold = env.default.hold_statements()
    task = asyncio.ensure_future(run_scopeless_core(prefetch_core([slot], "bin_set")))
    await hold.wait_entered()
    still_deferred = "code" not in vars(slot)
    _hold(slot, Bin(pk=9))
    hold.release()
    await task
    return still_deferred, _pks(slot, "bin")


async def unnamed_reverse_many_to_many_filled_while_its_alias_opens(
    env: CompileEnv,
) -> tuple[bool, list[int]]:
    """Prefetch ``crate_set`` of ``other`` (not open yet), the first label's crates filled before any
    statement ran: whether that was so, the crates the first one holds."""
    labels: list[Any] = [saved(Label(pk=pk)) for pk in (1, 2)]
    env.other.queue(through_rows((1, 5, None), (2, 6, None)))
    lookup = Prefetch("crate_set", Crate.objects.using(OTHER))
    task = asyncio.ensure_future(run_scopeless_core(prefetch_core(labels, lookup)))
    await asyncio.sleep(0)
    before_any_statement = not task.done() and not env.other.statements
    _hold_crate_9(labels[0])
    await task
    return before_any_statement, _pks(labels[0], "crate")


# -- the QuerySet of a level ----------------------------------------------------------------------


def sliced_level_scopes(alias: str | None) -> list[str]:
    """The aliases whose connection a sliced ``Prefetch`` asks for; ``alias`` is its ``using()``."""
    books = Book.objects.order_by("title")
    lookup = Prefetch("books", (books if alias is None else books.using(alias))[:2], to_attr="top")
    requests = _drive(prefetch_core([saved_author(10)], lookup), [])
    return [request.alias for request in requests if isinstance(request, InScope)]


def hinted_instance(kind: str) -> tuple[bool, str]:
    """Whether the level's QuerySet hints the first instance to a router, and the model it loads."""
    authors = [saved_author(10), saved_author(11)]
    lookup = {"own": lambda: "books", "given": lambda: Prefetch("books", Book.objects.all())}
    core = prefetch_core(authors, lookup[kind]())
    # Read while the request is served: the assignment hints every instance in turn.
    request: Any = next(core)
    queryset = request.queryset
    core.close()
    return queryset._hints.get("instance") is authors[0], queryset.model.__name__


# -- generic relations ----------------------------------------------------------------------------


async def generic_targets_in_the_asked_mode(env: CompileEnv) -> str:
    """The fetch mode of the target loaded for a ``FETCH_ONE`` comment when the caller asks for
    ``FETCH_RAISE_PEERS``."""
    comment = saved(Comment(pk=1, content_type_id=AUTHOR_TYPE, object_id=10), FETCH_ONE)
    env.default.queue([(AUTHOR_TYPE, "catalog", "author")])
    env.default.queue([AUTHOR_ROWS[0]])
    with isolated_content_type_cache():
        await run_scopeless_core(prefetch_core([comment], "target", mode=FETCH_RAISE_PEERS))
    return type(cached_relation(comment, "target")._state.fetch_mode).__name__


async def notes_with_text_object_ids(env: CompileEnv) -> list[list[int]]:
    """The prefetched notes of two boards, whose integer pks the notes name as text."""
    boards = [saved(Board(pk=pk)) for pk in (1, 2)]
    env.default.queue([(9, APP_LABEL, "board")])
    env.default.queue([(1, 9, "2"), (2, 9, "1"), (3, 9, "2")])
    with isolated_content_type_cache():
        await run_scopeless_core(prefetch_core(boards, "notes"))
    return [_pks(board, "notes") for board in boards]
