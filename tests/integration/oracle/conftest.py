from __future__ import annotations

from collections.abc import Iterator

import pytest

from harness.settings import VENDOR
from tests.support.oracle_live import create_table, drop_table


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "integration/oracle" in item.path.as_posix() and VENDOR != "oracle":
            item.add_marker(
                pytest.mark.skip(reason="needs ASYNCOPATION_DB=oracle (make test-oracle)")
            )


@pytest.fixture
def table(django_db_blocker: pytest.FixtureRequest) -> Iterator[None]:
    """An empty table with a column of each kind, in the schema of the user."""
    with django_db_blocker.unblock():  # ty: ignore[missing-attribute]
        create_table()
        yield
        drop_table()
