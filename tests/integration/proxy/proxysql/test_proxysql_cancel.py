"""Cancellation, KILL and lost sessions behind ProxySQL (docs/proxy-measurements.md, ProxySQL)."""

from __future__ import annotations

import pytest
from django.db import OperationalError

from tests.support.backends import PROXYSQL_ONLY
from tests.support.proxysql import (
    cancel_a_statement,
    close_inside_a_transaction,
    kill_through_the_proxy,
    lose_the_thread,
    open_with_kill_on_cancel,
    proxy_variables,
)

pytestmark = [PROXYSQL_ONLY, pytest.mark.usefixtures("django_db_setup")]


@pytest.mark.parametrize(
    "transactional", [pytest.param(False, id="autocommit"), pytest.param(True, id="transaction")]
)
async def test_a_cancelled_statement_is_stopped_by_the_proxy(scratch, transactional):
    # when
    seen = await cancel_a_statement(scratch, transactional=transactional)
    # then
    assert (seen.stopped, seen.thread_lives, seen.client_kept) == (True, False, False)
    assert seen.written == (int(transactional), 0)


@pytest.mark.parametrize(
    "transactional", [pytest.param(False, id="autocommit"), pytest.param(True, id="transaction")]
)
async def test_a_cancelled_statement_runs_on_when_the_proxy_does_not_kill(scratch, transactional):
    # when
    async with proxy_variables(kill_backend_connection_when_disconnect="false"):
        seen = await cancel_a_statement(scratch, transactional=transactional)
    # then
    assert (seen.stopped, seen.client_kept) == (False, False)
    assert seen.written == (int(transactional), 0)


async def test_a_kill_of_the_servers_thread_does_not_reach_it_and_reports_success():
    # when
    seen = await kill_through_the_proxy("thread")
    # then
    assert (seen.error, seen.target_lives) == ("ok", True)


async def test_a_kill_of_the_clients_id_ends_that_client():
    # when
    seen = await kill_through_the_proxy("client")
    # then
    assert (seen.error, seen.target_lives) == ("ok", False)


@pytest.mark.parametrize(
    "multiplexing", [pytest.param("true", id="on"), pytest.param("false", id="off")]
)
async def test_kill_on_cancel_turns_itself_off(multiplexing):
    # when
    async with proxy_variables(multiplexing=multiplexing):
        seen = await open_with_kill_on_cancel()
    # then
    assert (seen.enabled, seen.sent, len(seen.warnings)) == (False, 0, 1)
    assert "as behind a proxy" in seen.warnings[0]


async def test_a_thread_lost_while_idle_is_replaced_unseen():
    # when
    seen = await lose_the_thread("idle")
    # then
    assert (seen.error, seen.client_connected) == (None, True)


@pytest.mark.parametrize("when", ["statement", "commit"])
async def test_a_thread_lost_in_a_transaction_is_a_disconnect(when):
    # when
    seen = await lose_the_thread(when)
    # then
    assert isinstance(seen.error, OperationalError)
    assert (seen.disconnect, seen.client_connected) == (True, False)


async def test_a_client_gone_in_a_transaction_is_rolled_back_and_its_thread_reused(scratch):
    # when
    seen = await close_inside_a_transaction(scratch)
    # then
    assert (seen.written, seen.reused) == ((1, 0), True)
