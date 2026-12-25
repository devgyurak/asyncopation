"""A database router that records and scripts what it answers (settings override in the engine tests)."""

from __future__ import annotations

from typing import Any, ClassVar

PATH = "tests.support.engine.routers.ScriptedRouter"


class ScriptedRouter:
    """Answers `db_for_read` (and `db_for_write`) from `answers` in order (the last answer repeats) and counts the asks."""

    reads: ClassVar[list[str]] = []
    answers: ClassVar[list[str]] = ["default"]

    def db_for_read(self, model: Any, **hints: Any) -> str:
        ScriptedRouter.reads.append(model._meta.label)
        index = min(len(ScriptedRouter.reads), len(ScriptedRouter.answers)) - 1
        return ScriptedRouter.answers[index]

    def db_for_write(self, model: Any, **hints: Any) -> str:
        """`select_for_update()` marks a QuerySet `_for_write`: its `db` asks for a write alias."""
        return self.db_for_read(model, **hints)


def script(answers: list[str]) -> None:
    ScriptedRouter.reads = []
    ScriptedRouter.answers = answers


SPLIT_PATH = "tests.support.engine.routers.SplitRouter"


class SplitRouter:
    """Reads go to ``replica``, writes to ``primary`` (the aliases need not exist: ``QuerySet.db``
    only asks the router)."""

    def db_for_read(self, model: Any, **hints: Any) -> str:
        return "replica"

    def db_for_write(self, model: Any, **hints: Any) -> str:
        return "primary"


WRITE_TO_OTHER_PATH = "tests.support.engine.routers.WriteToOtherRouter"


class WriteToOtherRouter:
    """Reads go to ``default``, writes to ``other`` (both have a recording driver)."""

    def db_for_read(self, model: Any, **hints: Any) -> str:
        return "default"

    def db_for_write(self, model: Any, **hints: Any) -> str:
        return "other"


WRITE_BY_INSTANCE_PATH = "tests.support.engine.routers.WriteByInstanceRouter"


class WriteByInstanceRouter:
    """Writes of an instance named ``"other"`` go to ``other``."""

    def db_for_read(self, model: Any, **hints: Any) -> str:
        return "default"

    def db_for_write(self, model: Any, **hints: Any) -> str:
        return "other" if getattr(hints.get("instance"), "name", None) == "other" else "default"


RELATING_PATH = "tests.support.engine.routers.RelatingRouter"


class RelatingRouter(WriteByInstanceRouter):
    """The same, and objects of different databases may be related."""

    def allow_relation(self, first: Any, second: Any, **hints: Any) -> bool:
        return True


RAISING_WRITE_PATH = "tests.support.engine.routers.RaisingWriteRouter"


class RaisingWriteRouter:
    """``db_for_write`` raises: shows whether a write alias was asked for."""

    def db_for_read(self, model: Any, **hints: Any) -> None:
        return None

    def db_for_write(self, model: Any, **hints: Any) -> str:
        raise LookupError("the write router was asked")
