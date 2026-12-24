"""Fixtures of the ASGI handler tests."""

from collections.abc import Iterator
from typing import Any

import pytest


@pytest.fixture(autouse=True)
def django_sqlite(django_db_blocker: Any) -> Iterator[None]:
    """A view of these tests may open an in-memory SQLite connection of Django's."""
    with django_db_blocker.unblock():
        yield
