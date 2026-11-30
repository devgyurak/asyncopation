"""Without `django.contrib.contenttypes` in `INSTALLED_APPS`, `asyncopation.fetch` imports and
`afetch()` dispatches without importing `contenttypes.fields` (ADR-0010 Decision 2)."""

from tests.support.fetch_scripts import import_and_refuse_script
from tests.support.lifecycle_scripts import run_isolated


def test_the_fetch_api_imports_and_dispatches_without_contenttypes():
    # when
    ran = run_isolated(import_and_refuse_script())
    # then
    assert (ran.returncode, ran.stdout) == (0, "TypeError True\nFalse False")
    assert "Traceback" not in ran.stderr
