"""`afetch()` of a generic foreign key on the live database with a cold ContentType cache, under the
tripwires on Django's synchronous connect paths (ADR-0010 Validation)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from asyncopation import afetch, aq
from tests.support.afetch_differential import six_comments
from tests.support.connect_counter import count_sync_connection_attempts
from tests.support.content_types import isolated_content_type_cache


@dataclass(frozen=True)
class ColdRead:
    sync_connects: int
    plain_read_is_the_target: bool
    cached_models: set[Any]
    row_modes: set[str]


async def cold_target_read(mode: Any) -> ColdRead:
    """`afetch(comment, "target", mode=...)` after `ContentType.objects.clear_cache()`, then the
    plain read of the same relation, both under the tripwires."""
    from django.contrib.contenttypes.models import ContentType

    comments = await aq(six_comments()()).alist()
    with isolated_content_type_cache():
        ContentType.objects.clear_cache()
        with count_sync_connection_attempts() as attempts:
            target = await afetch(comments[0], "target", mode=mode)
            again = comments[0].target
        rows = ContentType.objects._cache[target._state.db]  # ty: ignore[missing-attribute] - missing from django-types
        return ColdRead(
            attempts.count,
            again is target,
            {key for key in rows if isinstance(key, tuple)},
            {type(row._state.fetch_mode).__name__ for row in rows.values()},
        )
