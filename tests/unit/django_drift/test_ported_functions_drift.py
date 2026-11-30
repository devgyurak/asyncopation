"""Drift: the Django functions ported or called as they are for `afetch()` and the single-level
prefetch have an AST whose digest has been reviewed (ADR-0010 Decision 9).

The installed version's digest (the ledger's `verified_against`) is reviewed, and so are the
upstream (Django main) digests whose diff was read and found harmless, so the `django-main` canary
fails only on an upstream change nobody has reviewed. On a failure: read the upstream diff, then
add the digest with a comment in tests/support/ported_drift.py, or update the port.
"""

from tests.support.ported_drift import (
    PORTED,
    REUSED,
    header_names,
    unreviewed,
    without_the_installed_digest,
)


def test_the_ported_django_functions_have_a_reviewed_ast():
    # when
    changed = unreviewed(PORTED)
    # then
    assert changed == {}


def test_the_django_functions_called_as_they_are_have_a_reviewed_ast():
    # when
    changed = unreviewed(REUSED)
    # then
    assert changed == {}


def test_a_function_whose_digest_was_not_reviewed_is_reported_by_name():
    # given: the pins as they would be before an upstream change is reviewed
    pins = without_the_installed_digest(REUSED)
    # when
    changed = unreviewed(pins)
    # then
    assert set(changed) == set(REUSED)


def test_every_function_named_in_an_adr_0010_port_header_is_pinned():
    # when
    named = header_names()
    # then
    assert named == set(PORTED)
