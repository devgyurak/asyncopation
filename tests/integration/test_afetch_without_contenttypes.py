"""`afetch()` of a forward foreign key works in a process whose `INSTALLED_APPS` lacks
`django.contrib.contenttypes`, which it never imports (ADR-0010 Decision 2). Needs the asyncmy
driver on MySQL / MariaDB (#70)."""

from django.db import connections

from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.fetch_scripts import afetch_script, database_settings
from tests.support.lifecycle_scripts import run_isolated


@XFAIL_UNTIL_ASYNCMY
async def test_afetch_of_a_forward_foreign_key_works_without_contenttypes(async_env):
    # given
    database = database_settings(connections["default"].settings_dict)
    # when
    ran = run_isolated(afetch_script(database))
    # then
    assert (ran.returncode, ran.stdout) == (0, "Author True\nFalse False")
