"""Drift: the Django functions ported or called as they are for `afetch()` and the single-level
prefetch are unchanged (ADR-0010 Decision 9). On a failure, re-read the port (or the no-I/O claim)
against the upstream diff, then update the digest in tests/support/ported_drift.py and the
ledger's `verified_against`."""

from tests.support.ported_drift import PORTED, REUSED, digests_of, header_names


def test_the_ported_django_functions_keep_the_ast_they_were_ported_from():
    # when
    digests = digests_of(PORTED)
    # then
    assert digests == PORTED


def test_the_django_functions_called_as_they_are_keep_their_ast():
    # when
    digests = digests_of(REUSED)
    # then
    assert digests == REUSED


def test_every_function_named_in_an_adr_0010_port_header_is_pinned():
    # when
    named = header_names()
    # then
    assert named == set(PORTED)
