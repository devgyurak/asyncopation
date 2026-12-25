"""Layer 5 - async fetch modes: ``afetch()``, the ``AsyncFetch`` descriptor and ``AFETCH_ONE`` /
``AFETCH_PEERS`` (ADR-0010; #15), ``aprefetch_related_objects()`` (``related``, #131), with one sans-I/O core module per fetcher kind (``forward``,
``reverse``, ``generic``, ``field``).

The default mode ``FETCH_RAISE_PEERS`` lives in ``asyncopation._django.fetch_modes``, because
``engine`` and ``query`` apply it too.
"""

from asyncopation.fetch.api import AFETCH_ONE, AFETCH_PEERS, AsyncFetch, afetch
from asyncopation.fetch.related import aprefetch_related_objects

__all__ = [
    "AFETCH_ONE",
    "AFETCH_PEERS",
    "AsyncFetch",
    "afetch",
    "aprefetch_related_objects",
]
