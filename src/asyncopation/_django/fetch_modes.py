"""``FETCH_RAISE_PEERS``: the fetch mode ``aq()`` and ``aobjects`` apply (ADR-0010 Decision 1).

Django's ``FETCH_RAISE`` builds no peers list (``track_peers = False``), so an ``afetch()`` of an
instance it loaded could not batch its peers. ``FetchRaisePeers`` raises exactly like
``FETCH_RAISE`` on attribute access (no query, nothing cached) but tracks peers like
``FETCH_PEERS``: Django's ``ModelIterable``, ``RelatedPopulator``, the fetchers and the related
managers build and carry the peers lists unchanged.

The singleton pickles as a reference to this module's global ``FETCH_RAISE_PEERS`` (as Django's
modes pickle by name), so the module path and the name are part of the pickle format of every
instance ``aobjects`` loads and must stay stable.
"""

from __future__ import annotations

from typing import Any

from django.core.exceptions import FieldFetchBlocked  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.fetch_modes import FetchRaise  # ty: ignore[import-not-found] - missing from django-types
from django.db.models.fields.related_descriptors import ReverseOneToOneDescriptor
from django.db.models.query_utils import DeferredAttribute

__all__ = ["FETCH_RAISE_PEERS", "FetchRaisePeers", "attribute_name", "is_raising"]


class FetchRaisePeers(FetchRaise):
    """``FETCH_RAISE`` that tracks peers; ``FieldFetchBlocked`` gets a note naming ``afetch()``."""

    __slots__ = ()

    track_peers = True

    def fetch(self, fetcher: Any, instance: Any) -> None:
        try:
            super().fetch(fetcher, instance)
        except FieldFetchBlocked as error:
            # Django's message is kept as it is; only the hint is ours.
            error.add_note(
                f'Load it first with: await afetch(instance, "{attribute_name(fetcher)}")'
            )
            raise

    def __reduce__(self) -> str:
        return "FETCH_RAISE_PEERS"


FETCH_RAISE_PEERS = FetchRaisePeers()


def attribute_name(fetcher: Any) -> str:
    """The attribute whose access reached ``fetcher`` (what ``afetch()`` takes, ADR-0010 Decision 2).

    Django's message names ``fetcher.field.name``, which is the relation for a deferred FK attname
    (``book.author_id``) and the related query name for a reverse one-to-one.
    """
    if isinstance(fetcher, DeferredAttribute):
        return fetcher.field.attname
    if isinstance(fetcher, ReverseOneToOneDescriptor):
        return fetcher.related.accessor_name
    return fetcher.field.name


def is_raising(mode: Any) -> bool:
    """Whether ``mode`` raises on access: Django's ``FETCH_RAISE`` or ``FETCH_RAISE_PEERS``.

    A Manager's fresh QuerySet that already is in such a mode may be shared (ADR-0006 Decision 4,
    ADR-0010 Decision 1), so it is cloned instead of switched in place.
    """
    return isinstance(mode, FetchRaise)
