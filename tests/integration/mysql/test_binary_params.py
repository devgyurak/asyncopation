"""`bytes` parameters: hex literals under NO_BACKSLASH_ESCAPES and in every charset but UTF-8 and
latin1, a quoted literal otherwise."""

import pytest

from tests.support.mysql_binary import (
    BIG_BLOB_SIZE,
    EVERY_BYTE_BEFORE_A_QUOTE,
    INJECTION,
    NO_BACKSLASH_ESCAPES,
    TRICKY,
    big_blob_stored_length,
    comparison_results,
    selected_back,
    stored_and_read_back,
    stored_and_read_back_by_mysqlclient,
    stored_by_execute_many,
    text_selected_back,
)
from tests.support.mysql_env import MYSQL_FAMILY, MYSQL_ONLY

pytestmark = MYSQL_FAMILY

MODES = pytest.mark.parametrize(
    "options", [{}, NO_BACKSLASH_ESCAPES], ids=["default-sql-mode", "no-backslash-escapes"]
)
VALUES = pytest.mark.parametrize(
    "value",
    [TRICKY, b"", INJECTION, b"\\", b"'", b"\x00\xff"],
    ids=["tricky", "empty", "injection", "backslash", "quote", "nul-and-ff"],
)


CHARSETS = pytest.mark.parametrize(
    "charset",
    [
        "utf8mb4",
        "utf8",
        "latin1",
        "gbk",
        pytest.param("gb18030", marks=MYSQL_ONLY),  # MariaDB does not have it
        "big5",
        "sjis",
        "cp932",
        "ujis",
        "euckr",
    ],
)


@CHARSETS
@MODES
async def test_every_byte_in_front_of_a_quote_round_trips_in_every_charset(
    django_db_setup, options, charset
):
    # when
    result = await selected_back({**options, "charset": charset}, EVERY_BYTE_BEFORE_A_QUOTE)
    # then
    assert result == EVERY_BYTE_BEFORE_A_QUOTE


@CHARSETS
@MODES
@pytest.mark.parametrize(
    "sql", ["SELECT _binary %s", "SELECT _binary%s"], ids=["blank", "no-blank"]
)
async def test_bytes_after_an_introducer_round_trip_in_every_charset(
    django_db_setup, options, charset, sql
):
    # when: Django writes `_binary %s` for a BinaryField
    result = await selected_back(
        {**options, "charset": charset}, EVERY_BYTE_BEFORE_A_QUOTE, sql=sql
    )
    # then
    assert result == EVERY_BYTE_BEFORE_A_QUOTE


@CHARSETS
@MODES
@pytest.mark.parametrize(
    "sql", ["SELECT _binary %(a)s, %(a)s", "SELECT _binary%(a)s"], ids=["blank", "no-blank"]
)
async def test_named_bytes_after_an_introducer_round_trip_in_every_charset(
    django_db_setup, options, charset, sql
):
    # when
    result = await selected_back(
        {**options, "charset": charset}, EVERY_BYTE_BEFORE_A_QUOTE, as_dict=True, sql=sql
    )
    # then
    assert result == EVERY_BYTE_BEFORE_A_QUOTE


@CHARSETS
async def test_execute_many_stores_every_byte_in_front_of_a_quote(binary_table, charset):
    # given
    values = [EVERY_BYTE_BEFORE_A_QUOTE, b"\\"]
    # when
    stored = await stored_by_execute_many({"charset": charset}, binary_table, values)
    # then
    assert stored == values


@CHARSETS
@MODES
@pytest.mark.parametrize("params", [(1, b"1"), (1, [b"1", b"2"])], ids=["alone", "in-a-list"])
async def test_a_bytes_parameter_compared_with_a_number_matches_mysqlclient(
    readonly_db, options, charset, params
):
    # when: a bare `X'31'` would be the number 49 on MySQL
    ours, reference = await comparison_results({**options, "charset": charset}, params)
    # then
    assert ours == reference == 1


@MODES
@pytest.mark.parametrize("wrap", ["{}", "{}'", "{}\\'x"], ids=["alone", "quote", "backslash-quote"])
@pytest.mark.parametrize(
    ("charset", "text"),
    [
        ("sjis", "\u00a5"),
        ("ujis", "\u00a5"),
        ("sjis", "\u8868"),
        ("cp932", "\u8868"),
        ("gbk", "\u7e17"),
        ("big5", "\u529f"),
    ],
    ids=["sjis-yen", "ujis-yen", "sjis-5c", "cp932-5c", "gbk-5c", "big5-5c"],
)
async def test_text_whose_encoding_contains_a_backslash_byte_reads_back_like_mysqlclient(
    readonly_db, options, charset, text, wrap
):
    # when
    ours, reference = await text_selected_back({**options, "charset": charset}, wrap.format(text))
    # then
    assert ours == reference


@MODES
@VALUES
async def test_bytes_round_trip_verbatim(django_db_setup, options, value):
    # when
    result = await selected_back(options, value)
    # then
    assert result == value
    assert type(result) is bytes


@MODES
@VALUES
async def test_stored_bytes_read_back_like_mysqlclient_reads_them(binary_table, options, value):
    # when
    ours = await stored_and_read_back(options, binary_table, value)
    reference = await stored_and_read_back_by_mysqlclient(options, binary_table, value)
    # then
    assert ours == reference
    assert type(ours[0]) is type(reference[0])


@MODES
@pytest.mark.parametrize(
    "value",
    [bytearray(TRICKY), memoryview(TRICKY)],
    ids=["bytearray", "memoryview"],
)
async def test_bytearray_and_memoryview_round_trip_as_bytes(django_db_setup, options, value):
    # when
    result = await selected_back(options, value)
    # then
    assert result == TRICKY


@MODES
async def test_a_named_dict_parameter_round_trips(django_db_setup, options):
    # when
    result = await selected_back(options, TRICKY, as_dict=True, sql="SELECT %(a)s")
    # then
    assert result == TRICKY


@pytest.mark.parametrize("charset", ["utf8mb4", "latin1"])
async def test_a_blob_that_fits_the_packet_limit_only_without_hex_doubling_is_stored(
    binary_table, charset
):
    # when
    length = await big_blob_stored_length(binary_table, charset)
    # then
    assert length == BIG_BLOB_SIZE


async def test_an_injection_attempt_returns_the_bytes_verbatim_under_no_backslash_escapes(
    django_db_setup,
):
    # when
    result = await selected_back(NO_BACKSLASH_ESCAPES, INJECTION)
    # then
    assert result == INJECTION


@MODES
@VALUES
async def test_bytes_are_stored_in_blob_and_varbinary_columns(binary_table, options, value):
    # when
    blob, varbinary = await stored_and_read_back(options, binary_table, value)
    # then
    assert (blob, varbinary) == (value, value)


@MODES
async def test_execute_many_stores_every_bytes_value(binary_table, options):
    # when
    stored = await stored_by_execute_many(options, binary_table, [TRICKY, b"", INJECTION])
    # then
    assert stored == [TRICKY, b"", INJECTION]
