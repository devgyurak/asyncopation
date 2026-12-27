"""The thread that tells Oracle's listener the number of sessions, and who starts it."""

import pytest

from bench.run import listener
from harness.oracle_listener import informed_listener
from tests.support.oracle_listener_fakes import (
    PASSWORD,
    administrator,
    listener_threads,
    results_when_the_listener_fails,
    statements_that_create_the_database,
)


@pytest.mark.parametrize(("service", "root"), [("FREEPDB1", "FREE"), ("XEPDB1", "XE")])
def test_the_root_container_tells_the_listener(service, root):
    # when
    with administrator(service) as server, informed_listener():
        told = list(server.statements)
    # then
    assert server.logins == [{"user": "system", "password": PASSWORD, "dsn": f"db:1521/{root}"}]
    assert set(told) == {"ALTER SYSTEM REGISTER"}


@pytest.mark.parametrize("behaviour", [{"refuse": 1}, {"broken": 1}])
def test_it_connects_again_after_an_error(behaviour):
    # when: the connect fails, or a statement on an open connection
    with administrator(**behaviour) as server, informed_listener():
        told = len(server.statements)
    # then
    assert len(server.logins) == 2
    assert told >= 1


def test_it_ends_with_its_block():
    # when
    with administrator() as server, informed_listener():
        during = listener_threads()
    # then
    assert during == ["informed-listener"]
    assert (listener_threads(), server.closed) == ([], 1)


def test_an_error_of_the_block_is_not_hidden_by_the_close():
    # when
    with (
        administrator(close_fails=True) as server,
        pytest.raises(LookupError, match="of the block"),
        informed_listener(),
    ):
        raise LookupError("of the block")
    # then
    assert (listener_threads(), server.closed) == ([], 1)


def test_a_listener_that_is_never_told_raises():
    # when
    with (
        administrator(refuse=1000),
        pytest.raises(RuntimeError, match="not told") as raised,
        informed_listener(within=2),
    ):
        pass
    # then
    assert isinstance(raised.value.__cause__, ConnectionError)
    assert listener_threads() == []


def test_a_listener_that_is_not_told_any_more_raises_at_the_end():
    # when
    with (
        administrator() as server,
        pytest.raises(RuntimeError, match="not told"),
        informed_listener(),
    ):
        server.end()
    # then
    assert listener_threads() == []


@pytest.mark.parametrize("vendor", ["postgresql", "mysql", "mariadb"])
def test_only_oracle_needs_an_informed_listener(vendor):
    # when
    with administrator() as server, listener(vendor):
        threads = listener_threads()
    # then
    assert (threads, server.logins) == ([], [])


def test_the_benchmark_on_oracle_informs_the_listener():
    # when
    with administrator() as server, listener("oracle"):
        threads = listener_threads()
    # then
    assert threads == ["informed-listener"]
    assert len(server.statements) >= 1


def test_a_listener_that_fails_at_the_end_keeps_the_results(tmp_path):
    # when
    error, results = results_when_the_listener_fails(tmp_path)
    # then
    assert str(error) == "the listener is not told"
    assert results == [["a row"]]


@pytest.mark.parametrize(
    ("vendor", "statements"),
    [
        ("postgresql", ["CREATE DATABASE <bench>"]),
        ("mysql", ["CREATE DATABASE <bench>"]),
        ("oracle", []),
    ],
)
def test_no_database_is_created_on_oracle(vendor, statements):
    # when
    executed = statements_that_create_the_database(vendor)
    # then
    assert executed == statements
