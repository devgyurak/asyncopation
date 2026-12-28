"""The examples, links and names of the README and the user guide (docs/guide)."""

import pytest

import asyncopation
import asyncopation.connection
import asyncopation.testing
from tests.support.readme import (
    GUIDE,
    PAGE_NAMES,
    TRANSLATED_PAGES,
    broken_links,
    code_without_comments,
    compile_errors,
    missing_translations,
    names_missing_from_the_reference,
    page_snippets,
    run_snippets,
    section_snippets,
    snippets_not_in_the_example,
    structure,
    unknown_imports,
    with_translations,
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


@pytest.mark.parametrize(("page", "source"), TRANSLATED_PAGES)
def test_the_translation_has_the_same_code(page, source):
    # when
    original, translation = code_without_comments(source), code_without_comments(page)
    # then
    assert translation == original


@pytest.mark.parametrize(("page", "source"), TRANSLATED_PAGES)
def test_the_translation_has_the_same_structure(page, source):
    # when
    original, translation = structure(source), structure(page)
    # then
    assert translation == original


def test_every_page_has_every_translation():
    # when
    missing = missing_translations()
    # then
    assert len(TRANSLATED_PAGES) >= 1
    assert missing == []


def test_the_code_of_the_api_frameworks_is_that_of_the_tested_example():
    # given
    page = "docs/guide/api-frameworks.md"
    # when
    strangers = snippets_not_in_the_example(page)
    # then
    assert len(page_snippets(page)) >= 9
    assert strangers == []


@pytest.mark.parametrize("page", PAGE_NAMES)
def test_the_links_lead_somewhere(page):
    # when
    broken = broken_links(page)
    # then
    assert broken == []


@pytest.mark.parametrize("page", with_translations("docs/guide/reference.md"))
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
