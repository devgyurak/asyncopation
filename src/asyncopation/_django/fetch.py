"""The pure halves of Django's relation fetchers for ``afetch()`` (ADR-0010 Decisions 2, 3, 5, 8).

Each ``__get__`` is split at ``instance._state.fetch_mode.fetch(self, instance)``: the part before
it (``*_before_fetch``) answers every path that needs no query, the part after it
(``*_after_fetch``) reads the cache the load filled. ``fetch_one`` is split at its one I/O call
(``qs.get()``): the assignment after it is here, with ADR-0010 Decision 8's re-checks; the
generators that yield the requests live in ``asyncopation.fetch``. ``FetchPeers.fetch`` gives
:func:`live_peers`, the dispatch ``AFETCH_PEERS`` follows whatever the instance's own mode.

No awaits and no I/O: an attname a fetcher reads is refused (``NotImplementedError``) when it is
deferred, because reading it would load it through the instance's fetch mode (the nested loads of
Decision 2 arrive with deferred fields, #15). The GFK descriptor class is imported only when
``django.contrib.contenttypes`` is installed (its ``fields`` module imports its models).
"""

# Ported from django/db/models/fields/related_descriptors.py::_traverse_ancestors, ForwardManyToOneDescriptor.__get__, ForwardManyToOneDescriptor.fetch_one, ForwardManyToOneDescriptor.fetch_many, ForwardOneToOneDescriptor.get_object, ReverseOneToOneDescriptor.__get__, ReverseOneToOneDescriptor.fetch_one, ReverseOneToOneDescriptor.fetch_many @ 6.1.3
# Changes: each `__get__` stops where Django calls `fetch_mode.fetch()` (FETCH) and resumes after
# it (`*_after_fetch`); `ForwardManyToOneDescriptor.__get__` after the fetch follows the installed
# Django (6.1.4 / c67d872765e0, Django ticket #37513, raises for a missing non-null object on the first access too;
# see `_FIXED_37513`). `fetch_one` is split around `qs.get()` (the caller's `get_core`); its
# assignment skips an instance whose relation was cached, or whose key changed, while the query was
# awaited (ADR-0010 Decision 8). `ForwardOneToOneDescriptor.get_object` keeps its parent-link branch
# (`parent_from_columns`); `super().get_object` is the caller's `get_core`. A deferred attname the
# fetcher reads raises NotImplementedError instead of loading it. `missing_instances` is the first
# line of both `fetch_many`s (the rest is in `fetch/`).
# Ported from django/db/models/fetch_modes.py::FetchPeers.fetch @ 6.1.3
# Changes: only the list of live peers (`live_peers`); the caller dispatches on its length.

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

import django
from django.db.models.fields.related_descriptors import (
    ForwardManyToOneDescriptor,
    ForwardOneToOneDescriptor,
    ReverseManyToOneDescriptor,
    ReverseOneToOneDescriptor,
)
from django.db.models.query_utils import DeferredAttribute

from asyncopation._django import apps
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS

__all__ = [
    "FETCH",
    "Fetcher",
    "Kind",
    "forward_after_fetch",
    "forward_after_fetch_613",
    "forward_after_fetch_614",
    "forward_before_fetch",
    "forward_fetch_one_assign",
    "live_peers",
    "missing_instances",
    "parent_from_columns",
    "read_attnames",
    "refuse_deferred",
    "refuse_overrides",
    "release",
    "resolve",
    "reverse_after_fetch",
    "reverse_before_fetch",
    "reverse_fetch_one_assign",
    "skips_assignment",
    "uses_6_1_4_get",
]

_MISSING = object()


class _Fetch:
    """Where Django's ``__get__`` calls ``fetch_mode.fetch()``: the relation must be loaded."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "FETCH"


FETCH: Any = _Fetch()


class Kind(Enum):
    FORWARD = (
        "forward"  # ForwardManyToOneDescriptor, ForwardOneToOneDescriptor (MTI parent link too)
    )
    REVERSE = "reverse"  # ReverseOneToOneDescriptor


@dataclass(frozen=True, slots=True)
class Fetcher:
    """The fetcher ``afetch(instance, name)`` loads through, as found on the class."""

    kind: Kind
    descriptor: Any
    name: str

    @property
    def is_cached(self) -> Callable[[Any], bool]:
        return self.descriptor.is_cached

    @property
    def cache(self) -> Any:
        """The field (forward) or ``OneToOneRel`` (reverse) whose relation cache ``__get__`` reads."""
        if self.kind is Kind.FORWARD:
            return self.descriptor.field
        return self.descriptor.related

    def key(self, instance: Any) -> Any:
        """The value the fetcher's query is built from (Decision 8 compares it after the await)."""
        if self.kind is Kind.FORWARD:
            return self.descriptor.field.get_local_related_value(instance)
        return self.descriptor.related.field.get_foreign_related_value(instance)


def resolve(instance: Any, name: str) -> Fetcher:
    """The fetcher of ``type(instance).<name>`` (ADR-0010 Decision 2), looked up without running a
    class-level ``__get__``. Many-valued relations raise ``TypeError`` pointing to ``aq()``, other
    attributes ``TypeError``, an unknown name ``AttributeError`` as ``getattr`` does; fields and
    generic foreign keys are not supported yet (#15)."""
    cls = type(instance)
    descriptor = inspect.getattr_static(cls, name, _MISSING)
    if descriptor is _MISSING:
        if name in getattr(instance, "__dict__", ()):
            raise _not_a_relation(cls, name)
        raise AttributeError(
            f"'{cls.__name__}' object has no attribute '{name}'", name=name, obj=instance
        )
    if isinstance(descriptor, ForwardManyToOneDescriptor):
        refuse_overrides(descriptor)
        return Fetcher(Kind.FORWARD, descriptor, name)
    if isinstance(descriptor, ReverseOneToOneDescriptor):
        refuse_overrides(descriptor)
        return Fetcher(Kind.REVERSE, descriptor, name)
    # Reverse foreign keys; many-to-many on both sides (`ManyToManyDescriptor`) and contenttypes'
    # `GenericRelation` (`ReverseGenericManyToOneDescriptor`) subclass it (a drift test pins both).
    if isinstance(descriptor, ReverseManyToOneDescriptor):
        raise TypeError(
            f"afetch() loads one related object; {cls.__name__}.{name} is a related manager:"
            f" evaluate it with aq(instance.{name}) (for example"
            f" `await aq(instance.{name}).alist()`)"
        )
    if isinstance(descriptor, DeferredAttribute):
        raise NotImplementedError(
            f"afetch() of the field {cls.__name__}.{name} is not implemented yet (issue #15)"
        )
    if _is_generic_foreign_key(descriptor):
        raise NotImplementedError(
            f"afetch() of the generic foreign key {cls.__name__}.{name} is not implemented yet"
            " (issue #15)"
        )
    raise _not_a_relation(cls, name)


# The methods of Django's relation descriptors that the port replaces (it never calls them): a
# subclass that overrides one would be silently bypassed. Its own `__get__` is not honoured either
# (ADR-0010 Decision 2, a recorded divergence); `get_queryset` and `is_cached` are called as they
# are, so overriding them is fine (except in the one-path's Decision 8 re-check, `skips_assignment`,
# which reads the relation cache the pre-checks read).
_PORTED_METHODS = ("get_object", "fetch_one", "fetch_many", "get_prefetch_querysets")


def _django_base(descriptor: Any) -> type:
    for base in (ForwardOneToOneDescriptor, ForwardManyToOneDescriptor, ReverseOneToOneDescriptor):
        if isinstance(descriptor, base):
            return base
    raise TypeError(f"{type(descriptor).__name__} is no relation descriptor afetch() ports")


def refuse_overrides(descriptor: Any) -> None:
    """``NotImplementedError`` when the descriptor's class overrides a method the port replaces
    (``get_object``, ``fetch_one``, ``fetch_many``, ``get_prefetch_querysets``) of the Django class
    it derives from: the ported logic would ignore the override."""
    base = _django_base(descriptor)
    overridden = [
        name
        for name in _PORTED_METHODS
        if getattr(type(descriptor), name, None) is not getattr(base, name, None)
    ]
    if overridden:
        raise NotImplementedError(
            f"{type(descriptor).__qualname__} overrides {', '.join(overridden)} of"
            f" {base.__name__}: asyncopation runs Django's ported logic instead, so it cannot load"
            " this relation"
        )


def _not_a_relation(cls: type, name: str) -> TypeError:
    return TypeError(f"afetch() loads a relation or a field; {cls.__name__}.{name} is neither")


def _is_generic_foreign_key(descriptor: Any) -> bool:
    if not apps.is_installed("django.contrib.contenttypes"):
        return False
    # Imported only here: the module imports contenttypes models, which need the app installed.
    from django.contrib.contenttypes.fields import (
        GenericForeignKeyDescriptor,  # ty: ignore[missing-module-member] - missing from django-types
    )

    return isinstance(descriptor, GenericForeignKeyDescriptor)


def live_peers(instance: Any) -> list[Any]:
    """The live peers of ``instance``, as ``FetchPeers.fetch`` collects them (``_state.peers`` is
    ``()`` on an instance no evaluation tracked)."""
    return [peer for peer_weakref in instance._state.peers if (peer := peer_weakref()) is not None]


def missing_instances(fetcher: Fetcher, instances: Sequence[Any]) -> list[Any]:
    """The first line of ``fetch_many``: the instances whose relation is not cached."""
    is_cached = fetcher.is_cached
    return [i for i in instances if not is_cached(i)]


def read_attnames(descriptor: Any) -> frozenset[str]:
    """The attnames a fetcher reads from an instance before its query (and the prefetch reads from
    each instance): the local FK columns of a forward relation, the parent's target columns of a
    reverse one-to-one."""
    if isinstance(descriptor, ReverseOneToOneDescriptor):
        fields = descriptor.related.field.foreign_related_fields
    else:
        fields = descriptor.field.local_related_fields
    return frozenset(field.attname for field in fields)


def refuse_deferred(fetcher: Fetcher, instances: Sequence[Any]) -> None:
    """``NotImplementedError`` when an attname the fetcher reads is deferred on any of ``instances``:
    Django would load it first through the instance's fetch mode (Decision 2's nested load)."""
    # When deferred fields arrive (#15), these attnames are loaded first, on the requester and on
    # every peer whose relation is missing, not only on the requester.
    attnames = read_attnames(fetcher.descriptor)
    if any(attnames & instance.get_deferred_fields() for instance in instances):
        raise NotImplementedError(
            f"afetch() of {type(instances[0]).__name__}.{fetcher.name} when"
            f" {sorted(attnames)} is deferred is not implemented yet (issue #15)"
        )


# -- forward many-to-one / one-to-one ----------------------------------------------------------


def _traverse_ancestors(model: Any, starting_instance: Any) -> Iterator[tuple[Any, Any]]:
    current_instance = starting_instance
    while current_instance is not None:
        ancestor_link = current_instance._meta.get_ancestor_link(model)
        if not ancestor_link:
            yield current_instance, None
            break
        ancestor = ancestor_link.get_cached_value(current_instance, None)
        yield current_instance, ancestor
        current_instance = ancestor


def forward_before_fetch(fetcher: Fetcher, instance: Any) -> Any:
    """``ForwardManyToOneDescriptor.__get__`` up to ``fetch_mode.fetch()``: the related object,
    ``RelatedObjectDoesNotExist``, or :data:`FETCH` when it must be loaded."""
    descriptor = fetcher.descriptor
    # The related instance is loaded from the database and then cached by the field on the model
    # instance state. It can also be pre-cached by the reverse accessor
    # (ReverseOneToOneDescriptor).
    try:
        rel_obj = descriptor.field.get_cached_value(instance)
    except KeyError:
        refuse_deferred(fetcher, [instance])  # the read below would load a deferred attname
        rel_obj = None
        has_value = None not in descriptor.field.get_local_related_value(instance)
        if has_value:
            model = descriptor.field.model
            for _current_instance, ancestor in _traverse_ancestors(model, instance):
                if ancestor:
                    # The value might be cached on an ancestor if the instance originated from
                    # walking down the inheritance chain.
                    rel_obj = descriptor.field.get_cached_value(ancestor, default=None)
                    if rel_obj is not None:
                        break

        if rel_obj is None and has_value:
            return FETCH

        descriptor.field.set_cached_value(instance, rel_obj)

    return _forward_checked(descriptor, rel_obj)


def _forward_checked(descriptor: Any, rel_obj: Any) -> Any:
    if rel_obj is None and not descriptor.field.null:
        raise descriptor.RelatedObjectDoesNotExist(
            f"{descriptor.field.model.__name__} has no {descriptor.field.name}."
        )
    return rel_obj


def forward_after_fetch_613(fetcher: Fetcher, instance: Any) -> Any:
    """Django 6.1.3, after ``fetch()``: the cached value as it is (``fetch_many`` cached None for a
    missing row: returned on this access, raised on the next)."""
    return fetcher.descriptor.field.get_cached_value(instance)


def forward_after_fetch_614(fetcher: Fetcher, instance: Any) -> Any:
    """Django 6.1.4 (c67d872765e0, #37513), after ``fetch()``: the cached value goes through the
    null check too."""
    rel_obj = fetcher.descriptor.field.get_cached_value(instance)
    return _forward_checked(fetcher.descriptor, rel_obj)


def release(version: str) -> tuple[int, int, int]:
    """``(major, minor, micro)`` of a Django version string (``"6.1.3"``; ``"6.2.dev20261129"`` and
    ``"2028.1"`` have micro 0). Read from ``django.__version__``: Django main deprecates comparing
    ``django.VERSION`` with three or more components (calendar versions from 2028)."""
    found = re.match(r"(\d+)\.(\d+)(?:\.(\d+))?", version)
    if found is None:
        raise ValueError(f"not a Django version: {version!r}")
    major, minor, micro = found.groups()
    return int(major), int(minor), int(micro or 0)


# Django 6.1.4 changes `ForwardManyToOneDescriptor.__get__` (Django ticket #37513; c67d872765e0 on
# main, backport 0ad3aec64111): `django>=6.1,<6.2` admits both, and `afetch()` returns what
# `obj.<name>` does on the installed Django, so the variant is chosen once here. Both AST digests are
# pinned and a drift test ties the installed one to this choice. The lock moves to 6.1.4 only
# together with raising the `django` floor to it (a maintainer decision); that change deletes the
# 6.1.3 variant, this gate and its digest (ADR-0010 Decision 9).
_FIXED_37513 = release(django.__version__) >= (6, 1, 4)


def uses_6_1_4_get() -> bool:
    """Whether :func:`forward_after_fetch` is the Django 6.1.4 variant."""
    return _FIXED_37513


forward_after_fetch: Callable[[Fetcher, Any], Any] = (
    forward_after_fetch_614 if _FIXED_37513 else forward_after_fetch_613
)


def parent_from_columns(fetcher: Fetcher, instance: Any) -> Any:
    """``ForwardOneToOneDescriptor.get_object``'s parent-link branch: the MTI parent built from the
    child's loaded columns (no query), or ``None`` when the relation is no parent link or one of the
    parent's fields is deferred (then Django runs ``super().get_object``'s query)."""
    descriptor = fetcher.descriptor
    # `get_object` of `ForwardOneToOneDescriptor` only: a `ForeignKey(parent_link=True)` is no MTI
    # link, and Django queries for it.
    if (
        isinstance(descriptor, ForwardOneToOneDescriptor)
        and descriptor.field.remote_field.parent_link
    ):
        deferred = instance.get_deferred_fields()
        # Because it's a parent link, all the data is available in the instance, so populate the
        # parent model with this data.
        rel_model = descriptor.field.remote_field.model
        fields = [field.attname for field in rel_model._meta.concrete_fields]

        # If any of the related model's fields are deferred, fallback to fetching all fields from
        # the related model. This avoids a query on the related model for every deferred field.
        if not any(field in fields for field in deferred):
            kwargs = {field: getattr(instance, field) for field in fields}
            obj = rel_model(**kwargs)
            obj._state.adding = instance._state.adding
            obj._state.db = instance._state.db
            obj._state.fetch_mode = instance._state.fetch_mode
            # ADR-0010 Decision 3: what `afetch()` loads raises on access, whatever the child's mode.
            obj._state.fetch_mode = FETCH_RAISE_PEERS
            return obj
    return None


def skips_assignment(fetcher: Fetcher, instance: Any, key: Any) -> bool:
    """Decision 8's re-check after a one-path query built from ``key``: the relation became cached,
    or the key changed, while the query was awaited (the result then belongs to nobody). It reads
    the cache ``__get__``'s pre-checks read (not an overridable ``descriptor.is_cached``), so a
    skipped assignment always leaves something the pre-checks answer, or a changed key."""
    return fetcher.cache.is_cached(instance) or fetcher.key(instance) != key


def forward_fetch_one_assign(fetcher: Fetcher, instance: Any, key: Any, rel_obj: Any) -> bool:
    """``ForwardManyToOneDescriptor.fetch_one`` after ``get_object``: cache ``rel_obj`` on
    ``instance`` (and the instance on a one-to-one's ``rel_obj``), unless the relation was cached or
    the key changed while the query was awaited (Decision 8: kept, or left uncached). Whether it
    assigned."""
    descriptor = fetcher.descriptor
    if skips_assignment(fetcher, instance, key):
        return False
    descriptor.field.set_cached_value(instance, rel_obj)
    # If this is a one-to-one relation, set the reverse accessor cache on the related object to the
    # current instance to avoid an extra SQL query if it's accessed later on.
    remote_field = descriptor.field.remote_field
    if not remote_field.multiple:
        remote_field.set_cached_value(rel_obj, instance)
    return True


# -- reverse one-to-one ------------------------------------------------------------------------


def reverse_before_fetch(fetcher: Fetcher, instance: Any) -> Any:
    """``ReverseOneToOneDescriptor.__get__`` up to ``fetch_mode.fetch()``: the related object,
    ``RelatedObjectDoesNotExist``, or :data:`FETCH`."""
    descriptor = fetcher.descriptor
    # The related instance is loaded from the database and then cached by the field on the model
    # instance state. It can also be pre-cached by the forward accessor
    # (ForwardManyToOneDescriptor).
    try:
        rel_obj = descriptor.related.get_cached_value(instance)
    except KeyError:
        if not instance._is_pk_set():
            rel_obj = None
        else:
            refuse_deferred(fetcher, [instance])  # the query reads the parent's target columns
            return FETCH
        descriptor.related.set_cached_value(instance, rel_obj)

    return _reverse_checked(descriptor, instance, rel_obj)


def reverse_after_fetch(fetcher: Fetcher, instance: Any) -> Any:
    """``ReverseOneToOneDescriptor.__get__`` after ``fetch()``."""
    descriptor = fetcher.descriptor
    rel_obj = descriptor.related.get_cached_value(instance)
    descriptor.related.set_cached_value(instance, rel_obj)
    return _reverse_checked(descriptor, instance, rel_obj)


def _reverse_checked(descriptor: Any, instance: Any, rel_obj: Any) -> Any:
    if rel_obj is None:
        raise descriptor.RelatedObjectDoesNotExist(
            f"{instance.__class__.__name__} has no {descriptor.related.accessor_name}."
        )
    return rel_obj


def reverse_fetch_one_assign(fetcher: Fetcher, instance: Any, key: Any, rel_obj: Any) -> bool:
    """``ReverseOneToOneDescriptor.fetch_one`` after its ``get()`` (``rel_obj`` is None when it
    raised ``DoesNotExist``), with Decision 8's re-checks. Whether it assigned."""
    descriptor = fetcher.descriptor
    if rel_obj is not None:
        descriptor.related.field.set_cached_value(rel_obj, instance)
    if skips_assignment(fetcher, instance, key):
        return False  # the loaded object is dropped; its back-pointer above reaches nothing
    descriptor.related.set_cached_value(instance, rel_obj)
    return True
