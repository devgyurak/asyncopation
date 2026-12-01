"""``afetch()``, the ``AsyncFetch`` descriptor and ``AFETCH_ONE`` / ``AFETCH_PEERS`` (ADR-0010
Decision 2).

``await afetch(obj, name)`` returns, or raises, what ``obj.<name>`` does under Django's
``FETCH_PEERS`` (``AFETCH_PEERS``, the default) or ``FETCH_ONE`` (``AFETCH_ONE``), and leaves the
relation cached (or the deferred field loaded) so plain attribute access works afterwards. The
ported ``__get__`` runs in three parts: its pure checks (a cached relation, a null key, an object
cached on an MTI ancestor, an unsaved parent; a loaded field, the MTI parent chain) answer without
a core; the load follows ``FetchPeers.fetch``'s dispatch (more than one live peer: the many-path
over the peers, else the one-path, where an MTI parent link builds the parent from the child's
columns without a query) on ``run_scopeless_core``; then the cache is read as Django reads it after
``fetch()``. Where Django reads a deferred attname on the way (a relation's key, the parent chain's
link), it loads it first through the instance's mode: here the pure parts return ``LoadAttname``,
the field is loaded with the call's mode, and ``__get__`` runs again from its start (Decision 2's
nested loads); after the requester's own key load whose write-back ran, the relation cache entry
that write-back left is taken off the instance, as Django's single pass never sees it, and put back
when the call ends with an exception while the relation is uncached and the key unchanged. Every
model instance the load creates is ``FETCH_RAISE_PEERS`` (Decision 3).
"""

# Ported from django/db/models/fetch_modes.py::FetchPeers.fetch @ 6.1.3
# Changes: the dispatch only (`_load`): `AFETCH_PEERS` follows it whatever the instance's own mode;
# the fetchers are our cores, not `fetcher.fetch_one` / `fetch_many`.

from __future__ import annotations

from enum import Enum
from types import MethodType
from typing import Any

from asyncopation._django import deferred, fetch, prefetch
from asyncopation._django.fetch import Kind, LoadAttname
from asyncopation.engine.runner import run_scopeless_core
from asyncopation.fetch import field, forward, reverse

__all__ = ["AFETCH_ONE", "AFETCH_PEERS", "AFetchMode", "AsyncFetch", "afetch"]


class AFetchMode(Enum):
    """How ``afetch()`` loads: our own constants, never set on a QuerySet or an instance."""

    ONE = "AFETCH_ONE"
    PEERS = "AFETCH_PEERS"

    def __repr__(self) -> str:
        return self.value


AFETCH_ONE = AFetchMode.ONE
AFETCH_PEERS = AFetchMode.PEERS

_BEFORE_FETCH = {
    Kind.FORWARD: fetch.forward_before_fetch,
    Kind.REVERSE: fetch.reverse_before_fetch,
    Kind.FIELD: deferred.field_before_fetch,
}
_AFTER_FETCH = {
    Kind.FORWARD: fetch.forward_after_fetch,
    Kind.REVERSE: fetch.reverse_after_fetch,
    Kind.FIELD: deferred.field_after_fetch,
}
_CORES = {Kind.FORWARD: forward, Kind.REVERSE: reverse, Kind.FIELD: field}


async def afetch(instance: Any, name: str, /, *, mode: AFetchMode = AFETCH_PEERS) -> Any:
    """Load the relation or deferred field ``name`` of ``instance`` and return it (ADR-0010
    Decision 2).

    ``AFETCH_PEERS`` loads it for every live peer of ``instance`` that misses it, in one query;
    ``AFETCH_ONE`` for ``instance`` only. A relation or field that is already loaded costs no query.
    """
    fetcher = fetch.resolve(instance, name)
    if not isinstance(mode, AFetchMode):
        raise TypeError(f"afetch() mode must be AFETCH_ONE or AFETCH_PEERS, not {mode!r}")
    value, _wrote_back = await _afetch(fetcher, instance, mode, name)
    return value


async def _afetch(
    fetcher: fetch.Fetcher, instance: Any, mode: AFetchMode, asked: str
) -> tuple[Any, bool]:
    """``afetch``'s loop: the value, and whether its last pass ran a field one-path's write-back
    (``refresh_from_db``'s, which may copy relation caches onto ``instance``). ``asked`` is the
    relation or field the caller asked for, which a nested refusal names."""
    # The entry the requester's own key write-back left, taken off the instance (Decision 2), and
    # the key it belongs to.
    held: list[Any] = [fetch.UNCACHED, None]
    try:
        return await _passes(fetcher, instance, mode, asked, held)
    except BaseException:
        fetch.restore_copy(fetcher, instance, *held)  # then re-raised: never swallowed
        raise


async def _passes(
    fetcher: fetch.Fetcher, instance: Any, mode: AFetchMode, asked: str, held: list[Any]
) -> tuple[Any, bool]:
    """The passes of ``_afetch``; ``held`` receives the entry :func:`fetch.detach_copy` took and its
    key, for the restore on an error exit."""
    # Whether the last await ran a field one-path's write-back on `instance` (a parent chain's link
    # load included, which the next pass answers without a load).
    wrote_back = False
    while True:
        rel_obj = _BEFORE_FETCH[fetcher.kind](fetcher, instance)
        if isinstance(rel_obj, LoadAttname):
            nested_wrote_back = await _load_attname(rel_obj, mode, asked)
            wrote_back = nested_wrote_back and rel_obj.instance is instance
            if fetcher.kind is Kind.FORWARD and wrote_back:
                # Nothing awaited since the write-back: exactly the entry it left (or none).
                held[:] = fetch.detach_copy(fetcher, instance)
            continue
        if rel_obj is not fetch.FETCH:
            return rel_obj, wrote_back
        key = fetcher.key(instance)
        assigned = await _load(fetcher, instance, mode)
        if isinstance(assigned, LoadAttname):
            await _load_attname(assigned, mode, asked)
            wrote_back = False  # a peer's key, or the reverse one-path's: no copy on `instance`
            continue
        wrote_back = fetcher.kind is Kind.FIELD and assigned is True
        if fetcher.key(instance) == key and assigned is not False:
            return _AFTER_FETCH[fetcher.kind](fetcher, instance), wrote_back
        # Another task changed the key, or cached the relation, while the load was awaited
        # (ADR-0010 Decision 8): the one-path left the instance as it was, or the many-path left it
        # uncached. `__get__` runs again with the same mode, as a later `obj.<name>` would: its
        # pre-checks answer a relation cached meanwhile (null check included) without a query, and
        # only a changed key loads again. So it repeats a load only after another task changed the
        # key during an await.


async def _load_attname(load: LoadAttname, mode: AFetchMode, name: str) -> bool:
    """Decision 2's nested load: the deferred attname Django's ``__get__`` reads (and so loads
    through the instance's mode) is loaded with the call's ``mode`` first. It returns only with the
    attname loaded (or raises), and nothing is awaited between its return and the caller's next
    ``__get__`` pass, which therefore reads it loaded (from its start, but for the entry a
    requester's key write-back left: see ``_afetch``). ``name`` (the relation or field asked for)
    names a refusal of an attname whose descriptor is no ``DeferredAttribute``. Whether the field
    one-path's write-back ran."""
    fetch.refuse_nested_target(load, name)
    nested = fetch.resolve(load.instance, load.attname)
    _value, wrote_back = await _afetch(nested, load.instance, mode, name)
    return wrote_back


async def _load(
    fetcher: fetch.Fetcher, instance: Any, mode: AFetchMode
) -> bool | LoadAttname | None:
    """``fetch_mode.fetch(fetcher, instance)`` of ``FETCH_PEERS`` / ``FETCH_ONE``: whether the
    one-path assigned (None after the many-path, whose result Django's ``__get__`` reads as it is
    after ``fetch()``), or the :class:`LoadAttname` Django's fetcher would run before its query."""
    cores = _CORES[fetcher.kind]
    instances = fetch.live_peers(instance) if mode is AFETCH_PEERS else []
    if fetcher.kind is Kind.FIELD:
        fetch.refuse_image_field(fetcher.descriptor)  # on both paths, before any request
        if len(instances) > 1:
            await run_scopeless_core(field.fetch_many_core(fetcher, instances))
            return None
        return await run_scopeless_core(field.fetch_one_core(fetcher, instance))
    if len(instances) > 1:
        missing = fetch.missing_instances(fetcher, instances)
        if (load := _prefetch_key_load(fetcher, missing)) is not None:
            return load
        await run_scopeless_core(cores.fetch_many_core(fetcher, missing))
        return None
    if fetcher.kind is Kind.REVERSE and (load := fetch.key_load(fetcher, instance)) is not None:
        return load  # `fetch_one` reads the parent's target value before its query
    if fetcher.kind is Kind.FORWARD:
        rel_obj = fetch.parent_from_columns(fetcher, instance)
        if rel_obj is not None:  # an MTI parent built from the child's columns: no query
            return fetch.forward_fetch_one_assign(fetcher, instance, fetcher.key(instance), rel_obj)
    return await run_scopeless_core(cores.fetch_one_core(fetcher, instance))


def _prefetch_key_load(fetcher: fetch.Fetcher, missing: list[Any]) -> LoadAttname | None:
    """The first nested load the many-path's prefetch would run: ``prefetch_related_objects``
    prepares the missing instances (``_prefetched_objects_cache = {}``), filters them with
    ``is_fetched`` again and ``get_prefetch_querysets`` reads their keys in order; the first deferred
    one loads it through that instance's mode (then a vanished row raises its ``DoesNotExist``)."""
    if not missing or not prefetch.prepare_objects(missing):
        return None  # the core's prefetch quits too
    is_fetched = fetcher.is_cached
    for obj in missing:
        if not is_fetched(obj) and (load := fetch.key_load(fetcher, obj)) is not None:
            return load
    return None


class AsyncFetch:
    """``afetch = AsyncFetch()`` on a model: ``await instance.afetch(name, *, mode=AFETCH_PEERS)``.

    A non-data descriptor; ``AsyncFetch.attach(Model)`` adds it to a model that cannot declare it.
    """

    __slots__ = ()

    def __get__(self, instance: Any, owner: type | None = None) -> Any:
        if instance is None:
            return self
        return MethodType(afetch, instance)

    @classmethod
    def attach(cls, model: type, name: str = "afetch") -> None:
        """Add the descriptor to a model that cannot declare it (``auth.User``, ``ContentType``)."""
        setattr(model, name, cls())
