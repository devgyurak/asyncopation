"""The README examples must run as written."""

import asyncopation
from tests.support.readme import compile_errors, names_imported_from, run_snippets, section_snippets

SECTION = "Testing upper layers without a database"
AFETCH_SECTION = "Loading relations: `afetch()` (PostgreSQL)"


def test_recording_driver_section_has_a_python_snippet():
    # when
    snippets = section_snippets(SECTION)
    # then
    assert len(snippets) >= 1


def test_recording_driver_snippets_run_as_written():
    # given
    snippets = section_snippets(SECTION)
    # when
    result = run_snippets(snippets)
    # then
    assert result.error is None


def test_the_afetch_section_snippets_compile():
    # given: they need a model and a database, so they are compiled, not run
    snippets = section_snippets(AFETCH_SECTION)
    # when
    errors = compile_errors(snippets)
    # then
    assert len(snippets) >= 1
    assert errors == []


def test_the_afetch_section_imports_names_the_package_exports():
    # given
    names = names_imported_from(section_snippets(AFETCH_SECTION), "asyncopation")
    # when
    missing = sorted(set(names) - set(asyncopation.__all__))
    # then
    assert names != []
    assert missing == []
