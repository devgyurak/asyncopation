"""The proxy under test is the one docs/proxy-measurements.md records (issue #89)."""

from tests.support.backends import PROXY_ONLY
from tests.support.proxy import (
    database_major_version,
    dockerfile_pgbouncer_version,
    installed_psycopg,
    leave_a_released_server,
    release_proxy_servers,
    running_pgbouncer_version,
    server_connections_to_test_database,
    startup_options_refusal,
)

pytestmark = PROXY_ONLY

# The versions docs/proxy-measurements.md records (Setup). An upgrade fails these tests on purpose:
# re-run `make test-proxy`, then update the record's rows and these constants.
RECORDED_PGBOUNCER = "1.26.1"
RECORDED_PSYCOPG = ("3.3.9", 180006, "binary", "3.3.3")  # psycopg, libpq, impl, psycopg_pool


async def test_the_running_pgbouncer_is_the_dockerfile_version(readonly_db):
    # when: a stale image (built before a version bump) would measure another PgBouncer
    running = await running_pgbouncer_version()
    # then
    assert running == dockerfile_pgbouncer_version()


def test_the_dockerfile_builds_the_recorded_pgbouncer():
    # when: a Dockerfile bump alone would leave the record's version stale
    built = dockerfile_pgbouncer_version()
    # then
    assert built == RECORDED_PGBOUNCER


async def test_the_database_is_postgresql_17(readonly_db):
    # when: which parameters PostgreSQL reports, and so PgBouncer tracks, depends on its version
    major = await database_major_version()
    # then
    assert major == 17


def test_the_installed_psycopg_is_the_recorded_one():
    # when: the measured messages and protocol behaviour are psycopg's and libpq's
    installed = installed_psycopg()
    # then: an upgrade sends the record back for review (docs/proxy-measurements.md, Setup)
    assert installed == RECORDED_PSYCOPG


async def test_a_startup_options_parameter_is_refused(readonly_db):
    # when: what the admin helpers send for their lock_timeout (they connect directly instead)
    refusal = await startup_options_refusal("-c lock_timeout=5s")
    # then
    assert "unsupported startup parameter in options" in refusal


def test_releasing_the_proxy_servers_leaves_none_to_the_test_database(django_db_setup):
    # given: a client ran a statement and closed; PgBouncer keeps its server connection
    leave_a_released_server()
    before = server_connections_to_test_database()
    # when: what django_db_setup's teardown runs at the end of every run behind a proxy
    release_proxy_servers()
    left = server_connections_to_test_database()
    # then: the test database can be dropped right after the run
    assert before >= 1
    assert left == 0
