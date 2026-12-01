"""`tables_created` (the integration fixture's create/drop of the throwaway MTI tables): the drop
always runs, and an error of the drop never replaces the error of the creation or of the block
(review q6 of #22)."""

from tests.support.engine.tables_fakes import (
    BlockFailed,
    CreateFailed,
    DropFailed,
    run_tables_created,
)

NOTE = "dropping the tables afterwards also failed: DropFailed('drop')"


def test_tables_created_drops_the_tables_after_a_clean_block():
    # when
    outcome = run_tables_created()
    # then
    assert (outcome.calls, outcome.error) == (["create", "block", "drop"], None)


def test_a_failed_creation_drops_what_it_created_and_raises_the_creation_error():
    # when
    outcome = run_tables_created(create_fails=True)
    # then: the block never runs
    assert (outcome.calls, outcome.error, outcome.notes) == (["create", "drop"], CreateFailed, [])


def test_a_failing_drop_after_a_failed_creation_is_a_note_on_the_creation_error():
    # when
    outcome = run_tables_created(create_fails=True, drop_fails=True)
    # then: the creation error is the one raised
    assert (outcome.error, outcome.notes) == (CreateFailed, [NOTE])


def test_a_failed_block_drops_the_tables_and_raises_the_block_error():
    # when
    outcome = run_tables_created(block_fails=True)
    # then
    assert (outcome.calls, outcome.error, outcome.notes) == (
        ["create", "block", "drop"],
        BlockFailed,
        [],
    )


def test_a_failing_drop_after_a_failed_block_is_a_note_on_the_block_error():
    # when
    outcome = run_tables_created(block_fails=True, drop_fails=True)
    # then
    assert (outcome.error, outcome.notes) == (BlockFailed, [NOTE])


def test_a_failing_drop_after_a_clean_block_raises_the_drop_error():
    # when
    outcome = run_tables_created(drop_fails=True)
    # then
    assert (outcome.calls, outcome.error) == (["create", "block", "drop"], DropFailed)
