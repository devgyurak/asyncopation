"""A dropped database error frees the caller's frames at once: no reference cycle keeps them until
the cyclic GC runs (ADR-0003 Decision 4). Live, because the translation is the drivers'."""

import pytest
from django.db import DatabaseError, IntegrityError, OperationalError

from tests.support.drivers import POSTGRES_ONLY
from tests.support.error_lifetime import error_lifetime
from tests.support.live_backend import LOST_CONNECTION
from tests.support.transaction.live_sql import ScenarioError


@pytest.mark.parametrize(
    ("scenario", "error_type"),
    [
        pytest.param("fetch", DatabaseError, id="fetch"),
        pytest.param("execute", IntegrityError, id="execute"),
        pytest.param("execute-many", IntegrityError, id="execute-many"),
        pytest.param("unencodable-parameter", UnicodeEncodeError, id="unencodable-parameter"),
        pytest.param("evaluate", DatabaseError, id="evaluate"),
        pytest.param("stream-statement", DatabaseError, id="stream-statement"),
        pytest.param("stream-body", ScenarioError, id="stream-body"),
        pytest.param("stream-read", LOST_CONNECTION, id="stream-read"),
        pytest.param("stream-close", LOST_CONNECTION, id="stream-close"),
        pytest.param(
            "stream-close-after-a-body-error", Exception, id="stream-close-after-a-body-error"
        ),
        pytest.param("atomic", DatabaseError, id="atomic"),
        pytest.param("nested-atomic", IntegrityError, id="nested-atomic"),
        pytest.param("killed-statement", LOST_CONNECTION, id="killed-statement"),
        pytest.param("killed-commit", LOST_CONNECTION, id="killed-commit"),
        pytest.param("open", OperationalError, id="open"),
        pytest.param(
            "open-several-attempts",
            OperationalError,
            id="open-several-attempts",
            marks=POSTGRES_ONLY,
        ),
        pytest.param("borrow-timeout", OperationalError, id="borrow-timeout"),
        pytest.param(
            "borrow-while-the-pool-closes",
            OperationalError,
            id="borrow-while-the-pool-closes",
            marks=POSTGRES_ONLY,
        ),
        pytest.param(
            "borrow-timeout-while-handling", OperationalError, id="borrow-timeout-while-handling"
        ),
    ],
)
async def test_a_dropped_database_error_frees_the_caller_s_frames(table, scenario, error_type):
    # when
    lifetime = await error_lifetime(scenario, table)
    # then
    assert issubclass(lifetime.error_type, error_type)
    assert lifetime.gc_off is True
    assert lifetime.outlived is False
