"""Where a deprecation warning raised while a QuerySet is built through `aq()` / `Model.aobjects`
points (#81). Accepted, not fixed (ADR-0006 Decision 2): Django attributes these warnings to the
first frame outside Django, which is the proxy's `_call` in `asyncopation/query/queryset.py`, not
the caller. These tests pin the file, not the line, so a change of the location shows up here;
the message is Django's own (the differential tests compare it with the sync ORM for
`select_related()` and `values_list()`)."""

import pytest
from django.db.models import F

from asyncopation import aq
from harness.catalog.models import Book
from tests.support.deprecations import SelectEverythingQuerySet, build_lines, build_locations

PROXY = "src/asyncopation/query/queryset.py"
HERE = "tests/unit/query/test_warning_location.py"
USER_METHOD = "tests/support/deprecations.py"
DEPRECATED = "RemovedInDjango2028Warning"


def test_select_related_without_arguments_on_django_points_at_the_caller():
    # when
    located = build_locations(lambda: Book.objects.select_related())
    # then
    assert located == ((DEPRECATED, HERE),)


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: aq(Book.objects).select_related(), id="aq-manager"),
        pytest.param(lambda: aq(Book.objects.all()).filter(pk=1).select_related(), id="aq-chain"),
        pytest.param(lambda: Book.aobjects.select_related(), id="aobjects"),
        pytest.param(lambda: Book.aobjects.filter(pk=1).select_related(), id="aobjects-chain"),
    ],
)
def test_select_related_without_arguments_through_the_proxy_points_at_the_proxy(build):
    # when
    located = build_locations(build)
    # then
    assert located == ((DEPRECATED, PROXY),)


def test_percent_alias_on_django_points_at_the_caller():
    # when
    located = build_locations(lambda: Book.objects.annotate(**{"a%b": F("pk")}))
    # then
    assert located == ((DEPRECATED, HERE),)


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: aq(Book.objects).annotate(**{"a%b": F("pk")}), id="aq-manager"),
        pytest.param(
            lambda: aq(Book.objects.all()).filter(pk=1).annotate(**{"a%b": F("pk")}), id="aq-chain"
        ),
        pytest.param(lambda: Book.aobjects.annotate(**{"a%b": F("pk")}), id="aobjects"),
    ],
)
def test_percent_alias_through_the_proxy_points_at_the_proxy(build):
    # when
    located = build_locations(build)
    # then
    assert located == ((DEPRECATED, PROXY),)


def test_values_list_flat_without_a_field_points_at_the_same_file_on_both_paths():
    # given: Django warns with the default stacklevel, so both paths point into Django itself
    plain = build_locations(lambda: Book.objects.values_list(flat=True))
    # when
    proxied = build_locations(lambda: aq(Book.objects).values_list(flat=True))
    # then
    assert proxied == plain
    assert len(plain) == 1
    assert plain[0][1].endswith("django/db/models/query.py")


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: SelectEverythingQuerySet(Book).everything(), id="plain"),
        pytest.param(lambda: aq(SelectEverythingQuerySet(Book)).everything(), id="aq"),
    ],
)
def test_select_related_inside_a_user_method_points_at_the_user_method(build):
    # when: the user's own frame calls Django, so it is the first frame outside Django
    located = build_locations(build)
    # then
    assert located == ((DEPRECATED, USER_METHOD),)


def test_two_proxied_call_sites_share_one_location():
    # given
    first = build_lines(lambda: aq(Book.objects).select_related())
    # when
    second = build_lines(lambda: aq(Book.objects).filter(pk=1).select_related())
    # then: one location for every call site, so a `default` filter shows the warning once
    assert first == second
    assert first[0][0] == PROXY


def test_two_plain_call_sites_have_their_own_locations():
    # given
    first = build_lines(lambda: Book.objects.select_related())
    # when
    second = build_lines(lambda: Book.objects.filter(pk=1).select_related())
    # then
    assert first != second
    assert first[0][0] == second[0][0] == HERE
