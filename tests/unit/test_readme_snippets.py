"""The examples, links and names of the README and the user guide (docs/guide)."""

import pytest

import asyncopation
import asyncopation.connection
import asyncopation.testing
from tests.support.readme import (
    GUIDE,
    PAGE_NAMES,
    broken_links,
    compile_errors,
    names_imported_from,
    names_missing_from_the_reference,
    page_snippets,
    run_snippets,
    section_snippets,
)

SECTION = "Testing upper layers without a database"


def test_recording_driver_snippets_run_as_written():
    # given
    snippets = section_snippets(SECTION, GUIDE / "testing.md")
    # when
    result = run_snippets(snippets)
    # then
    assert len(snippets) >= 1
    assert result.error is None


@pytest.mark.parametrize("page", PAGE_NAMES)
def test_the_snippets_compile(page):
    # when: most need models and a database, so they are compiled, not run
    errors = compile_errors(page_snippets(page))
    # then
    assert errors == []


@pytest.mark.parametrize("page", PAGE_NAMES)
def test_the_snippets_import_names_the_package_exports(page):
    # when
    names = names_imported_from(page_snippets(page), "asyncopation")
    # then
    assert set(names) <= set(asyncopation.__all__)


@pytest.mark.parametrize("page", PAGE_NAMES)
def test_the_links_lead_somewhere(page):
    # when
    broken = broken_links(page)
    # then
    assert broken == []


@pytest.mark.parametrize(
    "module",
    [asyncopation, asyncopation.connection, asyncopation.testing],
    ids=lambda module: module.__name__,
)
def test_the_reference_names_everything_public(module):
    # when
    missing = names_missing_from_the_reference(module)
    # then
    assert missing == []
