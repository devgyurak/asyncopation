"""Reads that differ on Oracle: long lists of keys, refused queries, empty strings (ADR-0024 Decisions 10 and 11)."""

import pytest
from django.db.models import CharField, JSONField, TextField

from asyncopation.connection.executor import pin
from bench.run import ConnectionCounter
from harness.catalog.models import BookEdition
from tests.support.backends import ORACLE_BEFORE_23_ONLY, ORACLE_FROM_23_ONLY
from tests.support.declared import compare_declared
from tests.support.oracle_reads import (
    COMPARED_TEXT,
    EMPTY_STRINGS,
    LAST,
    MORE_THAN_A_LIST,
    REFUSED,
    REFUSED_EMPTY_STRINGS,
    REFUSED_TEXTS,
    REFUSED_WITH,
    Loaded,
    books_by_pages,
    django_s_forward_prefetch,
    empty_lobs,
    empty_lobs_that_are_no_field,
    fetch_of_the_peers,
    forward_prefetch,
    json_objects,
    json_objects_by,
    json_objects_made_here,
    lobs_of_an_expression,
    lobs_that_are_no_field,
    long_authors,
    long_books,
    many_authors_with_a_book,
    many_edition_keys,
    refused_empty_string,
    relations_of_the_last_author,
    rows_without_a_text,
    sessions_around_a_cancelled_computation_in_a_pin,
    sliced_lock,
    store_empty_lobs,
    stored_text_and_binary,
)
from tests.support.read_api import compare, compare_in_transaction
from tests.support.seeded import in_sync


@pytest.fixture
async def many_authors(async_env: None, writable_db: None) -> None:
    await in_sync(many_authors_with_a_book)


@pytest.fixture
async def empty_texts(async_env: None, writable_db: None) -> None:
    await in_sync(rows_without_a_text)


async def test_a_forward_prefetch_takes_more_keys_than_one_list(many_authors):
    # when
    loaded = await forward_prefetch()
    # then: one statement for the books and one for the authors
    assert loaded == Loaded(MORE_THAN_A_LIST, MORE_THAN_A_LIST, queries=2)


async def test_the_fetch_of_many_peers_takes_more_keys_than_one_list(many_authors):
    # when
    loaded = await fetch_of_the_peers()
    # then
    assert loaded == Loaded(MORE_THAN_A_LIST, MORE_THAN_A_LIST, queries=2)


@ORACLE_FROM_23_ONLY
async def test_django_cannot_prefetch_so_many(many_authors):
    # when: the one deliberate difference; without an error here it is none any more
    reading = await django_s_forward_prefetch()
    # then
    assert reading.error_type == "django.db.utils.DatabaseError"
    assert "ORA-01722" in reading.message


@pytest.mark.parametrize("lookup", ["books", "books__tags", "profile"])
async def test_a_reverse_prefetch_of_so_many_matches_sync(many_authors, lookup):
    # when
    pair = await compare(lambda: long_authors(lookup), "alist")
    # then
    assert pair.sync.error is None
    assert pair.async_ == pair.sync


async def test_a_reverse_prefetch_loads_what_belongs_to_the_last_key(many_authors):
    # when
    bio, tags = await relations_of_the_last_author()
    # then
    assert (bio, tags) == (LAST, [LAST])


async def test_as_many_values_in_a_filter_of_the_project_match_sync(async_env):
    # when
    pair = await compare(books_by_pages, "alist")
    # then
    assert pair.sync.value != ("list", ())
    assert pair.sync.error is None
    assert pair.async_ == pair.sync


@pytest.mark.parametrize("name", list(REFUSED))
async def test_a_query_that_oracle_or_django_refuses_raises_the_same_error(async_env, name):
    # when
    pair = await compare(REFUSED[name], "alist")
    # then
    assert pair.sync.error_type == REFUSED_WITH[name][0]
    assert REFUSED_WITH[name][1] in pair.sync.message
    assert pair.async_ == pair.sync


@pytest.mark.parametrize(
    "number",
    [
        pytest.param("ORA-22848", marks=ORACLE_FROM_23_ONLY),
        pytest.param("ORA-00932", marks=ORACLE_BEFORE_23_ONLY),
    ],
)
@pytest.mark.parametrize("name", list(REFUSED_TEXTS))
async def test_a_long_text_is_not_compared(async_env, name, number):
    # when
    pair = await compare(REFUSED_TEXTS[name], "alist")
    # then
    assert pair.sync.error_type == "django.db.utils.DatabaseError"
    assert number in pair.sync.message
    assert pair.async_ == pair.sync


@ORACLE_FROM_23_ONLY
async def test_a_filter_with_so_many_composite_keys_fails_as_in_django(async_env):
    # given
    keys = await in_sync(many_edition_keys)
    # when
    pair = await compare(lambda: BookEdition.objects.filter(pk__in=keys), "alist")
    # then
    assert pair.sync.error_type == "django.db.utils.DatabaseError"
    assert "ORA-00906" in pair.sync.message
    assert pair.async_ == pair.sync


@ORACLE_BEFORE_23_ONLY
async def test_a_filter_with_so_many_composite_keys_finds_the_rows_before_23(async_env):
    # given
    keys = await in_sync(many_edition_keys)
    # when
    pair = await compare(lambda: BookEdition.objects.filter(pk__in=keys).order_by("pk"), "alist")
    # then
    assert pair.sync.error is None
    assert pair.sync.value != ("list", ())
    assert pair.async_ == pair.sync


@ORACLE_BEFORE_23_ONLY
async def test_a_forward_prefetch_of_so_many_matches_sync_before_23(many_authors):
    # when
    pair = await compare(lambda: long_books("author").order_by("pk"), "alist")
    # then
    assert pair.sync.error is None
    assert pair.sync.value != ("list", ())
    assert pair.async_ == pair.sync


@pytest.mark.parametrize("name", list(EMPTY_STRINGS))
async def test_a_declared_query_finds_the_rows_of_filter_for_an_empty_string(empty_texts, name):
    # when
    compared = await compare_declared(EMPTY_STRINGS[name])
    # then
    assert compared.django_s[1].value != ("list", ())
    assert compared.declared == compared.django_s
    assert compared.kept == EMPTY_STRINGS[name].kept


async def test_a_declared_comparison_with_a_long_text_fails_as_in_django(async_env):
    # when
    compared = await compare_declared(COMPARED_TEXT)
    # then
    assert compared.errors == len(COMPARED_TEXT.values)
    assert compared.declared == compared.django_s


@pytest.mark.parametrize("op", ["alist", "aexists"])
async def test_a_sliced_lock_in_a_transaction_is_refused_as_by_django(async_env, op):
    # when
    pair = await compare_in_transaction(sliced_lock, op)
    # then
    assert pair.sync.error_type == "django.db.utils.NotSupportedError"
    assert pair.async_ == pair.sync


@pytest.mark.parametrize("name", list(REFUSED_EMPTY_STRINGS))
async def test_a_declared_query_that_cannot_follow_an_empty_string_raises(empty_texts, name):
    # when
    reading = await refused_empty_string(REFUSED_EMPTY_STRINGS[name])
    # then
    assert reading.error_type == "builtins.ValueError"


async def test_an_empty_text_that_is_no_null_reads_as_in_django(async_env, writable_db):
    # given
    await in_sync(store_empty_lobs)
    # when
    pair = await empty_lobs()
    # then
    assert await stored_text_and_binary() == {("", b"")}
    assert pair.sync.error is None
    assert pair.async_ == pair.sync


async def test_an_empty_text_of_no_field_is_none(async_env, writable_db):
    # given
    await in_sync(store_empty_lobs)
    # when: the driver fetches a LOB with its row, where an empty one looks as NULL does
    django_s, ours = await empty_lobs_that_are_no_field()
    # then
    assert set(django_s) == {(("LOB", ""), ("LOB", b""), ("LOB", ""))}
    assert set(ours) == {(("NoneType", None), ("NoneType", None), ("NoneType", None))}


async def test_a_lob_of_no_field_is_read_already(async_env, readonly_db):
    # when: Django gives an object whose `read()` asks the server
    django_s, ours = await lobs_that_are_no_field()
    # then
    assert set(django_s) == {(("LOB", "text"), ("LOB", b"\x00\xff"))}
    assert set(ours) == {(("str", "text"), ("bytes", b"\x00\xff"))}


@pytest.mark.parametrize(
    ("sql", "field", "expected_django_s", "expected_ours"),
    [
        pytest.param("TO_NCLOB('text')", TextField(), ("str", "text"), ("str", "text"), id="text"),
        pytest.param("TO_NCLOB('text')", CharField(), ("LOB", "text"), ("str", "text"), id="char"),
        pytest.param("EMPTY_CLOB()", TextField(), ("str", ""), ("str", ""), id="empty-text"),
        pytest.param("EMPTY_CLOB()", JSONField(), ("str", ""), ("NoneType", None), id="empty-json"),
    ],
)
async def test_a_lob_of_an_expression(
    async_env, readonly_db, sql, field, expected_django_s, expected_ours
):
    # when
    django_s, ours = await lobs_of_an_expression(sql, field)
    # then
    assert set(django_s) == {expected_django_s}
    assert set(ours) == {expected_ours}


@pytest.mark.parametrize("way", ["alist", "values", "aiterator"])
async def test_a_json_object_of_the_server_is_read(async_env, readonly_db, way):
    # given
    expected = await in_sync(json_objects_made_here)
    # when
    made = await json_objects_by(way)
    # then
    assert len(expected) > 0
    assert made == expected


@ORACLE_BEFORE_23_ONLY
async def test_django_cannot_read_a_json_object_of_the_server(async_env):
    # when: the other deliberate difference; without an error here it is none any more
    pair = await compare(json_objects, "alist")
    # then
    assert pair.sync.error_type == "oracledb.exceptions.DatabaseError"
    assert "ORA-24826" in pair.sync.message  # the LOB is gone when the converter reads it
    assert pair.async_.error is None


async def test_a_pin_keeps_its_session_after_a_cancelled_computation(async_env):
    # when: unlike a sleep, a computation stops when the server is asked to
    cut_off, before, after = await sessions_around_a_cancelled_computation_in_a_pin()
    # then
    assert cut_off
    assert before == after


async def test_the_benchmark_counts_the_sessions_of_its_user(async_env):
    # when: a wrong name of the user would give 0, and no error
    async with pin("default") as executor, ConnectionCounter("oracle") as counter:
        await executor.fetch_all("SELECT 1 FROM DUAL", None)
        sessions = await counter.count()
    # then
    assert sessions >= 1
