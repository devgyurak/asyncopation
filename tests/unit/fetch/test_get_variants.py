"""The two variants of the ported `ForwardManyToOneDescriptor.__get__` after `fetch()` (ADR-0010
Decision 9 amendment): Django 6.1.3 returns what the load cached as it is, Django 6.1.4
(c67d872765e0, #37513) puts it through the null check. `_django.fetch` selects the installed
Django's variant once; both are tested here on the locked Django."""

import pytest

from asyncopation._django import fetch
from asyncopation._django.release import release
from harness.catalog.models import Author, Book
from tests.support.afetch_unit import GET_VARIANTS, book_with_cached_author


def test_the_6_1_3_variant_returns_a_none_the_load_cached_for_a_non_null_key():
    # given: what `fetch_many` caches for a dangling key
    fetcher, book = book_with_cached_author(None)
    # when
    value = fetch.forward_after_fetch_613(fetcher, book)
    # then
    assert value is None


def test_the_6_1_4_variant_raises_for_a_none_the_load_cached_for_a_non_null_key():
    # given
    fetcher, book = book_with_cached_author(None)
    # when / then
    with pytest.raises(Book.author.RelatedObjectDoesNotExist, match=r"^Book has no author\.$"):
        fetch.forward_after_fetch_614(fetcher, book)


@pytest.mark.parametrize("variant", [False, True])
def test_both_variants_return_a_loaded_object(variant):
    # given
    author = Author(pk=99)
    fetcher, book = book_with_cached_author(author)
    # when
    value = GET_VARIANTS[variant](fetcher, book)
    # then
    assert value is author


def test_the_selected_variant_is_the_one_the_gate_names():
    # when
    selected = fetch.forward_after_fetch
    # then: tied to the installed Django's AST by tests/unit/django_drift/test_fetch_dispatch_drift.py
    assert selected is GET_VARIANTS[fetch.uses_6_1_4_get()]


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        pytest.param("6.1.3", (6, 1, 3), id="locked"),
        pytest.param("6.1.4", (6, 1, 4), id="patch"),
        pytest.param("6.2.dev20261129123456", (6, 2, 0), id="main"),
        pytest.param("6.2a1", (6, 2, 0), id="alpha"),
        pytest.param("2028.1", (2028, 1, 0), id="calendar"),
    ],
)
def test_the_release_of_a_django_version_string_is_three_integers(version, expected):
    # when
    parsed = release(version)
    # then
    assert parsed == expected


def test_a_string_that_is_no_version_is_refused():
    # when / then
    with pytest.raises(ValueError, match="not a Django version"):
        release("main")
