"""How each config of the load benchmark connects, and which rows count as a result (bench/run.py)."""

import os
from argparse import Namespace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

import httpx
import pytest

from bench.compare import compare
from bench.run import (
    CONFIGS,
    commit,
    cool_down,
    k6_command,
    k6_result,
    main_async,
    outcome,
    run_one,
    server_command,
    server_env,
    unavailable,
)
from tests.support.bench_settings import noio_rows, server_database

ROW = {
    "config": "wsgi",
    "scenario": "single",
    "status": "ok",
    "p95_ms": 1.0,
    "rps": 1.0,
    "db_conn_peak": 1,
}
POOL = {"min_size": 1, "max_size": 7}
ORACLE_POOL = {"min": 1, "max": 7}  # the names of python-oracledb


@pytest.mark.parametrize(
    ("config", "vendor", "conn_max_age", "django_pool", "own_pool"),
    [
        pytest.param("wsgi", "postgresql", 600, None, None, id="wsgi"),
        pytest.param("asgi-core", "postgresql", 0, None, None, id="core"),
        pytest.param("asgi-core-pool", "postgresql", 0, POOL, None, id="core-pool"),
        pytest.param("asyncopation", "postgresql", 0, POOL, None, id="asyncopation"),
        pytest.param("asgi-core", "mysql", 0, None, None, id="core-mysql"),
        pytest.param("asyncopation", "mysql", 0, None, POOL, id="asyncopation-mysql"),
        pytest.param("asyncopation-django-asgi", "mysql", 0, None, POOL, id="django-asgi-mysql"),
        pytest.param("asgi-core", "oracle", 0, None, None, id="core-oracle"),
        pytest.param("asgi-core-pool", "oracle", 0, ORACLE_POOL, POOL, id="core-pool-oracle"),
        pytest.param("asyncopation", "oracle", 0, ORACLE_POOL, POOL, id="asyncopation-oracle"),
    ],
)
def test_a_config_keeps_or_pools_its_connections(
    config, vendor, conn_max_age, django_pool, own_pool
):
    # when
    database = server_database(config, vendor, connections=7)
    # then
    assert database == {
        "conn_max_age": conn_max_age,
        "django_pool": django_pool,
        "own_pool": own_pool,
    }


@pytest.mark.parametrize(
    ("config", "handler"),
    [
        ("asgi-core", "django"),
        ("asgi-core-pool", "django"),
        ("asyncopation", "ours"),
        ("asyncopation-django-asgi", "django"),
    ],
)
def test_only_the_asyncopation_config_has_our_asgi_handler(config, handler):
    # when
    env = server_env(config, connections=7)
    # then
    assert env["ASYNCOPATION_ASGI_HANDLER"] == handler


def test_the_two_asyncopation_configs_differ_in_the_handler_only():
    # given
    options = {"host": "h", "port": 1, "workers": 2, "connections": 7}
    # when
    ours, django = "asyncopation", "asyncopation-django-asgi"
    # then: the same views and the same server
    assert CONFIGS[ours][0] == CONFIGS[django][0]
    assert server_command(ours, **options) == server_command(django, **options)


def test_only_django_s_pool_is_unavailable_and_only_on_mysql():
    # when
    reasons = (
        unavailable("asgi-core-pool", "mysql"),
        unavailable("asgi-core-pool", "mariadb"),
        unavailable("asgi-core-pool", "postgresql"),
        unavailable("asgi-core-pool", "oracle"),
        unavailable("asgi-core", "mysql"),
    )
    # then
    none = "Django has no connection pool for MySQL / MariaDB"
    assert reasons == (none, none, None, None, None)


@pytest.mark.parametrize(
    ("error_rate", "status"),
    [
        pytest.param(0.0, "ok", id="none"),
        pytest.param(0.001, "ok", id="at-the-limit"),
        pytest.param(0.0011, "failed-requests", id="above"),
    ],
)
def test_a_row_with_failed_requests_is_no_result(error_rate, status):
    # when
    row = outcome({"p50_ms": 1.0, "error_rate": error_rate})
    # then
    assert (row["status"], row["p50_ms"]) == (status, 1.0)


@pytest.mark.parametrize("config", ["wsgi", "asgi-core-pool", "asyncopation"])
def test_a_config_that_keeps_its_connections_needs_no_cool_down(config):
    # when / then
    assert cool_down(config) == 0


@pytest.mark.parametrize(("platform", "time_wait"), [("darwin", 30), ("linux", 60)])
def test_a_connection_per_request_needs_its_ports_back(platform, time_wait):
    # when / then
    assert cool_down("asgi-core", platform) > time_wait


async def test_the_runner_cools_down_after_each_row(monkeypatch):
    # given
    slept = AsyncMock()
    monkeypatch.setattr("bench.run.asyncio", Mock(sleep=slept))
    monkeypatch.setattr("bench.run.run_one", AsyncMock(return_value={}))
    args = Namespace(configs="asgi-core,wsgi", scenarios="single")
    # when
    await main_async(args, (1, 2))
    # then
    assert slept.await_args_list == [call(cool_down("asgi-core")), call(0)]


@pytest.mark.parametrize("returncode", [0, 1])
def test_a_k6_run_without_a_result_is_an_error_row(tmp_path, returncode):
    # when
    row = k6_result(returncode, tmp_path / "not-written.json")
    # then
    assert row["status"] == "error"


async def test_a_server_that_does_not_answer_is_an_error_row(monkeypatch, tmp_path):
    # given: it starts, and drops the first request
    monkeypatch.setattr("bench.run.RESULTS", tmp_path)
    monkeypatch.setattr("bench.run.server_command", lambda *args, **kwargs: ["this"])
    monkeypatch.setattr("bench.run.wait_healthy", AsyncMock())
    refused = AsyncMock(side_effect=httpx.ConnectError("refused"))
    monkeypatch.setattr("bench.run.httpx.AsyncClient.request", refused)
    args = Namespace(vendor="mysql", port=1, workers=1, connections=1)
    # when
    row = await run_one("wsgi", "single", args, (1, 2))
    # then
    assert (row["status"], row["reason"].split(":")[0]) == ("error", "the server did not answer")


async def test_a_server_that_exits_is_an_error_row(monkeypatch, tmp_path):
    # given
    monkeypatch.setattr("bench.run.RESULTS", tmp_path)
    monkeypatch.setattr("bench.run.server_command", lambda *args, **kwargs: ["no_such_module"])
    args = Namespace(vendor="mysql", port=1, workers=1, connections=1)
    # when
    row = await run_one("wsgi", "single", args, (1, 2))
    # then
    assert (row["status"], row["reason"]) == (
        "error",
        "server did not start: server exited with 1",
    )


def test_a_result_says_which_commit_was_measured(monkeypatch):
    # given
    git = Mock(return_value=Mock(stdout="0123456789+\n"))
    monkeypatch.setattr("bench.run.subprocess", Mock(run=git))
    # when / then
    assert commit() == "0123456789+"


def test_without_git_a_result_names_no_commit(monkeypatch):
    # given
    monkeypatch.setattr("bench.run.subprocess", Mock(run=Mock(return_value=Mock(stdout=""))))
    # when / then
    assert commit() is None


def test_k6_writes_its_summary_as_the_user_of_the_runner(monkeypatch):
    # given: no k6 on the PATH
    monkeypatch.setattr("bench.run.shutil.which", lambda name: None)
    # when
    command = k6_command({}, Path("k6.json"))
    # then: the user of the image cannot write to a bind mount on Linux
    assert command[command.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    assert command.index("--user") < command.index("k6")


def test_wsgi_has_as_many_threads_as_the_pools_have_connections():
    # when
    command = server_command("wsgi", host="h", port=1, workers=2, connections=7)
    # then: a thread keeps one connection
    assert command[command.index("--threads") + 1] == "7"


@pytest.mark.parametrize(
    ("head", "line", "regressed"),
    [
        pytest.param(
            [{**ROW, "status": "failed-requests"}],
            "| wsgi/single | status | ok | failed-requests | | REGRESSION |",
            True,
            id="failed",
        ),
        pytest.param([], "| wsgi/single | status | ok | not run | |  |", False, id="not-run"),
    ],
)
def test_a_row_that_is_no_longer_ok_is_a_regression(head, line, regressed):
    # when
    lines, failed = compare(
        {"kind": "load", "results": [ROW]}, {"kind": "load", "results": head}, 0.1
    )
    # then
    assert (lines[-1], failed) == (line, regressed)


@pytest.mark.parametrize("impl", ["getconn", "driver"])
async def test_the_mysql_driver_runs_on_the_fake_pool_of_its_benchmark(impl):
    # when
    rows = await noio_rows(impl)
    # then
    assert len(rows) == 1
