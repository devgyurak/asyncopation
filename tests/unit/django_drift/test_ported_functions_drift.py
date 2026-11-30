"""Drift: the Django functions ported or called as they are for `afetch()` and the single-level
prefetch have an AST whose digest has been reviewed (ADR-0010 Decision 9).

The digest of the ledger's `verified_against` version is reviewed, and so are the upstream (Django
main) digests whose diff was read and found harmless, so the `django-main` canary fails only on an
upstream change nobody has reviewed. On a failure follow the procedure in
tests/support/ported_drift.py (review the diff, then add the digest with a comment, or adapt the
port).
"""

import django

from tests.support.ported_drift import (
    PORTED,
    REUSED,
    header_names,
    installed_digests,
    ledger_version_of,
    stale_first_digests,
    unreviewed,
    with_another_reviewed_digest_first,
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


def test_a_function_whose_digest_was_not_reviewed_is_reported_with_that_digest():
    # given: the pins as they would be before an upstream change is reviewed
    pins = without_the_installed_digest(REUSED)
    # when
    changed = unreviewed(pins)
    # then: the function and the digest to review
    assert changed == installed_digests(REUSED)


def test_a_reviewed_digest_that_is_not_the_first_of_its_set_is_accepted():
    # given: the pins as they look once an upstream change was reviewed
    pins = with_another_reviewed_digest_first(REUSED)
    # when
    changed = unreviewed(pins)
    # then
    assert changed == {}


def test_the_first_reviewed_digest_is_the_one_of_the_ledger_s_version():
    # when: checked only where the installed Django is that version (a no-op on Django main)
    stale = stale_first_digests({**PORTED, **REUSED}, django.__version__)
    # then
    assert stale == {}


def test_a_first_digest_that_is_not_the_installed_one_is_reported_on_the_ledger_s_version():
    # given
    pins = with_another_reviewed_digest_first(REUSED)
    # when
    stale = stale_first_digests(pins, ledger_version_of(REUSED))
    # then
    assert stale == installed_digests(REUSED)


def test_every_function_named_in_an_adr_0010_port_header_is_pinned():
    # when
    named = header_names()
    # then
    assert named == set(PORTED)
