"""Errors of python-oracledb become Django's, and which of them mean a lost connection (ADR-0003 Decision 4)."""

import pytest
from django.db import DatabaseError, Error, IntegrityError, InterfaceError, OperationalError

from asyncopation.drivers.oracle.errors import (
    django_error,
    ended_the_transaction,
    is_disconnect,
    raise_translated,
)
from tests.support.oracle_fakes import client_error, held_by_an_error, oracle_error

PARENT_MISSING = (
    "transaction rolled back\nORA-02291: integrity constraint violated - parent key not found"
)
DUPLICATE = "transaction rolled back\nORA-00001: unique constraint violated"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(oracle_error(1), IntegrityError, id="unique"),
        pytest.param(oracle_error(1400), IntegrityError, id="not null"),
        pytest.param(oracle_error(2291), IntegrityError, id="foreign key"),
        pytest.param(oracle_error(2091, PARENT_MISSING), IntegrityError, id="deferred foreign key"),
        pytest.param(oracle_error(2091, DUPLICATE), IntegrityError, id="deferred unique"),
        pytest.param(oracle_error(2091), DatabaseError, id="rolled back for another reason"),
        pytest.param(oracle_error(942), DatabaseError, id="no table"),
        pytest.param(oracle_error(3113), DatabaseError, id="connection lost"),
        pytest.param(client_error("DPY-1001"), InterfaceError, id="connection closed"),
    ],
)
def test_an_error_has_the_class_django_gives_it(error, expected):
    # when
    result = django_error(error)
    # then
    assert type(result) is expected
    assert getattr(result, "args", None) == error.args


def test_an_error_of_python_passes_unchanged():
    # when
    result = django_error(ValueError("x"))
    # then
    assert result is None


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(oracle_error(3113), True, id="end of file"),
        pytest.param(oracle_error(28), True, id="session killed"),
        pytest.param(client_error("DPY-1001"), True, id="closed"),
        pytest.param(client_error("DPY-4011"), True, id="closed by the network"),
        pytest.param(client_error("DPY-4033"), True, id="idle for too long"),
        pytest.param(client_error("DPY-3008"), True, id="ended by the server"),
        pytest.param(oracle_error(1), False, id="unique"),
        pytest.param(oracle_error(1013), False, id="cancelled"),
        pytest.param(ValueError("x"), False, id="python"),
        pytest.param(OperationalError("timed out"), False, id="pool timeout"),
    ],
)
def test_a_lost_connection_is_recognised(error, expected):
    # when
    result = is_disconnect(error)
    # then
    assert result is expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("DPY-4011", True),
        ("DPY-4033", True),
        ("DPY-3008", True),
        ("DPY-1001", True),
        ("DPY-3002", False),
    ],
)
def test_a_lost_connection_is_recognised_by_the_error_that_django_users_see(code, expected):
    # given
    with pytest.raises(Error, match=code) as caught:
        raise_translated(client_error(code))
    # when
    result = is_disconnect(caught.value)
    # then
    assert result is expected


@pytest.mark.parametrize(("number", "expected"), [(2091, True), (1555, False)])
def test_only_ora_02091_says_that_the_transaction_is_over(number, expected):
    # when
    result = ended_the_transaction(oracle_error(number))
    # then
    assert result is expected


@pytest.mark.parametrize(
    "call",
    [
        "fetch_all",
        "execute",
        "execute_many",
        "an error of a converter",
        "commit",
        "stream",
        "acquire",
        "open",
    ],
)
async def test_an_error_keeps_nothing_alive(call):
    # when
    alive = await held_by_an_error(call)
    # then
    assert alive == []
