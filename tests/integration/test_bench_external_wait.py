"""The measuring part of bench/external_wait.py, against the benchmark database."""

import os

import pytest

from bench.db import ensure_bench_db
from bench.external_wait import measure
from harness.settings import VENDOR

pytestmark = [
    pytest.mark.skipif(VENDOR != "postgresql", reason="Django has a pool on PostgreSQL only"),
    pytest.mark.skipif("ASYNCOPATION_DB_PROXY" in os.environ, reason="reads the database port"),
]


@pytest.fixture(scope="module", autouse=True)
def bench_database():
    ensure_bench_db()


@pytest.mark.parametrize(
    ("config", "peak"),
    [
        pytest.param("asgi-core", 4, id="a-connection-per-request"),
        pytest.param("asgi-core-pool", 2, id="as-many-as-django-s-pool-has"),
    ],
)
def test_django_keeps_a_connection_while_a_request_waits(config, peak):
    # when
    measured = measure(config, requests=4, wait=0.5, bursts=1, connections=2)
    # then
    assert measured["connections"] == peak


def test_django_s_pool_makes_the_other_requests_wait():
    # when: two rounds of two requests
    measured = measure("asgi-core-pool", requests=4, wait=0.5, bursts=1, connections=2)
    # then
    assert measured["seconds"] >= 1.0


def test_asyncopation_gives_the_connection_back_before_the_wait():
    # when: requests that kept their connection would need two rounds of two seconds
    measured = measure("asyncopation", requests=4, wait=2, bursts=1, connections=2)
    # then
    assert measured["connections"] <= 2
    assert 2 <= measured["seconds"] < 4
