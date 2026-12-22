"""Drift: what the `afetch()` fetchers rely on in Django's class layout and in the version-gated
port of `ForwardManyToOneDescriptor.__get__` (ADR-0010 Decisions 2 and 9).

The dispatch of `_django.fetch.resolve` imports neither `ManyToManyDescriptor` nor contenttypes'
`ReverseGenericManyToOneDescriptor` (the latter cannot be imported without the app): it catches them
as subclasses of `ReverseManyToOneDescriptor`. Fields reach `DeferredAttribute` the same way.
The `__get__` variant `_django.fetch` selects must be the one whose AST digest is installed (a
release that reverted Django's #37513 fix would pass the reviewed-digest check otherwise)."""

import pytest
from django.contrib.contenttypes.fields import ReverseGenericManyToOneDescriptor
from django.db.models.fields.files import FileDescriptor
from django.db.models.fields.related_descriptors import (
    ForeignKeyDeferredAttribute,  # ty: ignore[missing-module-member] - missing from django-types
    ForwardManyToOneDescriptor,
    ForwardOneToOneDescriptor,
    ManyToManyDescriptor,
    ReverseManyToOneDescriptor,
)
from django.db.models.query_utils import DeferredAttribute

from asyncopation._django.fetch import uses_6_1_4_get
from tests.support.ported_drift import GET_VARIANT_DIGESTS, function_digest

_DESCRIPTORS = "db/models/fields/related_descriptors.py"


@pytest.mark.parametrize(
    ("subclass", "base"),
    [
        pytest.param(ManyToManyDescriptor, ReverseManyToOneDescriptor, id="many-to-many"),
        pytest.param(
            ReverseGenericManyToOneDescriptor, ReverseManyToOneDescriptor, id="generic-relation"
        ),
        pytest.param(ForwardOneToOneDescriptor, ForwardManyToOneDescriptor, id="one-to-one"),
        pytest.param(ForeignKeyDeferredAttribute, DeferredAttribute, id="fk-attname"),
        pytest.param(FileDescriptor, DeferredAttribute, id="file-field"),
    ],
)
def test_the_descriptor_classes_the_dispatch_relies_on_still_subclass_their_base(subclass, base):
    # when
    subclassing = issubclass(subclass, base)
    # then
    assert subclassing is True


def test_the_selected_get_variant_is_the_one_of_the_installed_django():
    # when
    installed = function_digest(_DESCRIPTORS, "ForwardManyToOneDescriptor.__get__")
    # then
    assert installed == GET_VARIANT_DIGESTS[uses_6_1_4_get()]
