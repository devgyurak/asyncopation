"""The measuring part of bench/external_wait.py: processes of their own that read the test database."""

import pytest
from django.db import connection

from bench.external_wait import measure
from harness.settings import PROXY, VENDOR

pytestmark = [
    pytest.mark.skipif(VENDOR != "postgresql", reason="the script is for PostgreSQL only"),
    pytest.mark.skipif(PROXY is not None, reason="the script reads the port of the database"),
]


@pytest.fixture
def database(readonly_db):
    return connection.settings_dict["NAME"]


def test_django_opens_a_connection_per_request(database):
    # when
    measured = measure(
        "asgi-core", requests=4, wait=0.5, bursts=1, connections=2, database=database
    )
    # then
    assert measured["connections"] == 4


def test_requests_wait_for_the_connections_of_django_s_pool(database):
    # when: four requests for two connections, so two rounds
    measured = measure(
        "asgi-core-pool", requests=4, wait=0.5, bursts=1, connections=2, database=database
    )
    # then
    assert measured["connections"] == 2
    assert measured["seconds"] >= 1.0


def test_asyncopation_gives_the_connection_back_before_the_wait(database):
    # when: requests that kept the only connection would need four rounds of two seconds
    measured = measure(
        "asyncopation", requests=4, wait=2, bursts=1, connections=1, database=database
    )
    # then
    assert measured["connections"] == 1
    assert 2 <= measured["seconds"] < 8
