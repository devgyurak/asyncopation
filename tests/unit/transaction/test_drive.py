"""`drive`: the control loop of `async_atomic` on a pinned executor (ADR-0011 Decision 3). The
throw / close / note contract it shares with `run_core` is in `test_runner_contract.py`."""

import pytest

from tests.support.transaction.unit_drive import drive_one, drive_with_an_open_stream


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("begin", [("begin", None)], id="begin"),
        pytest.param("commit", [("commit", None)], id="commit"),
        pytest.param("rollback", [("rollback", None)], id="rollback"),
        pytest.param("savepoint", [("savepoint", "s_x1")], id="savepoint"),
        pytest.param("release", [("release_savepoint", "s_x1")], id="release"),
        pytest.param("rollback_to", [("rollback_to_savepoint", "s_x1")], id="rollback-to"),
    ],
)
async def test_drive_serves_each_control_request_with_its_passthrough(execenv, name, expected):
    # when
    driven = await drive_one(execenv, name)
    # then
    assert driven.error is None
    assert driven.logged == expected


async def test_drive_returns_the_value_of_the_core(execenv):
    # when
    driven = await drive_one(execenv, "savepoint")
    # then
    assert driven.result == "served"


@pytest.mark.parametrize("name", ["commit", "release", "rollback_to", "rollback"])
async def test_drive_closes_an_open_stream_before_the_closing_statement(execenv, name):
    # when
    driven = await drive_with_an_open_stream(execenv, name)
    # then
    assert (driven.result, driven.error, driven.stream_closed) == ("served", None, True)


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        pytest.param("commit", "commit", id="commit"),
        pytest.param("release", "release_savepoint", id="release"),
        pytest.param("rollback_to", "rollback_to_savepoint", id="rollback-to"),
    ],
)
async def test_drive_sends_the_closing_statement_once_the_stream_is_closed(execenv, name, kind):
    # when
    driven = await drive_with_an_open_stream(execenv, name)
    # then
    assert driven.kinds == ["begin", "stream", kind]


@pytest.mark.parametrize("name", ["commit", "release", "rollback_to"])
async def test_drive_throws_a_failed_stream_close_into_the_core_as_the_request_failure(
    execenv, name
):
    # when
    driven = await drive_with_an_open_stream(execenv, name, close_fails=True)
    # then
    assert driven.result == "caught ValueError: stream close failed"


@pytest.mark.parametrize("name", ["commit", "release", "rollback_to"])
async def test_drive_does_not_send_the_statement_whose_stream_close_failed(execenv, name):
    # when
    driven = await drive_with_an_open_stream(execenv, name, close_fails=True)
    # then
    assert driven.kinds == ["begin", "stream"]
