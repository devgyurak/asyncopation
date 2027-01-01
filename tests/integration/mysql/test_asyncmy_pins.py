"""asyncmy behaviour the pool wrapper and the connection rely on. These pin the upper bound of the
version range (`asyncmy>=0.3.0,<0.4`): when one fails after an upgrade, the driver needs a review
first (ADR-0003 Decision 5, amendment of 2026-11-26)."""

import asyncmy.converters
import asyncmy.errors

from tests.support.mysql_env import MARIADB_ONLY, MYSQL_FAMILY, MYSQL_ONLY
from tests.support.mysql_scenarios import (
    asyncmy_acquire_after_close_error,
    asyncmy_connection_facts,
    asyncmy_incremental_warmup_facts,
    asyncmy_pool_warmup_facts,
    asyncmy_release_in_transaction_drops_the_connection,
    asyncmy_session_facts,
    probe_connection_state_after_open,
)
from tests.support.mysql_stream_rollback import (
    asyncmy_abort_wakes_a_waiting_read,
    asyncmy_closed_connection_facts,
    asyncmy_error_packet_ends_an_unbuffered_result,
    asyncmy_facts_with_an_active_result,
    asyncmy_short_read_consumes_the_end,
)

pytestmark = MYSQL_FAMILY


async def test_an_acquire_after_close_raises_runtime_error_mentioning_the_closing_pool(
    django_db_setup,
):
    # when
    error = await asyncmy_acquire_after_close_error()
    # then
    assert type(error) is RuntimeError
    assert "closing pool" in str(error)


async def test_releasing_a_connection_inside_a_transaction_drops_it(django_db_setup):
    # when
    before, after = await asyncmy_release_in_transaction_drops_the_connection()
    # then
    assert (before, after) == (1, 0)


async def test_a_connection_keeps_the_id_of_its_session_after_it_was_closed(django_db_setup):
    # when
    facts = await asyncmy_session_facts()
    # then: `kill_on_cancel` compares the two ids, and keys its records by the connection
    assert facts.thread_id == facts.connection_id == facts.thread_id_after_close
    assert facts.connected_after_close is False
    assert facts.weakly_referenced is True


async def test_a_pool_created_empty_can_be_filled_and_closed(django_db_setup):
    # when
    facts = await asyncmy_pool_warmup_facts()
    # then
    assert facts.initial_size == 0
    assert (facts.free_is_deque, facts.used_is_set) == (True, True)
    assert (facts.size_after_fill, facts.freesize_after_fill, facts.minsize_after_fill) == (2, 2, 2)
    assert facts.abrupt_connected == (False, False)
    assert (facts.freesize_after_close, facts.closed) == (0, True)


async def test_connections_appended_to_the_free_list_count_toward_pool_size(django_db_setup):
    # when: the driver's direct warm-up path for #177
    facts = await asyncmy_incremental_warmup_facts()
    # then
    assert facts.sizes == (1, 2)
    assert facts.freesizes == (1, 2)
    assert facts.minsize == 2


async def test_open_closes_its_probe_and_keeps_the_directly_opened_pool_connection(
    django_db_setup,
):
    # when
    made, closed = await probe_connection_state_after_open()
    # then
    assert made == 2
    assert closed == [True, False]


async def test_a_bytes_statement_is_sent_without_being_encoded_again(django_db_setup):
    # when
    facts = await asyncmy_connection_facts()
    # then: `_encode` turns the statement into bytes (surrogateescape), and asyncmy must pass them on
    assert facts.bytes_statement_hex == "E282AC"


async def test_mogrify_without_arguments_returns_the_statement_untouched(django_db_setup):
    # when
    facts = await asyncmy_connection_facts()
    # then
    assert facts.mogrify_without_args == "SELECT '%s' /* 5% */"


async def test_the_connection_exposes_the_encoding_the_driver_encodes_with(django_db_setup):
    # when
    facts = await asyncmy_connection_facts()
    # then
    assert isinstance(facts.encoding, str)
    assert "\u20ac".encode(facts.encoding) == b"\xe2\x82\xac"


async def test_the_server_status_flags_follow_the_session_sql_mode(django_db_setup):
    # when
    facts = await asyncmy_connection_facts()
    # then
    assert facts.server_status_is_int is True
    assert facts.no_backslash_flag_after_set is True


async def test_literal_and_escape_string_escape_with_the_session_mode(django_db_setup):
    # when: NO_BACKSLASH_ESCAPES is on, so a backslash stays one character and a quote doubles
    facts = await asyncmy_connection_facts()
    # then
    assert facts.literal == "'a\\b'"
    assert facts.escape_string == "a''b"


async def test_mogrify_uses_the_driver_s_encoder_for_a_bytes_parameter(django_db_setup):
    # when
    facts = await asyncmy_connection_facts()
    # then: this is why the driver checks the caller's strings instead of the formatted statement
    assert facts.mogrified_bytes_statement == b"SELECT _binary'\xff'"


def test_escape_string_keeps_the_surrogates_that_carry_bytes():
    # when: `quoted_bytes` relies on it
    escaped = asyncmy.converters.escape_string("a'\\\udcff")
    # then
    assert escaped == "a\\'\\\\\udcff"


async def test_the_pool_reports_size_and_freesize_as_integers(django_db_setup):
    # when
    facts = await asyncmy_connection_facts()
    # then
    assert facts.pool_size_attribute_types == (int, int)


async def test_asyncmy_keeps_prepared_statements_off_unless_asked(django_db_setup):
    # when
    facts = await asyncmy_connection_facts()
    # then: the driver also refuses a non-zero `stmt_cache_size` (the decoder shim would be skipped)
    assert facts.stmt_cache_size_default == 0


async def test_close_writes_nothing_while_ensure_closed_sends_com_quit(driver):
    # when
    facts = await asyncmy_closed_connection_facts(driver)
    # then
    assert (facts.writes_by_close, facts.writes_by_ensure_closed) == (0, 1)


async def test_commit_and_rollback_raise_interface_error_on_a_closed_connection(driver):
    # when
    facts = await asyncmy_closed_connection_facts(driver)
    # then
    assert type(facts.commit_error) is asyncmy.errors.InterfaceError
    assert type(facts.rollback_error) is asyncmy.errors.InterfaceError


async def test_a_short_unbuffered_read_has_consumed_the_end_of_the_result(driver):
    # when
    rows, still_active = await asyncmy_short_read_consumes_the_end(driver)
    # then
    assert (rows, still_active) == (5, False)


async def test_ensure_closed_mid_result_sends_com_quit_and_does_not_drain(driver):
    # when
    facts = await asyncmy_facts_with_an_active_result(driver)
    # then
    assert facts.ensure_closed_writes == 1
    assert facts.ensure_closed_seconds < 0.5


async def test_a_rollback_mid_result_warns_and_drains_first(driver):
    # when
    facts = await asyncmy_facts_with_an_active_result(driver)
    # then
    assert facts.rollback_warnings == ["Previous unbuffered result was left incomplete"]
    assert facts.rows_after_rollback == [(1,)]  # drained: the connection answers again


async def test_an_aborted_transport_fails_the_read_with_2013_at_once(driver):
    # when
    error, seconds = await asyncmy_abort_wakes_a_waiting_read(driver)
    # then
    assert type(error) is asyncmy.errors.OperationalError
    assert error.args[0] == 2013
    assert seconds < 0.5


async def test_the_transport_can_be_aborted(driver):
    # when
    facts = await asyncmy_facts_with_an_active_result(driver)
    # then
    assert facts.transport_has_abort is True


async def test_an_error_packet_during_an_unbuffered_drain_ends_the_result(driver):
    # when
    facts = await asyncmy_error_packet_ends_an_unbuffered_result(driver)
    # then
    assert facts.active_after is False
    assert facts.next_rows == [(1,)]
    assert facts.warned == []


@MYSQL_ONLY
async def test_mysql_interrupts_the_drained_statement_with_max_execution_time(driver):
    # when
    facts = await asyncmy_error_packet_ends_an_unbuffered_result(driver)
    # then
    assert facts.code == 3024


@MARIADB_ONLY
async def test_mariadb_interrupts_the_drained_statement_with_max_statement_time(driver):
    # when
    facts = await asyncmy_error_packet_ends_an_unbuffered_result(driver)
    # then
    assert facts.code == 1969
