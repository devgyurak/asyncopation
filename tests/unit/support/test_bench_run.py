"""How each config of the load benchmark connects, and which rows count as a result (bench/run.py)."""

import pytest

from bench.run import outcome, unavailable
from tests.support.bench_settings import server_database

POOL = {"min_size": 1, "max_size": 7}


@pytest.mark.parametrize(
    ("config", "vendor", "conn_max_age", "django_pool", "own_pool"),
    [
        pytest.param("wsgi", "postgresql", 600, None, None, id="wsgi"),
        pytest.param("asgi-core", "postgresql", 0, None, None, id="core"),
        pytest.param("asgi-core-pool", "postgresql", 0, POOL, None, id="core-pool"),
        pytest.param("asyncopation", "postgresql", 0, POOL, None, id="asyncopation"),
        pytest.param("asgi-core", "mysql", 0, None, None, id="core-mysql"),
        pytest.param("asyncopation", "mysql", 0, None, POOL, id="asyncopation-mysql"),
    ],
)
def test_a_config_connects_as_django_s_documentation_recommends(
    config, vendor, conn_max_age, django_pool, own_pool
):
    # when
    database = server_database(config, vendor, pool_size=7)
    # then
    assert database == {
        "conn_max_age": conn_max_age,
        "django_pool": django_pool,
        "own_pool": own_pool,
    }


def test_only_django_s_pool_is_unavailable_and_only_without_postgresql():
    # when
    reasons = (
        unavailable("asgi-core-pool", "mysql"),
        unavailable("asgi-core-pool", "postgresql"),
        unavailable("asgi-core", "mysql"),
    )
    # then
    assert reasons == ("Django has no connection pool for MySQL / MariaDB", None, None)


@pytest.mark.parametrize(
    ("error_rate", "status"),
    [
        pytest.param(0.0, "ok", id="none"),
        pytest.param(0.001, "ok", id="at-the-limit"),
        pytest.param(0.0011, "errors", id="above"),
    ],
)
def test_a_row_with_failed_requests_is_no_result(error_rate, status):
    # when
    row = outcome({"p50_ms": 1.0, "error_rate": error_rate})
    # then
    assert (row["status"], row["p50_ms"]) == (status, 1.0)
