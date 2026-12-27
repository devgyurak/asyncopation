"""Writes that differ on Oracle: long texts, errors at the end of a block, refused options, many keys (ADR-0024)."""

from collections.abc import AsyncGenerator

import pytest

from tests.support.backends import ORACLE_BEFORE_23_ONLY, ORACLE_FROM_23_ONLY
from tests.support.oracle_reads import MORE_THAN_A_LIST, many_authors_with_a_book
from tests.support.oracle_writes import (
    LONG_TEXT_WRITES,
    LONG_TEXTS,
    LONGEST_TEXT,
    deletions_of_many,
    failures,
    letters_stored,
    stored_by,
    table_of_letters,
    updated_in_batches,
)
from tests.support.seeded import in_sync
from tests.support.writes.live import compare


@pytest.fixture
async def many_authors(async_env: None, writable_db: None) -> None:
    await in_sync(many_authors_with_a_book)


@pytest.fixture
async def letters(async_env: None, writable_db: None) -> AsyncGenerator[None]:
    table = table_of_letters()
    await in_sync(table.__enter__)
    yield
    await in_sync(lambda: table.__exit__(None, None, None))


@pytest.mark.parametrize("write", LONG_TEXT_WRITES)
async def test_a_long_text_is_stored_as_it_is(async_env, writable_db, write):
    # when
    stored = await stored_by(write, LONG_TEXTS)
    # then
    assert stored == LONG_TEXTS


async def test_a_row_with_a_key_of_its_own_takes_a_long_text(letters):
    # when
    stored = await letters_stored(LONG_TEXTS)
    # then
    assert stored == LONG_TEXTS


@pytest.mark.parametrize("write", ["acreate", "asave", "aupdate"])
async def test_a_text_that_is_in_no_expression_may_be_longer(async_env, writable_db, write):
    # when
    stored = await stored_by(write, [LONGEST_TEXT])
    # then
    assert stored == [LONGEST_TEXT]


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("bulk-deferred", "This database backend does not support ignoring conflicts."),
        ("bulk-ignore-conflicts", "This database backend does not support ignoring conflicts."),
        ("bulk-update-conflicts", "This database backend does not support updating conflicts."),
    ],
)
async def test_the_options_for_conflicts_are_refused_as_by_django(
    async_env, writable_db, name, text
):
    # when
    pair = await compare(name)
    # then
    assert pair.ours.error == pair.django.error == ("NotSupportedError", text)
    assert pair.ours.rows == pair.django.rows == pair.before


async def test_a_missing_parent_fails_at_the_end_of_the_block(async_env, writable_db):
    # when: Oracle checks the keys at the COMMIT
    django, ours = await failures("missing-parent")
    # then: nothing of the block is kept, no hook runs, and the connection goes on
    assert ours == django
    assert ours.at_the_statement is None
    assert ours.at_the_end_of_the_block == ("IntegrityError", "ORA-02091 ORA-02291")
    assert (ours.rows_left, ours.hooks) == (False, [])


async def test_a_child_that_is_left_raises_the_driver_s_error_in_django_and_django_s_in_ours(
    async_env, writable_db
):
    # when
    django, ours = await failures("child-left")
    # then: Django lets the driver's error out, which `except django.db.DatabaseError` misses
    assert django.at_the_end_of_the_block == ("oracledb.DatabaseError", "ORA-02091 ORA-02292")
    assert ours.at_the_end_of_the_block == ("DatabaseError", "ORA-02091 ORA-02292")
    assert ours.at_the_statement is django.at_the_statement is None
    assert ours.rows_left is django.rows_left is False
    assert ours.goes_on == django.goes_on


async def test_a_hook_of_a_refused_commit_runs_later_in_django_only(async_env, writable_db):
    # when: another block follows, on the same connection of Django
    django, ours = await failures("child-left")
    # then: Django does not roll back after the driver's error, and so keeps the hook
    assert (django.hooks, django.hooks_later) == ([], ["ran"])
    assert (ours.hooks, ours.hooks_later) == ([], [])


async def test_a_refused_commit_is_followed_by_a_rollback_of_ours_only(async_env, writable_db):
    # when
    django, ours = await failures("child-left")
    # then
    assert django.calls == ["BEGIN", "DELETE", "COMMIT"]
    assert ours.calls == ["BEGIN", "DELETE", "COMMIT", "ROLLBACK"]


@pytest.mark.parametrize(
    ("name", "error"),
    [
        ("null-in-a-number", ("DatabaseError", "ORA-01407")),
        ("null-in-a-new-row", ("IntegrityError", "ORA-01400")),
        pytest.param(
            "more-composite-keys-than-a-list-takes",
            ("DatabaseError", "ORA-00906"),
            marks=ORACLE_FROM_23_ONLY,
        ),
        ("longest-text-in-new-rows", ("DatabaseError", "ORA-01461")),
        ("longest-text-in-rows", ("DatabaseError", "ORA-01461")),
        ("one-byte-too-many", ("DatabaseError", "ORA-01461")),
        ("too-many-bytes-in-few-characters", ("DatabaseError", "ORA-01461")),
        ("raw-deletion-that-returns-rows", ("DatabaseError", "ORA-00925")),
    ],
)
async def test_a_refused_write_has_the_error_of_django(async_env, writable_db, name, error):
    # when
    django, ours = await failures(name)
    # then
    assert ours == django
    assert (ours.at_the_statement, ours.rows_left, ours.hooks) == (error, False, [])


async def test_a_row_with_a_key_of_its_own_refuses_a_longer_text(letters):
    # when: its INSERT returns no column, so Django writes the text in an expression
    django, ours = await failures("longest-text-with-a-key-of-its-own")
    # then
    assert ours == django
    assert ours.at_the_statement == ("DatabaseError", "ORA-01461")


async def test_more_composite_keys_than_a_list_takes_are_updated_in_batches(async_env, writable_db):
    # when
    django, ours, stored = await updated_in_batches(1000)
    # then
    assert django == ours == stored == MORE_THAN_A_LIST


@ORACLE_BEFORE_23_ONLY
async def test_more_composite_keys_than_a_list_takes_are_updated_at_once_before_23(
    async_env, writable_db
):
    # when
    django, ours, stored = await updated_in_batches(MORE_THAN_A_LIST)
    # then
    assert django == ours == stored == MORE_THAN_A_LIST


async def test_a_deletion_takes_more_keys_than_one_list(many_authors):
    # when
    django, ours, left = await deletions_of_many()
    # then
    assert ours == django
    assert (ours[1]["catalog.Author"], left) == (MORE_THAN_A_LIST, 0)
