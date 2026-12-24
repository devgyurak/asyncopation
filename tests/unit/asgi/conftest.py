"""Fixtures of the ASGI handler tests."""

from collections.abc import Iterator
from typing import Any

import pytest

from tests.support.asgi.run import forget_the_handler


@pytest.fixture(autouse=True)
def django_sqlite(django_db_blocker: Any) -> Iterator[None]:
    """A view of these tests may open an in-memory SQLite connection of Django's."""
    with django_db_blocker.unblock():
        yield


@pytest.fixture(autouse=True)
def no_handler_afterwards() -> Iterator[None]:
    """A handler listens to Django's connections for the life of the process: not in other tests."""
    yield
    forget_the_handler()
