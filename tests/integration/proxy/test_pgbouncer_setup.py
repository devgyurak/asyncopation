"""The proxy under test is the one docs/proxy-measurements.md records (issue #89)."""

from tests.support.backends import PROXY_ONLY
from tests.support.proxy import (
    dockerfile_pgbouncer_version,
    release_proxy_servers,
    running_pgbouncer_version,
    server_connections_to_test_database,
    startup_options_refusal,
)

pytestmark = PROXY_ONLY


async def test_the_running_pgbouncer_is_the_dockerfile_version(readonly_db):
    # when: a stale image (built before a version bump) would measure another PgBouncer
    running = await running_pgbouncer_version()
    # then
    assert running == dockerfile_pgbouncer_version()


async def test_a_startup_options_parameter_is_refused(readonly_db):
    # when: what the admin helpers send for their lock_timeout (they connect directly instead)
    refusal = await startup_options_refusal("-c lock_timeout=5s")
    # then
    assert "unsupported startup parameter in options" in refusal


def test_releasing_the_proxy_servers_leaves_none_to_the_test_database(django_db_setup):
    # given: what django_db_setup's teardown runs at the end of every run behind a proxy
    release_proxy_servers()
    # when
    left = server_connections_to_test_database()
    # then: the test database can be dropped right after the run
    assert left == 0
