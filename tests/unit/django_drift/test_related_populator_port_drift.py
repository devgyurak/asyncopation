"""Drift: the ported `RelatedPopulator.populate` (`_django.query._populate`) still equals Django's
apart from its one change (ADR-0010 Decision 9, ADR-0006 Decision 4). Django's source is parsed,
never executed, so the `django-main` canary runs it too."""

from tests.support.populate_drift import (
    django_populate_body,
    django_populate_parameters,
    ported_populate_body,
    ported_populate_parameters,
)


def test_the_ported_populate_differs_from_django_s_only_by_the_none_guard():
    # when
    ours, removed = ported_populate_body()
    # then
    assert removed == 1
    assert ours == django_populate_body()


def test_the_ported_populate_takes_django_s_parameters():
    # when
    ours = ported_populate_parameters()
    # then
    assert ours == django_populate_parameters()
