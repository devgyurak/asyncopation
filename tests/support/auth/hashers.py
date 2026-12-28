"""Password hashers that cost nothing and note where they ran."""

from __future__ import annotations

import asyncio
from typing import Any

from django.contrib.auth.hashers import PBKDF2PasswordHasher

HASHES: list[str] = []


def _where() -> str:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return "thread"
    return "event loop"


class Cheap(PBKDF2PasswordHasher):
    iterations = 2

    def encode(self, password: str, salt: str, iterations: int | None = None) -> Any:
        HASHES.append(_where())
        if password.startswith("explode") and iterations is None:  # a new hash, not a check
            raise ArithmeticError("the hasher failed")
        return super().encode(password, salt, iterations)


def outdated(password: str) -> str:
    """A hash of fewer iterations than ``Cheap`` makes today."""
    return PBKDF2PasswordHasher().encode(password, "s" * 22, 1)
