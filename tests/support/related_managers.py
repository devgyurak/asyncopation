"""Related managers under `aq()` (issue #18): subjects, the ContentType cache state, differentials.

A generic relation (`author.comments`) looks its ContentType up when the descriptor builds the
manager (Django's `GenericRelatedObjectManager.__init__`), so in a coroutine it needs a warm
ContentType cache. That cache is process-global: `isolated_content_type_cache` empties it for one
test and restores what was there before, so no test depends on the order tests run in. Reading an
owner through a join on a generic relation (`annotate(Count("comments"))`) fills it again, so a
cold-cache test clears it after reading its owner.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any, Literal

from django.db.models import Count
from hypothesis import strategies as st

from harness.catalog.models import Author, Book, Tag
from harness.settings import VENDOR
from tests.support.alist_cases import prefetched_manager
from tests.support.alist_probe import recorded_statements
from tests.support.differential import (
    DifferentialResult,
    QuerySetFactory,
    error_name,
    run_async,
    run_differential,
    run_sync,
)
from tests.support.evaluators import Evaluator
from tests.support.seeded import in_sync

# subject -> (owner model, related manager name); the owner is the first seeded row that has rows
# behind the manager (`orders`: the seed has no orders, so that manager is empty).
SUBJECTS: dict[str, tuple[type[Any], str]] = {
    "reverse-fk": (Author, "books"),
    "generic-author": (Author, "comments"),
    "generic-book": (Book, "comments"),
    "forward-m2m": (Book, "tags"),
    "reverse-m2m": (Tag, "books"),
    "composite-pk-reverse-fk": (Book, "editions"),
    "empty": (Book, "orders"),
}
GENERIC_MODELS = (Author, Book)


def _content_type_manager() -> Any:
    from django.contrib.contenttypes.models import ContentType

    return ContentType.objects


@contextlib.contextmanager
def isolated_content_type_cache() -> Generator[None]:
    """An empty ContentType cache for the block; afterwards the cache holds exactly what it held
    before (copied per alias)."""
    manager = _content_type_manager()
    saved = {alias: dict(entries) for alias, entries in manager._cache.items()}
    manager.clear_cache()
    try:
        yield
    finally:
        manager._cache.clear()
        manager._cache.update(saved)


def cache_content_type(model: Any) -> None:
    """The ContentType of ``model`` on ``default``, without a query."""
    manager = _content_type_manager()
    app_label, name = model._meta.label_lower.split(".")
    manager._add_to_cache("default", manager.model(pk=1, app_label=app_label, model=name))


def related_manager_class(instance: Any, relation: str) -> tuple[str, str]:
    """The module and qualified name of the class of ``instance.<relation>`` (a generic relation looks
    its ContentType up when the manager is made: cached here)."""
    with isolated_content_type_cache():
        cache_content_type(type(instance))
        related = type(getattr(instance, relation))
    return related.__module__, related.__qualname__


def clear_content_type_cache() -> None:
    """Django's own `clear_cache()`: no I/O, every alias."""
    _content_type_manager().clear_cache()


def _warm() -> None:
    _content_type_manager().get_for_models(*GENERIC_MODELS)


async def warm_content_type_cache() -> None:
    """Fill the ContentType cache with the sync ORM, in a worker thread (tests only)."""
    await in_sync(_warm)


def _owner(subject: str) -> Any:
    model, name = SUBJECTS[subject]
    if name == "orders":
        return model.objects.order_by("pk").first()
    owner = model.objects.annotate(n=Count(name)).filter(n__gte=1).order_by("pk").first()
    assert owner is not None, f"the seed has no {model.__name__} with {name}"
    return owner


async def subject_owner(subject: str) -> Any:
    """The owner instance of `subject`, read with the sync ORM."""
    return await in_sync(lambda: _owner(subject))


def unsaved_owner(subject: str) -> Any:
    """An unsaved instance of the owner model of `subject`."""
    return SUBJECTS[subject][0]()


def manager_of(owner: Any, subject: str) -> Any:
    """The related manager: reading it runs Django's descriptor (and, for a generic relation, its
    ContentType lookup)."""
    return getattr(owner, SUBJECTS[subject][1])


def _first_key(subject: str, owner: Any) -> Any:
    row = manager_of(owner, subject).order_by("pk").first()
    return None if row is None else row.pk


async def first_key(subject: str, owner: Any) -> Any:
    """The pk of the first row behind the manager (None for an empty one), with the sync ORM."""
    return await in_sync(lambda: _first_key(subject, owner))


def _sync_read(op: str, key: Any) -> Callable[[Any], Any]:
    return {
        "alist": list,
        "aget": lambda qs: qs.get(pk=key),
        "afirst": lambda qs: qs.first(),
        "acount": lambda qs: qs.count(),
        "aexists": lambda qs: qs.exists(),
    }[op]


def _async_read(op: str, key: Any) -> Callable[[Any], Any]:
    return {
        "alist": lambda wrapper: wrapper.alist(),
        "aget": lambda wrapper: wrapper.aget(pk=key),
        "afirst": lambda wrapper: wrapper.afirst(),
        "acount": lambda wrapper: wrapper.acount(),
        "aexists": lambda wrapper: wrapper.aexists(),
    }[op]


def _identity(source: Any) -> Any:
    return source


async def related_differential(
    owner: Any,
    subject: str,
    op: str,
    *,
    key: Any = None,
    chain: Callable[[Any], Any] = _identity,
) -> DifferentialResult:
    """Sync `<op>(chain(manager.all()))` against `await chain(aq(manager)).<op>()`. The async side
    reads the descriptor in the event loop (so a generic relation needs a warm ContentType cache)."""
    evaluator = _related_evaluator(op, key, chain)
    return await run_differential(lambda: manager_of(owner, subject), evaluator)


def _related_evaluator(op: str, key: Any, chain: Callable[[Any], Any]) -> Evaluator:
    from asyncopation import aq

    sync, async_ = _sync_read(op, key), _async_read(op, key)
    return Evaluator(
        op, lambda manager: sync(chain(manager.all())), lambda manager: async_(chain(aq(manager)))
    )


async def async_first_differential(
    build: QuerySetFactory, evaluator: Evaluator
) -> DifferentialResult:
    """The async side first, then the sync one: the sync ORM fills the ContentType cache, so a
    test of what `aprime_content_types` filled must not let it run before the async side."""
    async_outcome = await run_async(build, evaluator)
    sync_outcome = await run_sync(build, evaluator)
    return DifferentialResult(sync_outcome, async_outcome)


async def primed_related_differential(
    owner: Any,
    subject: str,
    op: str,
    *models: Any,
    key: Any = None,
    chain: Callable[[Any], Any] = _identity,
) -> DifferentialResult:
    """Empty the ContentType cache, `await aprime_content_types(*models)`, then compare
    `aq(manager)` with the sync manager, the async side first (it reads the descriptor before any
    sync code could fill the cache)."""
    from asyncopation import aprime_content_types

    clear_content_type_cache()
    await aprime_content_types(*models)
    return await async_first_differential(
        lambda: manager_of(owner, subject), _related_evaluator(op, key, chain)
    )


async def primed_alist_differential(build: QuerySetFactory, *models: Any) -> DifferentialResult:
    """Empty the ContentType cache, prime it, then `alist()` against the sync list, async first."""
    from asyncopation import aprime_content_types
    from tests.support.evaluators import ASYNCOPATION

    clear_content_type_cache()
    await aprime_content_types(*models)
    return await async_first_differential(build, ASYNCOPATION["list"])


async def descriptor_error(owner: Any, subject: str) -> str:
    """The qualified name of what reading the related manager raises in the event loop, or "none"."""
    try:
        manager_of(owner, subject)
    except Exception as exc:
        return error_name(exc)
    return "none"


async def build_error(build: Callable[[], Any]) -> str:
    """The qualified name of what building the QuerySet raises in the event loop, or "none"."""
    try:
        build()
    except Exception as exc:
        return error_name(exc)
    return "none"


async def descriptor_errors_around_a_clear(owner: Any, subject: str) -> tuple[str, str]:
    """Clear the cache, prime it and read the manager; then `ContentType.objects.clear_cache()`
    (as `flush` does) and read it again: what each read raises ("none" for no error)."""
    from asyncopation import aprime_content_types

    clear_content_type_cache()
    await aprime_content_types(*GENERIC_MODELS)
    before = await descriptor_error(owner, subject)
    clear_content_type_cache()
    return before, await descriptor_error(owner, subject)


async def async_alist_error(build: Callable[[], Any]) -> str:
    """The qualified name of what `await aq(build()).alist()` raises, or "none" (async side only:
    running the sync ORM first would fill the ContentType cache)."""
    from asyncopation import aq

    try:
        await aq(build()).alist()
    except Exception as exc:
        return error_name(exc)
    return "none"


@dataclass(frozen=True)
class PrefetchedIdentity:
    statements: list[str]
    count: int
    same_objects: list[bool]


async def prefetched_identity(
    subject: str, read: Literal["alist", "all-alist"]
) -> PrefetchedIdentity:
    """`aq(<prefetched manager>).alist()` (or `.all().alist()`): the statements it runs and, per row,
    whether it is the very instance the sync `manager.all()` hands out from the prefetch cache."""
    from asyncopation import aq

    manager = await in_sync(lambda: prefetched_manager(subject))
    expected = list(manager.all())
    wrapper = aq(manager) if read == "alist" else aq(manager).all()
    with recorded_statements() as log:
        rows = await wrapper.alist()
    return PrefetchedIdentity(
        list(log),
        len(expected),
        [row is cached for row, cached in zip(rows, expected, strict=True)],
    )


# ----------------------------------------------------------------------------- aprime_content_types
def _cache_entries() -> dict[str, dict[Any, tuple[Any, ...]]]:
    """Per alias, every cache key -> (pk, app_label, model, _state.db, fetch mode class)."""
    return {
        alias: {
            key: (ct.pk, ct.app_label, ct.model, ct._state.db, type(ct._state.fetch_mode).__name__)
            for key, ct in entries.items()
        }
        for alias, entries in _content_type_manager()._cache.items()
    }


def _sync_cache_of_get_for_models() -> dict[str, dict[Any, tuple[Any, ...]]]:
    with isolated_content_type_cache():
        _warm()
        return _cache_entries()


@dataclass(frozen=True)
class CachePair:
    sync: dict[str, dict[Any, tuple[Any, ...]]]
    async_: dict[str, dict[Any, tuple[Any, ...]]]


async def primed_cache_against_sync() -> CachePair:
    """The cache Django's `get_for_models(Author, Book)` leaves, against the one
    `aprime_content_types(Author, Book)` leaves (each from an empty cache)."""
    from asyncopation import aprime_content_types

    sync = await in_sync(_sync_cache_of_get_for_models)
    with isolated_content_type_cache():
        await aprime_content_types(*GENERIC_MODELS)
        async_ = _cache_entries()
    return CachePair(sync, async_)


def _sync_statements_of_get_for_models() -> int:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with isolated_content_type_cache(), CaptureQueriesContext(connection) as captured:
        _warm()
    return len(captured.captured_queries)


@dataclass(frozen=True)
class StatementCounts:
    sync: int
    async_: int


async def prime_statements_against_sync() -> StatementCounts:
    """Statements of a cold `get_for_models(Author, Book)` and of `aprime_content_types` alike."""
    from asyncopation import aprime_content_types

    sync = await in_sync(_sync_statements_of_get_for_models)
    with isolated_content_type_cache(), recorded_statements() as log:
        await aprime_content_types(*GENERIC_MODELS)
    return StatementCounts(sync, len(log))


async def prime_sync_connection_attempts() -> tuple[int, set[Any]]:
    """Priming a cold cache: (calls into Django's sync connect paths, the keys it cached on the
    default alias)."""
    from asyncopation import aprime_content_types
    from tests.support.connect_counter import count_sync_connection_attempts

    with isolated_content_type_cache(), count_sync_connection_attempts() as counter:
        await aprime_content_types(*GENERIC_MODELS)
        keys = set(_content_type_manager()._cache.get("default", {}))
    return counter.count, keys


@dataclass(frozen=True)
class ConcurrentPrimes:
    one: dict[str, dict[Any, tuple[Any, ...]]]
    two_under_gather: dict[str, dict[Any, tuple[Any, ...]]]


async def concurrent_primes() -> ConcurrentPrimes:
    """The cache one prime leaves, against the one two primes under `gather` leave (both from an
    empty cache)."""
    import asyncio

    from asyncopation import aprime_content_types

    with isolated_content_type_cache():
        await aprime_content_types(*GENERIC_MODELS)
        one = _cache_entries()
    with isolated_content_type_cache():
        await asyncio.gather(
            aprime_content_types(*GENERIC_MODELS), aprime_content_types(*GENERIC_MODELS)
        )
        two = _cache_entries()
    return ConcurrentPrimes(one, two)


# ------------------------------------------------------------------------------ Hypothesis
# Related-manager sources with generated chains: per subject, filters that select rows of the
# seed and orderings over the related model's own columns; `pk` always breaks ties.
_CHAIN_FILTERS: dict[str, dict[str, st.SearchStrategy[Any]]] = {
    "reverse-fk": {"published": st.booleans(), "pages__gte": st.integers(0, 1300)},
    "forward-m2m": {"name__startswith": st.sampled_from(["tag-", "tag-1", "nope"])},
    "reverse-m2m": {"published": st.booleans(), "pages__lt": st.integers(0, 1300)},
    "composite-pk-reverse-fk": {
        "number__gte": st.integers(1, 3),
        "released__isnull": st.booleans(),
    },
    "generic-author": {"body__startswith": st.sampled_from(["on ", "on author-1", "x"])},
    "generic-book": {"body__startswith": st.sampled_from(["on ", "on book-1", "x"])},
}
COMMENT_TEXT = "created_at" if VENDOR == "oracle" else "body"  # Oracle does not order by an NCLOB
_CHAIN_ORDERINGS: dict[str, list[str]] = {
    "reverse-fk": ["title", "-pages", "price"],
    "forward-m2m": ["-name", "name"],
    "reverse-m2m": ["-title", "pages"],
    "composite-pk-reverse-fk": ["-number", "isbn", "-released"],
    "generic-author": ["-created_at", COMMENT_TEXT],
    "generic-book": ["-created_at", COMMENT_TEXT],
}


# The related model of each subject (what `chain_of` filters and orders).
CHAIN_MODELS: dict[str, Any] = {
    "reverse-fk": Book,
    "forward-m2m": Tag,
    "reverse-m2m": Book,
    "composite-pk-reverse-fk": "catalog.BookEdition",
    "generic-author": "catalog.Comment",
    "generic-book": "catalog.Comment",
}


def chain_model_queryset(subject: str) -> Any:
    """`<related model>.objects.all()` of a subject (no I/O)."""
    from django.apps import apps

    model = CHAIN_MODELS[subject]
    model = apps.get_model(model) if isinstance(model, str) else model
    return model._default_manager.all()


@dataclass(frozen=True)
class RelatedChainSpec:
    subject: str
    filters: tuple[tuple[str, Any], ...]
    order_by: tuple[str, ...]
    window: tuple[int, int] | None


@st.composite
def related_chain_specs(draw: st.DrawFn) -> RelatedChainSpec:
    subject = draw(st.sampled_from(sorted(_CHAIN_FILTERS)))
    filters = _CHAIN_FILTERS[subject]
    names = draw(st.lists(st.sampled_from(sorted(filters)), max_size=2, unique=True))
    start = draw(st.integers(0, 3))
    return RelatedChainSpec(
        subject=subject,
        filters=tuple((name, draw(filters[name])) for name in names),
        order_by=tuple(
            draw(st.lists(st.sampled_from(_CHAIN_ORDERINGS[subject]), max_size=2, unique=True))
        ),
        window=draw(st.none() | st.just((start, start + draw(st.integers(0, 4))))),
    )


def chain_of(spec: RelatedChainSpec) -> Callable[[Any], Any]:
    """The chain a spec applies to a manager (or a QuerySet, or `aq()` of either)."""

    def chain(source: Any) -> Any:
        qs = source.filter(**dict(spec.filters)).order_by(*spec.order_by, "pk")
        return qs if spec.window is None else qs[spec.window[0] : spec.window[1]]

    return chain


def isolated_cache_states(
    precache: Callable[..., None], *, fail: bool = False
) -> tuple[dict[str, set[Any]], dict[str, set[Any]]]:
    """With `author` cached on "default" (by `precache`), the cache keys inside an
    `isolated_content_type_cache()` block and after it (the block raises when `fail`)."""

    def keys() -> dict[str, set[Any]]:
        return {alias: set(entries) for alias, entries in _content_type_manager()._cache.items()}

    manager = _content_type_manager()
    saved = {alias: dict(entries) for alias, entries in manager._cache.items()}
    manager.clear_cache()
    try:
        precache("default", "author")
        inside: dict[str, set[Any]] = {}
        try:
            with isolated_content_type_cache():
                inside = keys()
                if fail:
                    raise LookupError("the block fails")
        except LookupError:
            pass
        return inside, keys()
    finally:
        manager._cache.clear()
        manager._cache.update(saved)
