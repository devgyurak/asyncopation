"""Run the sample tests in a process of their own, as a project does, and read the outcome of each."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from django.conf import settings
from django.db import connections

from harness.catalog.models import Tag
from tests.support.lifecycle.checks import configure_session
from tests.support.rollback.sample_cases import PREFIX, Passing
from tests.support.seeded import in_sync

ROOT = Path(__file__).resolve().parents[3]
CASES = "tests.support.rollback.sample_cases"
IN_ORDER = (
    "Passing",
    "WithASession",
    "LeavesATask",
    "Failing",
    "FactoryInSetUp",
    "FactoryInSetUpTestData",
    "InAnotherZone",
    "AfterThem",
)


@dataclass(frozen=True)
class Report:
    """The outcome of every test (``passed``, ``skipped``, or the text of its error), by its short name."""

    outcomes: dict[str, str] = field(default_factory=dict)
    output: str = ""

    def problems(self) -> dict[str, str]:
        """The outcomes that are neither ``passed`` nor ``skipped``."""
        return {
            name: text for name, text in self.outcomes.items() if text not in ("passed", "skipped")
        }

    def of(self, name: str) -> str:
        assert name in self.outcomes, (name, self.outcomes, self.output)
        return self.outcomes[name]


def _run(command: list[str], **env: str) -> str:
    """In the settings of this session and on the test database of this process: a worker of pytest-xdist has
    its own. Settings of ``--ds`` that name another one do not take that name over: run them without ``-n``."""
    inherited = {name: value for name, value in os.environ.items() if name != "PYTEST_ADDOPTS"}
    try:
        done = subprocess.run(
            [sys.executable, *command],
            cwd=ROOT,
            env={
                **inherited,
                "DJANGO_SETTINGS_MODULE": settings.SETTINGS_MODULE,
                # Django puts None there on Oracle, which has no test database.
                "ASYNCOPATION_TEST_DB_NAME": settings.DATABASES["default"]["TEST"].get("NAME")
                or "",
                **env,
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=100,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AssertionError(f"still running after 100 s: {exc.output!r}") from exc
    return done.stdout


def _outcomes_of_pytest(report: Path) -> dict[str, str]:
    outcomes = {}
    for case in ET.parse(report).iter("testcase"):
        name = f"{str(case.get('classname')).rpartition('.')[2]}.{case.get('name')}"
        problems = [found for found in case if found.tag in ("failure", "error", "skipped")]
        text = "\n".join((found.get("message") or "") + (found.text or "") for found in problems)
        skipped = any(found.tag == "skipped" for found in problems)
        outcomes[name] = "skipped" if skipped else text or "passed"
    return outcomes


def run_with_django(tmp_path: Path, *classes: str, processes: int = 0) -> Report:
    report = tmp_path / "report.json"
    labels = [f"{CASES}.{name}" for name in classes or IN_ORDER]
    output = _run(["-m", "tests.support.rollback.django_run", str(report), str(processes), *labels])
    assert report.exists(), output
    return Report(json.loads(report.read_text()), output)


def run_with_django_project(tmp_path: Path, *classes: str) -> Report:
    """Run the sample cases with ``tests.support.project_settings`` (ADR-0027 Decision 11)."""
    report = tmp_path / "project-report.json"
    labels = [f"{CASES}.{name}" for name in classes or ("Passing",)]
    output = _run(
        ["-m", "tests.support.rollback.django_run", str(report), "0", *labels],
        **{
            "DJANGO_SETTINGS_MODULE": "tests.support.project_settings",
            "ASYNCOPATION_PROJECT_BASE_SETTINGS": settings.SETTINGS_MODULE,
        },
    )
    assert report.exists(), output
    return Report(json.loads(report.read_text()), output)


def run_with_pytest(tmp_path: Path, module: str, *options: str, **env: str) -> Report:
    """With a configuration of its own, so that none of ours takes part."""
    report = tmp_path / "report.xml"
    ini = tmp_path / "pytest.ini"
    ini.write_text(f"[pytest]\npythonpath = {ROOT}\npython_files = {module}.py\n")
    command = ["-m", "pytest", "-c", str(ini), "--rootdir", str(ROOT), "--noconftest"]
    command += ["--reuse-db", "-p", "no:cacheprovider", f"--junitxml={report}", *options]
    output = _run([*command, f"tests/support/rollback/{module}.py"], **env)
    assert report.exists(), output
    return Report(_outcomes_of_pytest(report), output)


def debugged(name: str) -> list[str]:
    """Run one test with ``debug()``, as ``--pdb`` does, twice: the attributes that it leaves on the instance."""
    configure_session()  # what setUpClass() does
    case = Passing(name)
    before = set(vars(case))
    case.debug()
    case.debug()
    return sorted(set(vars(case)) - before - {"log", "tag", "task"})


async def names_left() -> list[str]:
    """What the run committed."""
    return await in_sync(partial(_names, PREFIX))


def _names(prefix: str) -> list[str]:
    found = Tag.objects.filter(name__startswith=prefix)
    names = list(found.values_list("name", flat=True))
    found.delete()  # a failed run must not spoil the next one
    connections.close_all()
    return names


PASSED = {
    "Passing.test_sees_what_asyncsetup_wrote": "passed",
    "Passing.test_starts_without_the_rows_of_another_test": "passed",
    "Passing.test_runs_on_commit_hooks": "passed",
    "Passing.test_gather": "passed",
    "Passing.test_uses_the_test_database": "passed",
    "Passing.test_ends_a_task_that_was_left_running": "passed",
    "Passing.test_survives_the_lifespan_of_an_application": "passed",
    "Passing.test_is_skipped": "skipped",
    "WithASession.test_of_a_login": "passed",
    "WithASession.test_of_a_request": "passed",
    "WithASession.test_of_a_request_in_another_test": "passed",
    "LeavesATask.test_that_is_in_a_statement": "passed",
    "LeavesATask.test_that_is_in_a_block": "passed",
    "InAnotherZone.test_uses_the_settings_of_the_class": "passed",
    "AfterThem.test_the_settings_of_a_class_are_gone": "passed",
    "AfterThem.test_django_may_write": "passed",
}
"""What a run must say of the tests that do not fail."""
