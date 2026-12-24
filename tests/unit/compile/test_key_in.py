"""The filter of a forward relation load compiles to Django's SQL and parameters (#117)."""

import datetime as dt
import uuid
from decimal import Decimal

import pytest

from tests.support.key_in import EXPRESSIONS, both, expressions_built, subquery_keys

NOON = dt.datetime(2026, 1, 2, 12, tzinfo=dt.UTC)


@pytest.mark.parametrize("backend", ["postgresql", "mysql-8.4", "mariadb-11.8"])
@pytest.mark.parametrize(
    ("columns", "keys"),
    [
        pytest.param("integer", [(1,)], id="one-key"),
        pytest.param("integer", [(1,), (2,), (3,)], id="integers"),
        pytest.param("integer", [("7",), (8,)], id="a-key-the-field-converts"),
        pytest.param("integer", [(1,), (None,), (3,)], id="a-null-key"),
        pytest.param("integer", [(None,)], id="only-null-keys"),
        pytest.param("integer", [], id="no-keys"),
        pytest.param("integer", [("x",)], id="a-key-the-field-refuses"),
        pytest.param("integer", [(1, 2)], id="a-key-with-too-many-columns"),
        pytest.param("text", [("ann",), ("100%",)], id="text"),
        pytest.param("uuid", [(uuid.UUID(int=1),), (uuid.UUID(int=2),)], id="uuids"),
        pytest.param("decimal", [(Decimal("1.50"),)], id="decimals"),
        pytest.param("datetime", [(NOON,)], id="datetimes"),
        pytest.param("composite", [(1, 2), (3, 4)], id="composite-keys"),
        pytest.param("placeholder", [(1,), (2,)], id="a-field-with-a-placeholder"),
        pytest.param("prepared-to-none", [(1,), (2,)], id="a-key-prepared-to-null"),
        pytest.param("integer", EXPRESSIONS["value"], id="a-value-expression"),
        pytest.param("integer", EXPRESSIONS["column"], id="a-column-expression"),
    ],
)
def test_the_key_filter_compiles_as_django_s(backend, columns, keys):
    # when
    ours, django_s = both(columns, keys, backend)
    # then
    assert ours == django_s


def test_a_subquery_compiles_as_django_s():
    # when
    ours, django_s = both("integer", subquery_keys(), "postgresql")
    # then
    assert ours == django_s


@pytest.mark.parametrize(
    ("columns", "keys", "built"),
    [
        pytest.param("integer", [(1,), (2,)], 0, id="a-plain-column"),
        pytest.param("integer", [(1,), (None,), (2,)], 0, id="a-plain-column-with-a-null-key"),
        pytest.param("placeholder", [(1,), (2,)], 2, id="a-field-with-a-placeholder"),
    ],
)
def test_only_a_plain_column_skips_the_expression_per_key(monkeypatch, columns, keys, built):
    # when
    count = expressions_built(monkeypatch, columns, keys)
    # then
    assert count == built
