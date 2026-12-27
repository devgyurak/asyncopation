"""Run sample tests with Django's runner and write their outcomes: ``python -m tests.support.rollback.django_run
<report> <processes> <label>...``. ``runs.py`` starts it."""

from __future__ import annotations

import json
import multiprocessing
import sys
from pathlib import Path
from typing import Any

import django
from django.conf import settings
from django.test.runner import (
    DiscoverRunner,
    iter_test_cases,  # ty: ignore[missing-module-member] - missing from django-types
)


class Runner(DiscoverRunner):
    outcomes: dict[str, str]

    def run_suite(self, suite: Any, **kwargs: Any) -> Any:
        self.outcomes = {_short(test.id()): "passed" for test in iter_test_cases(suite)}
        result = super().run_suite(suite, **kwargs)
        for test, text in [*result.failures, *result.errors]:
            self._record(test.id(), text)
        for test, _ in result.skipped:
            self._record(test.id(), "skipped")
        return result

    def _record(self, test: str, text: str) -> None:
        if test.startswith("setUpClass ("):  # none of its tests has run
            name = _short(test.removeprefix("setUpClass (").removesuffix(")"))
            for known in self.outcomes:
                if known.partition(".")[0] == name:
                    self.outcomes[known] = text
            return
        self.outcomes[_short(test)] = text


def _short(test: str) -> str:
    return test.partition("sample_cases.")[2] or test


def main() -> None:
    report, processes, *labels = sys.argv[1:]
    parallel = int(processes)
    if parallel:
        multiprocessing.set_start_method("spawn")
        # Of its own, and dropped afterwards: a database that is in use cannot be cloned.
        settings.DATABASES["default"]["TEST"]["NAME"] = "test_asyncopation_parallel"
    django.setup()
    runner = Runner(keepdb=not parallel, interactive=False, verbosity=1, parallel=parallel or 1)
    runner.run_tests(labels)
    Path(report).write_text(json.dumps(runner.outcomes))


if __name__ == "__main__":
    main()
