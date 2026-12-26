"""Drift: what the `afetch()` fetchers rely on in Django's class layout (ADR-0010 Decisions 2 and 9).

The dispatch of `_django.fetch.resolve` names neither `ManyToManyDescriptor` nor contenttypes'
`ReverseGenericManyToOneDescriptor` (the latter cannot be imported without the app): it catches them
as subclasses of `ReverseManyToOneDescriptor`. Fields reach `DeferredAttribute` the same way."""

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
