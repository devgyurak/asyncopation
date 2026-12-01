"""Fakes for the unit test of ``tests.support.engine.mti_writes.tables_created`` (no database):
``create`` / ``drop`` callables that record their calls and may raise, and a runner that reports
what the context manager let through. Every function only observes; the tests assert."""

from __future__ import annotations

from dataclasses import dataclass, field

from tests.support.engine.mti_writes import tables_created


class CreateFailed(Exception):
    pass


class DropFailed(Exception):
    pass


class BlockFailed(Exception):
    pass


@dataclass
class FakeTables:
    """``create`` raises ``CreateFailed`` when ``create_fails``; ``drop`` raises ``DropFailed``
    when ``drop_fails``. ``calls`` records ``"create"``, ``"drop"`` and ``"block"`` in order."""

    create_fails: bool = False
    drop_fails: bool = False
    calls: list[str] = field(default_factory=list)

    def create(self) -> None:
        self.calls.append("create")
        if self.create_fails:
            raise CreateFailed("create")

    def drop(self) -> None:
        self.calls.append("drop")
        if self.drop_fails:
            raise DropFailed("drop")


@dataclass(frozen=True)
class TablesOutcome:
    calls: list[str]
    error: type[BaseException] | None
    """The type of what left the ``with`` block."""
    notes: list[str]
    """The notes on that error."""


def run_tables_created(
    *, create_fails: bool = False, drop_fails: bool = False, block_fails: bool = False
) -> TablesOutcome:
    """``with tables_created(fake.create, fake.drop): <block>``; the block raises ``BlockFailed``
    when ``block_fails``."""
    fake = FakeTables(create_fails, drop_fails)
    try:
        with tables_created(fake.create, fake.drop):
            fake.calls.append("block")
            if block_fails:
                raise BlockFailed("block")
    except Exception as exc:
        return TablesOutcome(fake.calls, type(exc), list(getattr(exc, "__notes__", [])))
    return TablesOutcome(fake.calls, None, [])
