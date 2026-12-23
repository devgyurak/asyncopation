"""The classes Django generates for related managers still have the module and qualified name by which
`acreate()` tells them (ADR-0014 Decision 3)."""

import pytest

from asyncopation._django import create
from harness.catalog.models import Author, Book
from tests.support.related_managers import related_manager_class


@pytest.mark.parametrize(
    ("instance", "relation", "expected"),
    [
        pytest.param(Author(pk=1), "books", create._REVERSE, id="reverse-foreign-key"),
        pytest.param(Book(pk=1), "tags", create._MANY, id="many-to-many"),
        pytest.param(Book(pk=1), "comments", create._GENERIC, id="generic-relation"),
    ],
)
def test_a_related_manager_is_told_by_its_class(instance, relation, expected):
    # when
    named = related_manager_class(instance, relation)
    # then
    assert named == expected
