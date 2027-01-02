"""``kind_of`` names a cached property the same whichever decorator class Django uses."""

import pytest

from tests.support.cached_property_samples import (
    DjangoSample,
    FunctoolsSample,
    PlainMethodSample,
    PlainPropertySample,
    RenamedSample,
)
from tests.support.mysql_drift import expected_kind, kind_of


@pytest.mark.parametrize(
    "owner", [FunctoolsSample, DjangoSample, RenamedSample], ids=["functools", "django", "renamed"]
)
def test_every_cached_property_decorator_class_is_the_same_kind(owner):
    # when
    kind = kind_of(owner, "value")
    # then
    assert kind == "cached_property"


@pytest.mark.parametrize(
    ("owner", "name", "expected"),
    [
        (PlainPropertySample, "value", "property"),
        (PlainMethodSample, "value", "function"),
        (PlainMethodSample, "missing", "absent"),
    ],
    ids=["property", "method", "absent"],
)
def test_other_descriptors_keep_their_own_kind(owner, name, expected):
    # when
    kind = kind_of(owner, name)
    # then
    assert kind == expected


@pytest.mark.parametrize(
    ("version", "name", "expected"),
    [
        ((6, 1, 4, "final", 0), "data_type_check_constraints", "cached_property"),
        ((6, 2, 0, "alpha", 0), "data_type_check_constraints", "dict"),
        ((6, 2, 0, "alpha", 0), "display_name", "cached_property"),
    ],
    ids=["6.1", "6.2", "other-name"],
)
def test_the_check_constraints_are_a_plain_dict_from_django_6_2_on_only(version, name, expected):
    # when
    kind = expected_kind(name, version)
    # then
    assert kind == expected
