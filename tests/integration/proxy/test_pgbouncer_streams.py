"""Streams (server-side cursors) behind PgBouncer (issue #89).

`stream_after_hop`: the driver opens a stream and reads its first chunk, another client holds
the server connection, the driver reads the rest. In autocommit the stream's cursor is `WITH HOLD`
(as in Django), so each FETCH is its own transaction.
"""

import pytest

from tests.support.backends import (
    PGBOUNCER_ONLY,
    PGBOUNCER_SESSION_ONLY,
    PGBOUNCER_TRANSACTION_ONLY,
)
from tests.support.proxy import StreamHop, stream_after_hop

pytestmark = PGBOUNCER_ONLY

VARIANTS = pytest.mark.parametrize(
    ("server_side_cursors", "transactional"),
    [
        pytest.param(True, False, id="server-cursor-autocommit"),
        pytest.param(True, True, id="server-cursor-transaction"),
        pytest.param(False, False, id="disabled-autocommit"),
        pytest.param(False, True, id="disabled-transaction"),
    ],
)


@VARIANTS
@PGBOUNCER_SESSION_ONLY
async def test_session_mode_streams_read_their_own_rows(
    readonly_db, server_side_cursors, transactional
):
    # when
    outcome = await stream_after_hop(
        server_side_cursors=server_side_cursors, transactional=transactional
    )
    # then
    assert outcome == StreamHop("correct", "ok", moved=False)


@pytest.mark.parametrize("impostor", ["same-name", "counter-only"])
@PGBOUNCER_SESSION_ONLY
async def test_session_mode_a_cursor_of_another_client_does_not_matter(readonly_db, impostor):
    # when
    outcome = await stream_after_hop(
        server_side_cursors=True, transactional=False, impostor=impostor
    )
    # then: the other client's cursor is untouched (the holder never got the stream's server)
    assert outcome == StreamHop("correct", "ok", moved=False, impostor_cursor_left=1)


@pytest.mark.parametrize(
    ("server_side_cursors", "transactional", "expected"),
    [
        pytest.param(
            True, True, StreamHop("correct", "ok", moved=False), id="server-cursor-transaction"
        ),
        pytest.param(
            False, False, StreamHop("correct", "ok", moved=True), id="disabled-autocommit"
        ),
        pytest.param(
            False, True, StreamHop("correct", "ok", moved=False), id="disabled-transaction"
        ),
    ],
)
@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_streams_that_need_no_held_cursor_read_their_own_rows(
    readonly_db, server_side_cursors, transactional, expected
):
    # when
    outcome = await stream_after_hop(
        server_side_cursors=server_side_cursors, transactional=transactional
    )
    # then: inside a transaction the cursor stays on one server connection; without server-side
    # cursors the first statement read every row (and the next one may run elsewhere)
    assert outcome == expected


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_a_held_cursor_is_missing_after_a_server_hop(readonly_db):
    # when
    outcome = await stream_after_hop(server_side_cursors=True, transactional=False)
    # then: the FETCH lands on another server connection, where the cursor does not exist; the
    # CLOSE fails there too, the driver swallows it in autocommit (it still tracks the cursor for
    # the release to retry), and the cursor stays on the server connection it was declared on
    assert outcome == StreamHop(
        "ProgrammingError",
        "ok",
        moved=True,
        left_on_first_server=1,
        still_tracked=True,
        impostor_cursor_left=None,
    )


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_a_same_named_cursor_elsewhere_is_read_silently(readonly_db):
    # when: another client has a held cursor with the stream's own name on the other server
    # connection (a forced collision: names carry a per-process token)
    outcome = await stream_after_hop(
        server_side_cursors=True, transactional=False, impostor="same-name"
    )
    # then: silently wrong - the stream returns the other cursor's rows, its CLOSE closes the
    # other client's cursor, and its own cursor stays on the first server connection
    assert outcome == StreamHop(
        "wrong:[('mine', 1), ('mine', 2), ('theirs', 101), ('theirs', 102), ('theirs', 103), "
        "('theirs', 104), ('theirs', 105), ('theirs', 106)]",
        "ok",
        moved=True,
        left_on_first_server=1,
        still_tracked=False,
        impostor_cursor_left=0,
    )


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_another_process_counter_name_is_not_read(readonly_db):
    # when: another process's cursor carries the name the stream would have had before issue
    # #89 (`_asyncopation_curs_<n>`, the per-process counter alone)
    outcome = await stream_after_hop(
        server_side_cursors=True, transactional=False, impostor="counter-only"
    )
    # then: the process token keeps the names apart - an error instead of the other's rows, and
    # the other process's cursor is left alone
    assert outcome == StreamHop(
        "ProgrammingError",
        "ok",
        moved=True,
        left_on_first_server=1,
        still_tracked=True,
        impostor_cursor_left=1,
    )
