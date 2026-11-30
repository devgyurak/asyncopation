"""The proxy under test is the one docs/proxy-measurements.md records (issue #89)."""

from tests.support.backends import PROXY_ONLY
from tests.support.proxy import dockerfile_pgbouncer_version, running_pgbouncer_version

pytestmark = PROXY_ONLY


async def test_the_running_pgbouncer_is_the_dockerfile_version(readonly_db):
    # when: a stale image (built before a version bump) would measure another PgBouncer
    running = await running_pgbouncer_version()
    # then
    assert running == dockerfile_pgbouncer_version()
