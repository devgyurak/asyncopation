"""A declared query gives what the QuerySet with the values gives: the rows, the errors and Django's SQL, on
every backend (#121, ADR-0020)."""

import pytest
from django.core.exceptions import FieldFetchBlocked  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models import Prefetch
from django.utils.connection import ConnectionDoesNotExist

from asyncopation import Param, aq, declare
from harness.catalog.models import Author, Book, Tag
from tests.support.backends import EMPTY_STRING_IS_A_VALUE
from tests.support.declared import (
    COMPARED_ZOO_FIELDS,
    EMPTY_KEY,
    QUERIES,
    compare_declared,
    gathered_names,
    locked,
    seeded,
    statements_of,
    zoo_query,
)


@pytest.mark.parametrize("name", list(QUERIES))
async def test_the_rows_are_those_of_django(async_env, name):
    # given
    query = await seeded(QUERIES[name])
    # when
    compared = await compare_declared(query)
    # then
    assert (compared.rows > 0) is query.rows
    assert compared.declared == compared.django_s


@pytest.mark.parametrize("name", list(QUERIES))
async def test_the_sql_is_django_s_and_is_kept_when_it_can_be(async_env, name):
    # given
    query = await seeded(QUERIES[name])
    # when
    compared = await compare_declared(query)
    # then
    assert compared.statements == compared.django_statements
    assert compared.kept == query.kept


@pytest.mark.parametrize("op", ["aget", "afirst"])
@pytest.mark.parametrize(
    "name",
    ["pk", "no-such-row", "foreign-key", "above-every-number", "slice", "values", "prefetch"],
)
async def test_the_other_methods_give_the_object_or_the_error_of_django(async_env, op, name):
    # given
    query = await seeded(QUERIES[name])
    # when
    compared = await compare_declared(query, op)
    # then
    assert (compared.rows + compared.errors > 0) is (query.rows or op == "aget")
    assert compared.declared == compared.django_s


@pytest.mark.parametrize("field", COMPARED_ZOO_FIELDS)
async def test_every_type_of_column_is_prepared_as_by_django(async_env, field):
    # given
    query = await zoo_query(field)
    # when
    compared = await compare_declared(query)
    # then
    assert compared.rows == len(query.values)
    assert compared.declared == compared.django_s
    assert compared.statements == compared.django_statements
    assert compared.kept == query.kept


@EMPTY_STRING_IS_A_VALUE
async def test_an_empty_string_for_a_key_is_a_value_as_any_other(async_env):
    # when
    compared = await compare_declared(EMPTY_KEY)
    # then
    assert compared.declared == compared.django_s
    assert compared.statements == compared.django_statements
    assert compared.kept == EMPTY_KEY.kept


@pytest.mark.parametrize("op", ["alist", "aget", "afirst"])
async def test_the_statements_sent_are_those_of_aq(async_env, op):
    # given: the second value uses the SQL of the first
    query = await seeded(QUERIES["pk"])
    # when
    ours, theirs = await statements_of(query, op)
    # then
    assert ours == theirs
    assert list(map(len, ours)) == [1, 1, 1]


async def test_the_objects_of_a_prefetch_read_nothing_on_attribute_access(async_env, book_pk):
    # given
    query = declare(
        Author.objects.prefetch_related(
            Prefetch("books", Book.objects.only("title"), "found")
        ).filter(books__pk=Param("pk"))
    )
    author = await query.aget(pk=book_pk)
    # when / then
    with pytest.raises(FieldFetchBlocked):
        _ = author.found[0].pages


async def test_the_alias_is_the_one_of_the_queryset(async_env):
    # given
    query = declare(Book.objects.using("missing").filter(pk=Param("pk")))
    # when / then
    with pytest.raises(ConnectionDoesNotExist):
        await query.alist(pk=1)


async def test_a_locking_query_needs_a_transaction_each_time(async_env, book_pk):
    # given
    query = declare(Book.objects.select_for_update().filter(pk=Param("pk")))
    # when
    before, inside, after = await locked(query, pk=book_pk)
    # then
    assert (before, after) == ("TransactionManagementError",) * 2
    assert inside == [Book(pk=book_pk)]


async def test_evaluations_at_the_same_time_keep_their_values(async_env):
    # given
    query = declare(Tag.objects.filter(name=Param("name")))
    names = ["tag-0", "tag-1", "tag-2", "tag-3"] * 5
    # when
    found = await gathered_names(query, names)
    # then
    assert found == names


async def test_the_objects_are_new_and_read_nothing_on_the_event_loop(async_env, book_pk):
    # given
    query = declare(aq(Book.objects.filter(pk=Param("pk"))))
    # when
    first, second = await query.aget(pk=book_pk), await query.aget(pk=book_pk)
    author = await first.afetch("author")
    # then
    assert first is not second
    assert isinstance(author, Author)
