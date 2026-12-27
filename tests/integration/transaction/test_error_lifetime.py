"""A dropped database error frees the caller's frames at once: no reference cycle keeps them until
the cyclic GC runs (ADR-0003 Decision 4). Live, because the translation is the drivers'."""

import pytest
from django.db import DatabaseError, IntegrityError, OperationalError

from harness.settings import VENDOR
from tests.support.drivers import POSTGRES_ONLY
from tests.support.error_lifetime import error_lifetime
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
        pytest.param(
            "stream-close-after-a-body-error", Exception, id="stream-close-after-a-body-error"
        ),
        pytest.param("atomic", DatabaseError, id="atomic"),
        pytest.param("nested-atomic", IntegrityError, id="nested-atomic"),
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


@pytest.mark.parametrize(
    "scenario", ["stream-read", "stream-close", "killed-statement", "killed-commit"]
)
async def test_the_error_of_a_lost_connection_frees_the_caller_s_frames(table, scenario):
    # given: python-oracledb has no class of its own for it, so with Django it is the general one there
    lost = {"oracle": DatabaseError}.get(VENDOR, OperationalError)
    # when
    lifetime = await error_lifetime(scenario, table)
    # then
    assert lifetime.error_type is lost
    assert lifetime.gc_off is True
    assert lifetime.outlived is False
