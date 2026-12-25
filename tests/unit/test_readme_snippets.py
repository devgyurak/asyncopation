"""The examples, links and names of the README and the user guide (docs/guide)."""

import pytest

import asyncopation
import asyncopation.connection
import asyncopation.testing
from tests.support.readme import (
    GUIDE,
    PAGE_NAMES,
    SOURCE_PAGES,
    broken_links,
    code_without_comments,
    compile_errors,
    korean,
    names_missing_from_the_reference,
    page_snippets,
    run_snippets,
    section_snippets,
    snippets_not_in_the_example,
    unknown_imports,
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
    unknown = unknown_imports(page_snippets(page))
    # then
    assert unknown == []


@pytest.mark.parametrize("page", SOURCE_PAGES)
def test_the_translation_has_the_same_code(page):
    # when
    source, translation = code_without_comments(page), code_without_comments(korean(page))
    # then
    assert translation == source


def test_the_code_of_the_api_frameworks_is_that_of_the_tested_example():
    # given
    page = "docs/guide/api-frameworks.md"
    # when
    strangers = snippets_not_in_the_example(page)
    # then
    assert len(page_snippets(page)) >= 7
    assert strangers == []


@pytest.mark.parametrize("page", PAGE_NAMES)
def test_the_links_lead_somewhere(page):
    # when
    broken = broken_links(page)
    # then
    assert broken == []


@pytest.mark.parametrize("page", ["docs/guide/reference.md", "docs/guide/reference-KO.md"])
@pytest.mark.parametrize(
    "module",
    [asyncopation, asyncopation.connection, asyncopation.testing],
    ids=lambda module: module.__name__,
)
def test_the_reference_names_everything_public(module, page):
    # when
    missing = names_missing_from_the_reference(module, page)
    # then
    assert missing == []
