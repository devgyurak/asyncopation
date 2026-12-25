"""The benchmark of requests that wait for another service (bench/external_wait.py)."""

import json
import sys
from unittest.mock import AsyncMock, Mock, call

import pytest
from django.test import RequestFactory

from bench import external_wait
from bench.run import server_env
from harness.catalog.models import Book


@pytest.mark.parametrize(
    ("view", "manager"),
    [
        pytest.param(external_wait.core, "objects", id="django"),
        pytest.param(external_wait.aopt, "aobjects", id="asyncopation"),
    ],
)
async def test_a_request_waits_between_two_queries(view, manager, monkeypatch):
    # given
    steps = Mock()
    steps.acount = AsyncMock(return_value=100)
    steps.sleep = AsyncMock()
    monkeypatch.setattr(Book, manager, steps)
    monkeypatch.setattr(external_wait, "asyncio", Mock(sleep=steps.sleep))
    request = RequestFactory().get("/", {"wait": "1.5"})
    # when
    response = await view(request)
    # then
    assert steps.mock_calls == [call.acount(), call.sleep(1.5), call.acount()]
    assert response.content == b"100"


@pytest.mark.parametrize("config", ["asgi-core", "asgi-core-pool", "asyncopation"])
def test_a_measurement_runs_with_the_environment_of_its_config(config, monkeypatch):
    # given
    result = {"connections": 5, "seconds": 1.1, "peaks": [4, 5]}
    run = Mock(return_value=Mock(stdout=f"a line before\n{json.dumps(result)}\n"))
    monkeypatch.setattr(external_wait.subprocess, "run", run)
    # when
    measured = external_wait.measure(config, requests=50, wait=1.0, bursts=2, connections=7)
    # then
    assert measured == result
    assert run.call_args.args[0][3:] == [
        *("--child", config, "--requests", "50", "--wait", "1.0", "--bursts", "2")
    ]
    assert run.call_args.kwargs["env"] == server_env(config, 7)


def test_every_run_starts_with_another_config(monkeypatch):
    # given
    measure = Mock(return_value={"connections": 5, "seconds": 1.1, "peaks": [5]})
    monkeypatch.setattr(external_wait, "measure", measure)
    monkeypatch.setattr(external_wait, "ensure_bench_db", Mock())
    monkeypatch.setattr(sys, "argv", ["bench.external_wait", "--runs", "3"])
    monkeypatch.delenv("ASYNCOPATION_DB_PROXY", raising=False)
    monkeypatch.setenv("ASYNCOPATION_DB", "postgresql")
    same = {"requests": 50, "wait": 1.0, "bursts": 3, "connections": 10}
    # when
    external_wait.main()
    # then
    assert measure.call_args_list == [
        call("asgi-core", **same),
        call("asgi-core-pool", **same),
        call("asyncopation", **same),
        call("asgi-core-pool", **same),
        call("asyncopation", **same),
        call("asgi-core", **same),
        call("asyncopation", **same),
        call("asgi-core", **same),
        call("asgi-core-pool", **same),
    ]


def test_the_table_has_the_median_and_the_range():
    # given
    runs = [
        {"connections": 6, "seconds": 1.3},
        {"connections": 4, "seconds": 1.0},
        {"connections": 5, "seconds": 1.1},
    ]
    # when
    table = external_wait.render({"asyncopation": runs})
    # then
    assert table.splitlines()[-1] == "| asyncopation | 5 (4-6) | 1.10 (1.00-1.30) |"


@pytest.mark.parametrize(
    ("variable", "value", "message"),
    [
        pytest.param("ASYNCOPATION_DB", "mysql", "PostgreSQL only", id="mysql"),
        pytest.param("ASYNCOPATION_DB_PROXY", "pgbouncer-session", "directly", id="proxy"),
    ],
)
def test_it_refuses_what_it_cannot_measure(variable, value, message, monkeypatch):
    # given
    seed = Mock()
    monkeypatch.setattr(external_wait, "ensure_bench_db", seed)
    monkeypatch.setattr(external_wait, "measure", Mock())
    monkeypatch.setattr(sys, "argv", ["bench.external_wait"])
    monkeypatch.delenv("ASYNCOPATION_DB_PROXY", raising=False)
    monkeypatch.setenv(variable, value)
    # when
    with pytest.raises(SystemExit, match=message):
        external_wait.main()
    # then
    seed.assert_not_called()
