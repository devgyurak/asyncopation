"""Writes that differ on Oracle: long texts, errors at the end of a block, refused options, many keys (ADR-0024)."""

import pytest

from tests.support.oracle_reads import MORE_THAN_A_LIST, many_authors_with_a_book
from tests.support.oracle_writes import (
    LONG_TEXT_WRITES,
    LONG_TEXTS,
    LONGEST_TEXT,
    deletions_of_many,
    failures,
    stored_by,
)
from tests.support.seeded import in_sync
from tests.support.writes.live import CONFLICT_CASES, compare


@pytest.fixture
async def many_authors(async_env: None, writable_db: None) -> None:
    await in_sync(many_authors_with_a_book)


@pytest.mark.parametrize("write", LONG_TEXT_WRITES)
async def test_a_long_text_is_stored_as_it_is(async_env, writable_db, write):
    # when
    stored = await stored_by(write, LONG_TEXTS)
    # then
    assert stored == LONG_TEXTS


@pytest.mark.parametrize("write", ["asave", "aupdate"])
async def test_the_write_of_one_row_takes_a_text_of_any_length(async_env, writable_db, write):
    # when
    stored = await stored_by(write, [LONGEST_TEXT])
    # then
    assert stored == [LONGEST_TEXT]


@pytest.mark.parametrize("name", CONFLICT_CASES)
async def test_the_options_for_conflicts_are_refused_as_by_django(async_env, writable_db, name):
    # when
    pair = await compare(name)
    # then
    assert pair.ours.error == pair.django.error == ("NotSupportedError", "")
    assert pair.ours.rows == pair.django.rows == pair.before


@pytest.mark.parametrize(
    ("name", "error"),
    [
        ("missing-parent", ("IntegrityError", "ORA-02091 ORA-02291")),
        ("child-left", ("DatabaseError", "ORA-02091 ORA-02292")),
    ],
)
async def test_a_key_that_points_nowhere_fails_at_the_end_of_the_block(
    async_env, writable_db, name, error
):
    # when: Oracle checks the keys at the COMMIT
    django, ours = await failures(name)
    # then: nothing of the block is kept, no hook runs, and the connection goes on
    assert ours == django
    assert (ours.at_the_statement, ours.at_the_end_of_the_block) == (None, error)
    assert (ours.rows_left, ours.hooks) == (False, [])


@pytest.mark.parametrize(
    ("name", "error"),
    [
        ("null-in-a-number", ("DatabaseError", "ORA-01407")),
        ("null-in-a-new-row", ("IntegrityError", "ORA-01400")),
        ("more-composite-keys-than-a-list-takes", ("DatabaseError", "ORA-00906")),
        ("longest-text-in-new-rows", ("DatabaseError", "ORA-01461")),
        ("longest-text-in-rows", ("DatabaseError", "ORA-01461")),
    ],
)
async def test_a_refused_write_has_the_error_of_django(async_env, writable_db, name, error):
    # when
    django, ours = await failures(name)
    # then
    assert ours == django
    assert (ours.at_the_statement, ours.rows_left, ours.hooks) == (error, False, [])


async def test_a_deletion_takes_more_keys_than_one_list(many_authors):
    # when
    django, ours, left = await deletions_of_many()
    # then
    assert ours == django
    assert (ours[1]["catalog.Author"], left) == (MORE_THAN_A_LIST, 0)
