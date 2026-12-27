"""`shape()` of the #9 parity script: Django's and asyncopation's texts of one statement type map to
the same type."""

import pytest

from tests.support.capture.parity import shape


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ('SAVEPOINT "s123_x1"', "SAVEPOINT"),
        ("SAVEPOINT s1", "SAVEPOINT"),
        ('RELEASE SAVEPOINT "s123_x1"', "RELEASE SAVEPOINT"),
        ("RELEASE SAVEPOINT s1", "RELEASE SAVEPOINT"),
        ('-- RELEASE SAVEPOINT "S123_X1" (faked)', "RELEASE SAVEPOINT"),
        ('ROLLBACK TO SAVEPOINT "s123_x1"', "ROLLBACK TO SAVEPOINT"),
        ("ROLLBACK TO SAVEPOINT s1", "ROLLBACK TO SAVEPOINT"),
        ("ROLLBACK", "ROLLBACK"),
        ("BEGIN", "BEGIN"),
        ("COMMIT", "COMMIT"),
        ('SELECT COUNT(*) AS "__count" FROM "catalog_book"', "SELECT"),
        ("select 1", "SELECT"),
    ],
)
def test_shape_maps_a_statement_to_its_type(sql, expected):
    # when
    result = shape(sql)
    # then
    assert result == expected
