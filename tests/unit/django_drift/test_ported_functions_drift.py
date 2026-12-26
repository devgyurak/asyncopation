"""Drift: the Django functions ported or called as they are for `afetch()` and
`prefetch_related` (ADR-0010 Decision 9) and for the engine write path (ADR-0013 Decisions 7 and 8) have an
AST whose digest has been reviewed.

The digest of the ledger's `verified_against` version is reviewed, and so are the upstream (Django
main) digests whose diff was read and found harmless, so the `django-main` canary fails only on an
upstream change nobody has reviewed. On a failure follow the procedure in
tests/support/ported_drift.py (review the diff, then add the digest with a comment, or adapt the
port).
"""

import django

from tests.support.ported_drift import (
    ABSENT,
    PORTED,
    REUSED,
    copy_with_one_change,
    digests_of_a_moved_function,
    first_digests,
    function_digest,
    header_names,
    installed_digests,
    ledger_version_of,
    locked_django_version,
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


def test_a_first_digest_is_not_checked_on_another_django_version():
    # given: Django main is installed on the canary; its reviewed digests are not first
    pins = with_another_reviewed_digest_first(REUSED)
    # when
    stale = stale_first_digests(pins, "0.0.dev0")
    # then
    assert stale == {}


def test_the_ledger_was_verified_against_the_locked_django_version():
    # when: the first-digest check above is a no-op when these differ
    ledger, locked = ledger_version_of({**PORTED, **REUSED}), locked_django_version()
    # then
    assert ledger == locked


def test_function_digest_reads_the_django_package_it_is_given(tmp_path):
    # given: a copy of the installed `get_prefetcher` with one changed line, and an unchanged copy
    key = ("db/models/query.py", "get_prefetcher")
    changed = copy_with_one_change(key, tmp_path / "changed", "return prefetcher,", "return None,")
    same = copy_with_one_change(key, tmp_path / "same", "return prefetcher,", "return prefetcher,")
    # when
    digests = (function_digest(*key, root=changed), function_digest(*key, root=same))
    # then
    assert digests[0] != installed_digests(REUSED)[key]
    assert digests[1] == installed_digests(REUSED)[key]


def test_a_function_that_is_gone_has_the_digest_that_says_so(tmp_path):
    # given
    key = ("db/models/query.py", "get_prefetcher")
    without = copy_with_one_change(key, tmp_path, "def get_prefetcher(", "def another_name(")
    # when / then: the digest a review of its removal adds to the pin
    assert function_digest(*key, root=without) == ABSENT


def test_a_function_that_moved_is_read_from_its_new_place(tmp_path):
    # when
    installed, moved = digests_of_a_moved_function(tmp_path)
    # then
    assert installed == moved != ABSENT


def test_a_function_that_is_gone_is_never_the_locked_version_of_a_pin():
    # when
    first = first_digests({**PORTED, **REUSED})
    # then
    assert ABSENT not in first


def test_every_function_named_in_a_port_header_is_pinned():
    # when: the ADR-0010, ADR-0011 and ADR-0013 port modules (`PORT_FILES`)
    named = header_names()
    # then
    assert named == set(PORTED)
