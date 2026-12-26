"""Parameters and values of the Oracle driver are those of Django's cursor (ADR-0024 Decision 4)."""

from decimal import Decimal

import oracledb
import pytest

from asyncopation._django.oracle_params import quote_name, returned_rows
from tests.support.oracle_params import (
    BATCHES,
    STATEMENTS,
    batch_of_both,
    bound,
    lob_variable,
    number_of_both,
    sent_by_both,
)

SERVER = pytest.mark.parametrize("boolean", [False, True], ids=["before 23", "23"])


@SERVER
@pytest.mark.parametrize("name", list(STATEMENTS))
def test_a_statement_is_sent_as_django_sends_it(name, boolean):
    # when
    theirs, ours = sent_by_both(name, boolean)
    # then
    assert ours == theirs


@SERVER
@pytest.mark.parametrize("name", list(BATCHES))
def test_a_batch_is_sent_as_django_sends_it(name, boolean):
    # when
    theirs, ours = batch_of_both(name, boolean)
    # then
    assert ours == theirs


@pytest.mark.parametrize(
    ("precision", "scale", "text", "expected"),
    [
        pytest.param(0, -127, "12", 12, id="NUMBER, whole"),
        pytest.param(0, -127, "1.50", Decimal("1.50"), id="NUMBER"),
        pytest.param(126, -127, "0.1", 0.1, id="FLOAT"),
        pytest.param(11, 0, "7", 7, id="NUMBER(11)"),
        pytest.param(10, 2, "7", Decimal("7.00"), id="NUMBER(10, 2)"),
        pytest.param(0, 0, "2.5", Decimal("2.5"), id="expression"),
    ],
)
def test_a_number_has_the_type_and_value_django_gives_it(precision, scale, text, expected):
    # when
    theirs, ours = number_of_both(precision, scale, text)
    # then
    assert ours == theirs == (type(expected), expected)


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        pytest.param(oracledb.DB_TYPE_CLOB, oracledb.DB_TYPE_LONG, id="CLOB"),
        pytest.param(oracledb.DB_TYPE_NCLOB, oracledb.DB_TYPE_LONG_NVARCHAR, id="NCLOB"),
        pytest.param(oracledb.DB_TYPE_BLOB, oracledb.DB_TYPE_LONG_RAW, id="BLOB"),
    ],
)
def test_a_lob_column_is_fetched_with_its_row(kind, expected):
    # when
    variable = lob_variable(kind)
    # then
    assert variable is expected


def test_the_variables_of_returning_give_a_row_for_each_row_of_the_server():
    # given
    params = ["a", bound("id", 1, 2), bound("title", "x", "y")]
    # when
    rows = returned_rows(params)
    # then
    assert rows == [(1, "x"), (2, "y")]


def test_variables_with_different_numbers_of_values_are_an_error():
    # when / then
    with pytest.raises(ValueError, match="shorter"):
        returned_rows([bound("id", 1, 2), bound("title", "x")])


@pytest.mark.parametrize(
    "params", [None, (), [1], {"a": 1}], ids=["none", "empty", "values", "names"]
)
def test_a_statement_without_variables_returns_no_rows(params):
    # when
    rows = returned_rows(params)
    # then
    assert rows is None


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("s1", '"S1"', id="short"),
        pytest.param('"s1"', '"S1"', id="quoted"),
        pytest.param("s" * 31, '"' + "S" * 26 + "F17E" + '"', id="longer than Oracle allows"),
    ],
)
def test_the_name_of_a_savepoint_is_quoted_as_django_quotes_it(name, expected):
    # when
    quoted = quote_name(name)
    # then
    assert quoted == expected
