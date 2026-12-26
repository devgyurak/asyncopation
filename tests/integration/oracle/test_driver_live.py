"""The Oracle driver on a server, against Django's own connection (ADR-0024)."""

import asyncio
import datetime
from decimal import Decimal

import pytest
from django.db import DatabaseError, IntegrityError

from asyncopation._django.oracle_params import BoundVar
from harness.catalog.models import Book
from tests.support.oracle_live import (
    TABLE,
    after_a_killed_session,
    cancelled_computation,
    cancelled_lock_wait,
    cancelled_queries,
    django_sync,
    failed_batch_outside_a_transaction,
    live_driver,
    ours,
    rows_of_both,
)

pytestmark = pytest.mark.usefixtures("table")

ROW = {
    "name": "é가😀",
    "whole": 7,
    "exact": Decimal("12.50"),
    "free": Decimal("0.125"),
    "float_": 0.1,
    "long_": "가" * 5000,
    "json_": '{"a": [1, null]}',
    "data": b"\x00\xff" * 3000,
    "moment": datetime.datetime(2026, 12, 27, 1, 2, 3, 456789),
    "day_": datetime.date(2026, 12, 27),
    "span": datetime.timedelta(days=3, microseconds=5),
}
INSERT = (
    f"INSERT INTO {TABLE} ({', '.join(ROW)}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


def test_the_values_and_their_types_are_those_of_django_but_for_lobs():
    # given: Django reads a LOB as an object that its converters read
    ours(lambda connection: connection.execute(INSERT, list(ROW.values())))
    # when
    expected, found = rows_of_both(
        f"SELECT id, name, whole, exact, free, float_, moment, day_, span, COUNT(*) OVER () FROM {TABLE}",
        None,
    )
    # then
    assert found == expected


def test_lob_columns_are_text_and_bytes():
    # given
    ours(lambda connection: connection.execute(INSERT, list(ROW.values())))
    # when
    rows = ours(
        lambda connection: connection.fetch_all(f"SELECT long_, json_, data FROM {TABLE}", None)
    )
    # then
    assert rows == [(ROW["long_"], ROW["json_"], ROW["data"])]


def test_an_empty_string_is_null():
    # when
    expected, found = rows_of_both("SELECT NVL(%s, %s) FROM DUAL", ["", "null"])
    # then
    assert found == expected


def test_returning_into_gives_rows():
    # given
    async def body(connection):
        key, name = BoundVar(Book._meta.pk), BoundVar(Book._meta.get_field("title"))
        return await connection.execute(
            f"INSERT INTO {TABLE} (name) VALUES (%s) RETURNING id, name INTO %s, %s",
            ["a", key, name],
        )

    # when
    result = ours(body)
    # then
    assert result.rows == django_sync((f"SELECT id, name FROM {TABLE}", None))[0]
    assert (result.rowcount, result.lastrowid) == (1, None)


def test_a_batch_writes_every_row():
    # when
    result = ours(
        lambda connection: connection.execute_many(
            f"INSERT INTO {TABLE} (name) VALUES (%s)", [["a"], ["b"]]
        )
    )
    # then
    assert result.rowcount == 2
    assert django_sync((f"SELECT COUNT(*) FROM {TABLE}", None))[0] == [(2,)]


def test_a_unique_violation_is_an_integrity_error_and_the_transaction_goes_on():
    # given
    async def body(connection):
        await connection.begin()
        await connection.execute(f"INSERT INTO {TABLE} (name) VALUES (%s)", ["a"])
        with pytest.raises(IntegrityError):
            await connection.execute(f"INSERT INTO {TABLE} (name) VALUES (%s)", ["a"])
        await connection.commit()

    # when
    ours(body)
    # then
    assert django_sync((f"SELECT name FROM {TABLE}", None))[0] == [("a",)]


def test_a_deferred_constraint_is_an_integrity_error_at_the_commit():
    # given
    async def body(connection):
        await connection.begin()
        await connection.execute(f"INSERT INTO {TABLE} (parent) VALUES (%s)", [-1])
        with pytest.raises(IntegrityError):
            await connection.commit()
        return await connection.fetch_all(f"SELECT COUNT(*) FROM {TABLE}", None)

    # when / then: the connection goes on
    assert ours(body) == [(0,)]


def test_a_wrong_statement_is_a_database_error():
    # when / then
    with pytest.raises(DatabaseError, match="ORA-00942"):
        ours(lambda connection: connection.fetch_all("SELECT 1 FROM no_such_table", None))


def test_savepoints_and_rollback():
    # given
    async def body(connection):
        await connection.begin()
        await connection.execute(f"INSERT INTO {TABLE} (name) VALUES (%s)", ["kept"])
        await connection.savepoint("s1")
        await connection.execute(f"INSERT INTO {TABLE} (name) VALUES (%s)", ["undone"])
        await connection.rollback_to_savepoint("s1")
        await connection.release_savepoint("s1")
        await connection.commit()
        await connection.begin()
        await connection.execute(f"INSERT INTO {TABLE} (name) VALUES (%s)", ["undone"])
        await connection.rollback()

    # when
    ours(body)
    # then
    assert django_sync((f"SELECT name FROM {TABLE}", None))[0] == [("kept",)]


def test_a_stream_gives_its_rows_in_chunks_beside_other_statements():
    # given
    async def body(connection):
        async with connection.stream(
            "SELECT LEVEL FROM DUAL CONNECT BY LEVEL <= 5", None, 2
        ) as chunks:
            first = await anext(chunks)
            between = await connection.fetch_all("SELECT 1 FROM DUAL", None)
            return first, between, await anext(chunks), await anext(chunks)

    # when
    found = ours(body)
    # then
    assert found == ([(1,), (2,)], [(1,)], [(3,), (4,)], [(5,)])


def test_a_query_without_rows_has_its_columns():
    # when
    result = ours(lambda connection: connection.execute(f"SELECT id, name FROM {TABLE}", None))
    # then
    assert (result.columns, result.rows) == (("ID", "NAME"), [])


def test_a_failed_batch_outside_a_transaction_leaves_no_rows():
    # when: the next borrower of the connection commits a row of its own
    asyncio.run(failed_batch_outside_a_transaction())
    # then
    assert django_sync((f"SELECT name FROM {TABLE}", None))[0] == [("next",)]


@pytest.mark.parametrize(
    ("in_transaction", "value"),
    [pytest.param(False, 2, id="autocommit"), pytest.param(True, None, id="transaction")],
)
@pytest.mark.parametrize(
    ("times", "at_least"), [pytest.param(1, 0.4, id="once"), pytest.param(2, 0, id="twice")]
)
def test_a_cancelled_lock_wait_ends_within_a_second(times, at_least, in_transaction, value):
    # given
    django_sync((f"INSERT INTO {TABLE} (name) VALUES (%s)", ["locked"]))
    # when
    result = asyncio.run(cancelled_lock_wait(times=times, in_transaction=in_transaction))
    # then: outside a transaction the server still writes when it gets the lock (ADR-0024 Decision 8)
    assert at_least <= result.took < 1
    assert (result.answer_of_the_next, result.value) == ("mine", value)


def test_a_cancelled_computation_ends_and_keeps_its_connection():
    # when
    took, same_connection, answer = asyncio.run(cancelled_computation())
    # then
    assert (took < 1, same_connection, answer) == (True, True, [("mine",)])


def test_a_connection_whose_session_was_killed_is_replaced():
    # when
    other_connection, answer = asyncio.run(after_a_killed_session())
    # then
    assert (other_connection, answer) == (True, [("mine",)])


def test_a_connection_that_is_used_after_a_cancel_gives_the_right_answer():
    # given
    async def body():
        async with live_driver() as driver:
            return await cancelled_queries(driver, 600)

    # when
    cancelled, wrong = asyncio.run(body())
    # then
    assert (cancelled > 200, wrong) == (True, [])
