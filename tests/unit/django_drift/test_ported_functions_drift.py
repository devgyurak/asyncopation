"""Drift: the Django functions ported for `afetch()` and the single-level prefetch are unchanged
(ADR-0010 Decision 9). On a failure, re-read the port against the upstream diff, then update the
digest in tests/support/ported_drift.py and the ledger's `verified_against`."""

from tests.support.ported_drift import PORTED, header_names, ported_digests


def test_the_ported_django_functions_keep_the_ast_they_were_ported_from():
    # when
    digests = ported_digests()
    # then
    assert digests == PORTED


def test_every_ported_function_named_in_a_header_is_pinned():
    # when
    named = header_names()
    # then
    assert named == set(PORTED)
