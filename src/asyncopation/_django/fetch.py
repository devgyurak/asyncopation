"""The pure halves of Django's relation fetchers for ``afetch()`` (ADR-0010 Decisions 2, 3, 5, 8).

Each ``__get__`` is split at ``instance._state.fetch_mode.fetch(self, instance)``: the part before
it (``*_before_fetch``) answers every path that needs no query, the part after it
(``*_after_fetch``) reads the cache the load filled. ``fetch_one`` is split at its one I/O call
(``qs.get()``): the assignment after it is here, with ADR-0010 Decision 8's re-checks; the
generators that yield the requests live in ``asyncopation.fetch``. ``FetchPeers.fetch`` gives
:func:`live_peers`, the dispatch ``AFETCH_PEERS`` follows whatever the instance's own mode.

No awaits and no I/O: where Django would read a deferred attname (and so load it through the
instance's fetch mode), the pre-checks return :class:`LoadAttname` instead; ``afetch`` loads it with
the call's mode (Decision 2's nested load) and runs ``__get__`` again from its start (after taking
off the relation cache entry left by a requester's own key write-back that covered the relation's
field: :func:`detach_copy`). The deferred
field fetcher's own halves live in ``asyncopation._django.deferred``, the generic foreign key's in
``asyncopation._django.generic``. The GFK classes are
imported only when ``django.contrib.contenttypes`` is installed (its ``fields`` module imports its
models).
"""

# Ported from django/db/models/fields/related_descriptors.py::_traverse_ancestors, ForwardManyToOneDescriptor.__get__, ForwardManyToOneDescriptor.fetch_one, ForwardManyToOneDescriptor.fetch_many, ForwardOneToOneDescriptor.get_object, ReverseOneToOneDescriptor.__get__, ReverseOneToOneDescriptor.fetch_one, ReverseOneToOneDescriptor.fetch_many @ 6.1.3
# Changes: each `__get__` stops where Django calls `fetch_mode.fetch()` (FETCH) and resumes after
# it (`*_after_fetch`); `ForwardManyToOneDescriptor.__get__` after the fetch follows the installed
# Django (6.1.4 / c67d872765e0, Django ticket #37513, raises for a missing non-null object on the first access too;
# see `_FIXED_37513`). `fetch_one` is split around `qs.get()` (the caller's `get_core`); its
# assignment skips an instance whose relation was cached, or whose key changed, while the query was
# awaited (ADR-0010 Decision 8). `ForwardOneToOneDescriptor.get_object` keeps its parent-link branch
# (`parent_from_columns`); `super().get_object` is the caller's `get_core`. Where the forward
# `__get__` reads a deferred local attname it returns `LoadAttname` (Decision 2's nested load,
# awaited by `afetch`, which then runs `__get__` again; after the requester's own key load whose
# write-back covered the relation's field (`WriteBack.covers`: its loop processed it), `afetch`
# takes the relation cache entry that write-back left off the instance,
# `detach_copy`, as Django's single pass, which read the cache before the key, never sees it, and
# puts it back on an error exit, `restore_copy`).
# `missing_instances` is the first line of both `fetch_many`s (the rest is in `fetch/`).
# Ported from django/db/models/fields/related.py::ForeignObject.get_instance_value_for_fields @ 6.1.3
# Changes: only its choice of the attname it reads for each field (`instance.pk`'s for a primary key
# without a usable parent link, else the field's), as `deferred_read`: the first one not loaded, or
# None. The values themselves are read by Django's `get_local_related_value` /
# `get_foreign_related_value`, called as they are once nothing is deferred.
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
from django.db.models import ImageField
from django.db.models.fields.related_descriptors import (
    ForwardManyToOneDescriptor,
    ForwardOneToOneDescriptor,
    ManyToManyDescriptor,
    ReverseManyToOneDescriptor,
    ReverseOneToOneDescriptor,
)
from django.db.models.query_utils import DeferredAttribute

from asyncopation._django import apps
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS

__all__ = [
    "DEFERRED",
    "FETCH",
    "UNCACHED",
    "Fetcher",
    "Kind",
    "LoadAttname",
    "deferred_key",
    "deferred_read",
    "detach_copy",
    "forward_after_fetch",
    "forward_after_fetch_613",
    "forward_after_fetch_614",
    "forward_before_fetch",
    "forward_fetch_one_assign",
    "generic_key",
    "is_generic_foreign_key",
    "is_generic_relation",
    "key_fields",
    "key_load",
    "live_peers",
    "missing_instances",
    "parent_from_columns",
    "refuse_image_field",
    "refuse_nested_target",
    "refuse_overrides",
    "release",
    "resolve",
    "restore_copy",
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


class _Deferred:
    """A key :meth:`Fetcher.key` cannot read without loading a deferred attname."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "DEFERRED"


DEFERRED: Any = _Deferred()


class _Uncached:
    """No relation cache entry (``get_cached_value``'s default, distinct from a cached ``None``)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "UNCACHED"


UNCACHED: Any = _Uncached()


@dataclass(frozen=True, slots=True)
class LoadAttname:
    """Django's ``__get__`` would read ``attname`` of ``instance`` here, which is deferred, and so load
    it through the instance's fetch mode: ``afetch`` loads it with the call's mode first (ADR-0010
    Decision 2's nested load), then runs ``__get__`` again from its start (after taking off the entry
    left by a requester's own key write-back that covered the relation's field, see
    :func:`detach_copy`)."""

    instance: Any
    attname: str


class Kind(Enum):
    FORWARD = (
        "forward"  # ForwardManyToOneDescriptor, ForwardOneToOneDescriptor (MTI parent link too)
    )
    REVERSE = "reverse"  # ReverseOneToOneDescriptor
    GENERIC = "generic"  # contenttypes' GenericForeignKeyDescriptor
    FIELD = "field"  # DeferredAttribute (ForeignKeyDeferredAttribute, FileDescriptor, ...)


@dataclass(frozen=True, slots=True)
class Fetcher:
    """The fetcher ``afetch(instance, name)`` loads through, as found on the class."""

    kind: Kind
    descriptor: Any
    name: str

    @property
    def is_cached(self) -> Callable[[Any], bool]:
        """The relation descriptor's ``is_cached`` (not used for :attr:`Kind.FIELD`)."""
        return self.descriptor.is_cached

    @property
    def cache(self) -> Any:
        """The field (forward, generic) or ``OneToOneRel`` (reverse) whose relation cache ``__get__``
        reads (not used for :attr:`Kind.FIELD`)."""
        if self.kind is not Kind.REVERSE:
            return self.descriptor.field
        return self.descriptor.related

    def key(self, instance: Any) -> Any:
        """The value the fetcher's query is built from (Decision 8 compares it after the await):
        :data:`DEFERRED` when an attname it is read from is deferred, so reading it never loads."""
        if self.kind is Kind.FIELD:
            # The pk: `field_before_fetch` read it (`_is_pk_set`) before the load; another task may
            # have deferred it again since.
            if deferred_read(instance._meta.pk_fields, instance) is not None:
                return DEFERRED
            return instance.pk
        if self.kind is Kind.FORWARD:
            field = self.descriptor.field
            if deferred_read(field.local_related_fields, instance) is not None:
                return DEFERRED
            return field.get_local_related_value(instance)
        if self.kind is Kind.GENERIC:
            return generic_key(self.descriptor, instance)
        field = self.descriptor.related.field
        if deferred_read(field.foreign_related_fields, instance) is not None:
            return DEFERRED
        return field.get_foreign_related_value(instance)


def resolve(instance: Any, name: str) -> Fetcher:
    """The fetcher of ``type(instance).<name>`` (ADR-0010 Decision 2), looked up without running a
    class-level ``__get__``. Many-valued relations raise ``TypeError`` pointing to ``aq()``, other
    attributes ``TypeError``, an unknown name ``AttributeError`` as ``getattr`` does. A field (a ``DeferredAttribute``) is loaded as Decision 4 says
    (``afetch`` refuses the load of an ``ImageField`` with dimension fields, :func:`refuse_image_field`)."""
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
        refuse_overrides(descriptor)
        return Fetcher(Kind.FIELD, descriptor, name)
    if is_generic_foreign_key(descriptor):
        refuse_overrides(descriptor)
        return Fetcher(Kind.GENERIC, descriptor, name)
    raise _not_a_relation(cls, name)


# The methods of Django's descriptors that the port replaces (it never calls them), per Django
# class: a subclass that overrides one would be silently bypassed. A relation descriptor's own
# `__get__` is not honoured either (ADR-0010 Decision 2, a recorded divergence); `get_queryset` and
# `is_cached` are called as they are, so overriding them is fine (except in the one-path's Decision 8
# re-check, `skips_assignment`, which reads the relation cache the pre-checks read). A field
# descriptor's `__get__` and `__set__` are honoured: `afetch` reads the value with `getattr` and the
# load writes it with `setattr` (`FileDescriptor`, `ForeignKeyDeferredAttribute`).
_RELATION_METHODS = ("get_object", "fetch_one", "fetch_many", "get_prefetch_querysets")
_PORTED_METHODS: dict[type, tuple[str, ...]] = {
    ForwardOneToOneDescriptor: _RELATION_METHODS,
    ForwardManyToOneDescriptor: _RELATION_METHODS,
    ReverseOneToOneDescriptor: _RELATION_METHODS,
    DeferredAttribute: ("fetch_one", "fetch_many", "_check_parent_chain"),
}


_GENERIC_METHODS = ("fetch_one", "fetch_many", "get_prefetch_querysets")
# What gives a many-valued relation its manager, whose `get_prefetch_querysets` the prefetch ports.
_MANAGER_METHODS = ("__get__", "related_manager_cls")


def _django_base(descriptor: Any) -> tuple[type, tuple[str, ...]]:
    for base, methods in _PORTED_METHODS.items():  # the most derived Django class first
        if isinstance(descriptor, base):
            return base, methods
    if is_generic_foreign_key(descriptor):
        return _generic_foreign_key_classes()[0], _GENERIC_METHODS
    if isinstance(descriptor, ReverseManyToOneDescriptor):
        for base in type(descriptor).__mro__:  # Django's own class, the most derived first
            if base.__module__.startswith("django."):
                return base, _MANAGER_METHODS
    raise TypeError(f"{type(descriptor).__name__} is no descriptor afetch() ports")


def refuse_overrides(descriptor: Any) -> None:
    """``NotImplementedError`` when the descriptor's class overrides a method the port replaces
    (``get_object``, ``fetch_one``, ``fetch_many``, ``get_prefetch_querysets`` of a relation
    descriptor; ``fetch_one``, ``fetch_many``, ``_check_parent_chain`` of a ``DeferredAttribute``;
    ``fetch_one``, ``fetch_many``, ``get_prefetch_querysets`` of a generic foreign key's descriptor
    and ``get_content_type`` of its field) of the Django class it derives from: the ported logic would
    ignore the override."""
    base, methods = _django_base(descriptor)
    _refuse_overridden(type(descriptor), base, methods)
    if methods is _GENERIC_METHODS:
        _refuse_overridden(
            type(descriptor.field), _generic_foreign_key_classes()[1], ("get_content_type",)
        )


def _refuse_overridden(cls: type, base: type, methods: tuple[str, ...]) -> None:
    overridden = [
        name for name in methods if getattr(cls, name, None) is not getattr(base, name, None)
    ]
    if overridden:
        raise NotImplementedError(
            f"{cls.__qualname__} overrides {', '.join(overridden)} of"
            f" {base.__name__}: asyncopation runs Django's ported logic instead, so it cannot load"
            " this relation or field"
        )


def has_dimension_fields(descriptor: Any) -> bool:
    """An ``ImageField`` with ``width_field`` / ``height_field``."""
    field = descriptor.field
    return isinstance(field, ImageField) and bool(field.width_field or field.height_field)


def refuse_image_field(descriptor: Any) -> None:
    """``NotImplementedError`` for loading an ``ImageField`` with ``width_field`` / ``height_field``
    (called before either path's load; a loaded value is read without one): its
    ``post_init`` handler (``update_dimension_fields``) reads the deferred dimension fields of the
    instance Django's ``refresh_from_db`` builds (nested loads, or the image file from storage when
    they are empty) and the write-back copies them; none of that can run without sync I/O. Refused
    on both paths, so the outcome never depends on the number of live peers (ADR-0010 Decision 2),
    and also for an MTI child or a proxy of the declaring model, whose instances Django does not send
    to the handler (connected with the declaring model as sender): a conservative refusal."""
    field = descriptor.field
    if has_dimension_fields(descriptor):
        raise NotImplementedError(
            f"afetch() of {field.model.__name__}.{field.attname}, an ImageField with"
            " width_field / height_field, is not supported: Django's post_init handler reads the"
            " dimension fields synchronously"
        )


def refuse_nested_target(load: LoadAttname, name: str) -> None:
    """``NotImplementedError`` when the attname a nested load of ``name`` needs is not loaded through
    a ``DeferredAttribute`` (a custom descriptor class Django would call, which ``afetch`` cannot
    port): named after the relation or field asked for, before that nested load's I/O."""
    cls = type(load.instance)
    descriptor = inspect.getattr_static(cls, load.attname, None)
    if not isinstance(descriptor, DeferredAttribute):
        raise NotImplementedError(
            f"asyncopation cannot load {cls.__name__}.{name}: it reads the deferred"
            f" {load.attname!r}, whose class attribute ({type(descriptor).__name__}) is no"
            " DeferredAttribute it can load"
        )


def _not_a_relation(cls: type, name: str) -> TypeError:
    return TypeError(f"afetch() loads a relation or a field; {cls.__name__}.{name} is neither")


def _generic_foreign_key_classes() -> tuple[type, type]:
    """The descriptor and field classes of generic foreign keys; only when the app is installed."""
    # Imported only here: the module imports contenttypes models, which need the app installed.
    from django.contrib.contenttypes.fields import (
        GenericForeignKey,
        GenericForeignKeyDescriptor,  # ty: ignore[missing-module-member] - missing from django-types
    )

    return GenericForeignKeyDescriptor, GenericForeignKey


def is_generic_foreign_key(descriptor: Any) -> bool:
    if not apps.is_installed("django.contrib.contenttypes"):
        return False
    return isinstance(descriptor, _generic_foreign_key_classes()[0])


def is_generic_relation(descriptor: Any) -> bool:
    """Whether ``descriptor`` manages a ``GenericRelation`` (its manager looks a ContentType up as soon
    as it is built)."""
    if not apps.is_installed("django.contrib.contenttypes"):
        return False
    from django.contrib.contenttypes.fields import (
        ReverseGenericManyToOneDescriptor,
    )

    return isinstance(descriptor, ReverseGenericManyToOneDescriptor)


def live_peers(instance: Any) -> list[Any]:
    """The live peers of ``instance``, as ``FetchPeers.fetch`` collects them (``_state.peers`` is
    ``()`` on an instance no evaluation tracked)."""
    return [peer for peer_weakref in instance._state.peers if (peer := peer_weakref()) is not None]


def missing_instances(fetcher: Fetcher, instances: Sequence[Any]) -> list[Any]:
    """The first line of ``fetch_many``: the instances whose relation is not cached."""
    is_cached = fetcher.is_cached
    return [i for i in instances if not is_cached(i)]


def key_fields(descriptor: Any) -> tuple[Any, ...]:
    """The fields whose values a fetcher's query is built from (and the prefetch reads from each
    instance, ``instance_attr``): the local FK fields of a forward relation, the parent's target
    fields of a reverse one-to-one or foreign key, the fields a many-to-many's through table refers
    to, the pk for a generic relation, the content type and object id fields of a generic foreign key.
    Which attname each one reads is :func:`deferred_read`'s rule."""
    if isinstance(descriptor, ReverseOneToOneDescriptor):
        return tuple(descriptor.related.field.foreign_related_fields)
    if isinstance(descriptor, ForwardManyToOneDescriptor):
        return tuple(descriptor.field.local_related_fields)
    if is_generic_relation(descriptor):
        return tuple(descriptor.rel.field.model._meta.pk_fields)
    if isinstance(descriptor, ManyToManyDescriptor):
        field = descriptor.rel.field
        name = field.m2m_reverse_field_name() if descriptor.reverse else field.m2m_field_name()
        return tuple(descriptor.through._meta.get_field(name).foreign_related_fields)
    if isinstance(descriptor, ReverseManyToOneDescriptor):
        return tuple(descriptor.rel.field.foreign_related_fields)
    gfk = descriptor.field
    opts = gfk.model._meta
    return opts.get_field(gfk.ct_field), opts.get_field(gfk.fk_field)


def generic_key(descriptor: Any, instance: Any) -> Any:
    """What a generic foreign key's query is built from: ``(content type id, target pk)``,
    ``(None, None)`` without a content type (Django then reads no target pk), :data:`DEFERRED` while
    one of them that Django reads is deferred."""
    if deferred_key(descriptor, instance) is not None:
        return DEFERRED
    ct_field, _fk_field = key_fields(descriptor)
    ct_id = getattr(instance, ct_field.attname)
    return (None, None) if ct_id is None else (ct_id, getattr(instance, descriptor.field.fk_field))


def deferred_key(descriptor: Any, instance: Any) -> str | None:
    """The first deferred attname the fetcher's many-path reads on ``instance`` (:func:`deferred_read`
    of its :func:`key_fields`; the target pk of a generic foreign key only with a content type)."""
    fields = key_fields(descriptor)
    if isinstance(
        descriptor,
        ForwardManyToOneDescriptor | ReverseOneToOneDescriptor | ReverseManyToOneDescriptor,
    ):
        return deferred_read(fields, instance)
    ct_field, fk_field = fields
    if (attname := deferred_read((ct_field,), instance)) is not None:
        return attname
    if getattr(instance, ct_field.attname) is None:
        return None
    return deferred_read((fk_field,), instance)


def deferred_read(fields: Sequence[Any], instance: Any) -> str | None:
    """The first attname ``get_instance_value_for_fields(instance, fields)`` would read that is not
    loaded (reading it would load it through the instance's fetch mode), or None."""
    opts = instance._meta
    for field in fields:
        # Gotcha: in some cases (like fixture loading) a model can have different values in
        # parent_ptr_id and parent's id. So, use instance.pk (that is, parent_ptr_id) when asked for
        # instance.id.
        if field.primary_key:
            possible_parent_link = opts.get_ancestor_link(field.model)
            if (
                not possible_parent_link
                or possible_parent_link.primary_key
                or possible_parent_link.model._meta.abstract
            ):
                pk_attnames = [pk_field.attname for pk_field in opts.pk_fields]
                missing = [attname for attname in pk_attnames if attname not in instance.__dict__]
                if missing:
                    return missing[0]
                continue
        if field.attname not in instance.__dict__:
            return field.attname
    return None


def key_load(fetcher: Fetcher, instance: Any) -> LoadAttname | None:
    """The nested load of the first deferred attname ``fetcher``'s query is built from on
    ``instance`` (``instance_attr`` of ``get_prefetch_querysets``, the filter of ``fetch_one``), or
    None when they are loaded."""
    attname = deferred_key(fetcher.descriptor, instance)
    return None if attname is None else LoadAttname(instance, attname)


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
    ``RelatedObjectDoesNotExist``, :data:`FETCH` when it must be loaded, or :class:`LoadAttname`
    when a local attname it reads is deferred."""
    descriptor = fetcher.descriptor
    # The related instance is loaded from the database and then cached by the field on the model
    # instance state. It can also be pre-cached by the reverse accessor
    # (ReverseOneToOneDescriptor).
    try:
        rel_obj = descriptor.field.get_cached_value(instance)
    except KeyError:
        if (load := key_load(fetcher, instance)) is not None:
            return load  # Django's read below loads it first (Decision 2's nested load)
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


def _cached_entry(fetcher: Fetcher, instance: Any) -> Any:
    """The relation cache entry ``__get__``'s pre-checks read (:data:`UNCACHED` when there is
    none)."""
    return fetcher.cache.get_cached_value(instance, default=UNCACHED)


def detach_copy(fetcher: Fetcher, instance: Any) -> tuple[Any, Any]:
    """Take the relation cache entry the requester's own key write-back just left off ``instance``,
    when that write-back covered the relation's field (the caller checks ``WriteBack.covers``)
    (ADR-0010 Decision 2's nested load): Django's ``__get__`` read the cache once, before the key,
    so its single pass never sees it, and nothing else should while the relation's query is
    awaited. The entry (:data:`UNCACHED` when there was none) and the key it belongs to, for
    :func:`restore_copy`."""
    held = _cached_entry(fetcher, instance)
    if held is not UNCACHED:
        fetcher.cache.delete_cached_value(instance)
    return held, fetcher.key(instance)


def restore_copy(fetcher: Fetcher, instance: Any, held: Any, held_key: Any) -> None:
    """Put the entry :func:`detach_copy` took back when the call ends with an exception (no row, a
    refusal, cancellation) while the relation is still uncached and the key unchanged, as an
    interrupted Django access leaves it."""
    if (
        held is not UNCACHED
        and not fetcher.cache.is_cached(instance)
        and fetcher.key(instance) == held_key
    ):
        fetcher.cache.set_cached_value(instance, held)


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
