"""The fixtures of docs/guide/testing.md, for pytest-asyncio and for anyio, and tests with them. pytest runs this module
in a process of its own (``runs.py``)."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator

import pytest

import asyncopation
from asyncopation.testing import rolled_back
from tests.support.rollback.sample_cases import add, names

ANYIO = "ROLLBACK_WITH_ANYIO" in os.environ


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup: None) -> None:
    asyncopation.configure()


async def _rollback(db: None) -> AsyncIterator[None]:
    async with rolled_back():
        yield


async def _tag(rollback: None) -> None:
    await add("fixture")


if ANYIO:
    pytestmark = pytest.mark.anyio
    rollback = pytest.fixture(name="rollback")(_rollback)
    tag = pytest.fixture(name="tag")(_tag)

    @pytest.fixture
    def anyio_backend() -> str:
        return "asyncio"

else:
    import pytest_asyncio

    pytestmark = pytest.mark.asyncio
    rollback = pytest_asyncio.fixture(name="rollback")(_rollback)
    tag = pytest_asyncio.fixture(name="tag")(_tag)


async def test_sees_what_the_fixture_wrote(rollback: None, tag: None) -> None:
    assert await names() == ["fixture"]
    await asyncio.gather(*(add(f"g{number}") for number in range(3)))
    assert len(await names()) == 4


async def test_starts_without_the_rows_of_another_test(rollback: None) -> None:
    assert await names() == []
    await add("own")
