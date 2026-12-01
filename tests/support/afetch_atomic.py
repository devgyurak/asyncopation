"""`afetch()` inside an `async_atomic` block (ADR-0010 Decision 8, ADR-0001): its statements run on
the block's pinned connection, so they see the block's uncommitted writes, and an `afetch()` from a
`gather` child of the block's task raises `ConcurrentQueryError`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from harness.catalog.models import Author, AuthorProfile, Book
from tests.support.executors.ops import in_gather_child, raised_by
from tests.support.seeded import in_sync
from tests.support.transaction.live_sql import ScenarioError, current


@dataclass(frozen=True)
class InsideBlock:
    bio_seen_inside: str | None  # the profile `afetch()` loaded inside the block
    block_error: BaseException | None
    profiles_after: int  # the author's committed profiles once the block rolled back


def _profileless_author_pk() -> int:
    return (
        Author.objects.filter(profile__isnull=True).order_by("pk").values_list("pk", flat=True)[0]
    )


def _profiles_of(pk: int) -> int:
    return AuthorProfile.objects.filter(author_id=pk).count()


async def afetch_sees_the_block_s_own_write() -> InsideBlock:
    """Inside a block: a raw insert of a profile for an author without one, then
    ``afetch(author, "profile")`` (another connection would not see the row); the block then
    fails, so nothing stays committed."""
    from asyncopation import AFETCH_ONE, afetch, async_atomic

    pk = await in_sync(_profileless_author_pk)
    table = AuthorProfile._meta.db_table
    seen: dict[str, Any] = {"bio": None}

    async def run() -> None:
        async with async_atomic():
            await current().execute(
                f"INSERT INTO {table} (author_id, bio, website) VALUES (%s, %s, %s)",
                (pk, "written inside the block", ""),
            )
            author = await Author.aobjects.aget(pk=pk)
            profile = await afetch(author, "profile", mode=AFETCH_ONE)
            seen["bio"] = profile.bio
            raise ScenarioError("roll the write back")

    block_error = await raised_by(run())
    return InsideBlock(seen["bio"], block_error, await in_sync(lambda: _profiles_of(pk)))


async def afetch_in_a_gather_child_of_the_block() -> BaseException | None:
    """Inside a block, a ``gather`` child of the block's task calls ``afetch()``: what it raised."""
    from asyncopation import afetch, async_atomic

    seen: dict[str, Any] = {"child_error": None}

    async def run() -> None:
        async with async_atomic():
            books = await Book.aobjects.order_by("pk")[:3].alist()
            seen["child_error"] = await raised_by(in_gather_child(afetch(books[0], "author")))

    await raised_by(run())
    return seen["child_error"]
