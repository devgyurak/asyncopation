"""Drift: what the compile-only Oracle wrapper copied from Django's equals Django's own (ADR-0024)."""

import pytest

from tests.support.oracle_wrappers import (
    INJECTED,
    SERVERS,
    accounted_members,
    attribute_diffs,
    decimal_column_types,
    django_members,
    feature_outcomes,
    ported_names,
    unreadable,
)

SERVER = pytest.mark.parametrize("server", list(SERVERS))


def test_every_member_of_djangos_wrapper_is_ported_composed_or_left_out_on_purpose():
    # when
    theirs, ours = django_members(), accounted_members()
    # then
    assert theirs - ours == set()
    assert ours - theirs == set()


def test_what_the_server_tells_is_in_the_ledger():
    # when
    ported = ported_names()
    # then
    assert ported >= INJECTED


@SERVER
def test_the_ported_attributes_have_the_values_of_django(server):
    # when
    diffs = attribute_diffs(SERVERS[server])
    # then
    assert diffs == {}


def test_the_type_of_a_decimal_column_is_the_one_of_django():
    # when
    theirs, ours = decimal_column_types()
    # then
    assert ours == theirs == ["NUMBER(10, 2)", "NUMBER"]


@SERVER
def test_every_feature_has_the_value_of_django(server):
    # when
    theirs, ours = feature_outcomes(SERVERS[server])
    # then
    assert ours == theirs
    assert unreadable(ours) == []
