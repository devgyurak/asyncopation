"""Throwaway models with the ``on_delete`` handlers the collect core refuses (``SET(callable)``, a
custom function, a ``SET`` look-alike), in a private app registry (no tables, no effect on the
harness catalog)."""

from __future__ import annotations

import functools
from typing import Any

from django.apps.registry import Apps
from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.db import models

from asyncopation import AsyncObjects
from tests.support.deletion import lookalike


class _Registry(Apps):
    """A private registry without app configs whose ``get_models()`` still lists its models, so
    Django finds the reverse relations ``Collector.collect`` follows."""

    @functools.cache  # noqa: B019 - Django's own get_models is cached the same way (clear_cache)
    def get_models(self, include_auto_created: bool = False, include_swapped: bool = False) -> Any:
        return [model for models in self.all_models.values() for model in models.values()]


registry = _Registry()
LABEL = "deletion_unit"


def _handler(handler: Any) -> Any:
    """``handler`` typed loosely: the stubs' ``on_delete`` protocol does not cover every callable
    Django accepts."""
    return handler


class _Labelled(models.Model):
    class Meta:
        app_label = LABEL
        apps = registry
        abstract = True

    def __str__(self) -> str:
        return type(self).__name__


class Target(_Labelled):
    """Referenced by every refused relation below."""

    name = models.CharField(max_length=10)

    class Meta:
        app_label = LABEL
        apps = registry


class ByCallable(_Labelled):
    target = models.ForeignKey(
        Target, on_delete=_handler(models.SET(lookalike.sentinel_value)), related_name="by_callable"
    )

    class Meta:
        app_label = LABEL
        apps = registry


class CustomTarget(_Labelled):
    """Referenced only through a custom handler."""

    class Meta:
        app_label = LABEL
        apps = registry


class ByCustom(_Labelled):
    target = models.ForeignKey(
        CustomTarget, on_delete=_handler(lookalike.custom_handler), related_name="children"
    )

    class Meta:
        app_label = LABEL
        apps = registry


class LookalikeTarget(_Labelled):
    """Referenced only through the ``SET`` look-alike."""

    class Meta:
        app_label = LABEL
        apps = registry


class ByLookalike(_Labelled):
    target = models.ForeignKey(
        LookalikeTarget, on_delete=_handler(lookalike.SET(0)), related_name="children"
    )

    class Meta:
        app_label = LABEL
        apps = registry


class Node(_Labelled):
    """A self-referencing, non-nullable CASCADE: deleting a node with children makes the model
    depend on itself, so ``Collector.sort()`` cannot order the data and returns early."""

    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, related_name="children", null=False
    )


class Leaf(_Labelled):
    node = models.ForeignKey(Node, on_delete=models.CASCADE, related_name="leaves")


class InitOverride(_Labelled):
    """Overrides ``__init__``: building an instance may read any field."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)


class FromDbOverride(_Labelled):
    """Overrides ``from_db``: loading an instance may read any field."""

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any) -> Any:
        return super().from_db(db, field_names, values)


class PurgeQuerySet(models.QuerySet):
    """A QuerySet with its own queryset-only method (kept off the manager by Django)."""

    def purge(self) -> Any:
        return self.filter(pk__in=[])

    purge.queryset_only = True  # ty: ignore[missing-attribute]

    def keep(self) -> Any:
        return self.all()


class StrictPurgeQuerySet(PurgeQuerySet):
    """Inherits ``purge`` (and its ``queryset_only`` mark)."""


class Purgeable(_Labelled):
    objects = PurgeQuerySet.as_manager()
    aobjects = AsyncObjects()


class StrictPurgeable(_Labelled):
    objects = StrictPurgeQuerySet.as_manager()
    aobjects = AsyncObjects()


# -- PROTECT reached through a CASCADE (review M5) ------------------------------------------------
class Root(_Labelled):
    """Deleting a root cascades to its branches; a branch may be pinned (PROTECT) and clamped
    (PROTECT), and a root may be staked (PROTECT): the nested ``ProtectedError`` of a branch is
    caught by the root's ``collect`` and re-keyed by ``Branch.root``."""

    name = models.CharField(max_length=10)


class Branch(_Labelled):
    root = models.ForeignKey(Root, on_delete=models.CASCADE, related_name="branches")


class Pin(_Labelled):
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, related_name="pins")


class PinNote(_Labelled):
    """Cascades from a pin, so the collector would defer every pin field but ``id`` (the field a
    note references): the pins in the ``ProtectedError`` would be deferred."""

    pin = models.ForeignKey(Pin, on_delete=models.CASCADE, related_name="notes")


class Clamp(_Labelled):
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, related_name="clamps")


class Stake(_Labelled):
    root = models.ForeignKey(Root, on_delete=models.PROTECT, related_name="stakes")


# -- RESTRICT of a referenced model (review m10) ---------------------------------------------------
class Gate(_Labelled):
    """Deleting a gate is restricted by its latches (RESTRICT) and nothing else collects them, so
    the collect raises ``RestrictedError`` with the latches."""

    name = models.CharField(max_length=10)


class Latch(_Labelled):
    gate = models.ForeignKey(Gate, on_delete=models.RESTRICT, related_name="latches")


class LatchNote(_Labelled):
    """Cascades from a latch, so Django's collector defers every latch field but ``id`` (the field
    a note references): the latches in the ``RestrictedError`` would be deferred."""

    latch = models.ForeignKey(Latch, on_delete=models.CASCADE, related_name="notes")


# -- the RESTRICT diamond with a fast-deleted child ------------------------------------------------
class Composer(_Labelled):
    """The shape of the harness ``Artist`` / ``Album`` / ``Song`` diamond before ``SongNote``:
    nothing references a track, so deleting a composer fast-deletes its tracks, and ``Track``
    stays in the collector's data without instances (it was added as a RESTRICT dependency)."""

    name = models.CharField(max_length=10)


class Record(_Labelled):
    composer = models.ForeignKey(Composer, on_delete=models.CASCADE, related_name="records")


class Track(_Labelled):
    composer = models.ForeignKey(Composer, on_delete=models.CASCADE, related_name="tracks")
    record = models.ForeignKey(Record, on_delete=models.RESTRICT, related_name="tracks")


# -- a FK with `to_field` and a proxy model (review m23) -------------------------------------------
class Owner(_Labelled):
    """Referenced by its unique ``code`` (``Ticket.owner`` has ``to_field="code"``)."""

    code = models.CharField(max_length=10, unique=True)


class OwnerProxy(Owner):
    """A proxy of ``Owner``: ``Badge.holder`` points to it, so the collector's dependencies and
    ``sort()`` go through its ``concrete_model``."""

    class Meta:
        app_label = LABEL
        apps = registry
        proxy = True


class Ticket(_Labelled):
    owner = models.ForeignKey(
        Owner, to_field="code", on_delete=models.CASCADE, related_name="tickets"
    )
    note = models.CharField(max_length=10, default="")


class Stub(_Labelled):
    """Cascades from a ticket, so tickets are collected (not fast-deleted)."""

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="stubs")


class Badge(_Labelled):
    holder = models.ForeignKey(OwnerProxy, on_delete=models.CASCADE, related_name="badges")


# -- a base manager that prefetches (review m9) ---------------------------------------------------
class _PrefetchingManager(models.Manager):
    """A base manager whose QuerySets carry a ``prefetch_related`` lookup."""

    def get_queryset(self) -> Any:
        return super().get_queryset().prefetch_related("shelf")


class Shelf(_Labelled):
    name = models.CharField(max_length=10)


class Bin(_Labelled):
    """Collected through ``Bin._base_manager`` (a prefetching manager): cascades to ``Lid`` so the
    bins are evaluated, not fast-deleted."""

    shelf = models.ForeignKey(Shelf, on_delete=models.CASCADE, related_name="bins")

    objects = models.Manager()
    prefetching = _PrefetchingManager()

    class Meta:
        app_label = LABEL
        apps = registry
        base_manager_name = "prefetching"


class Lid(_Labelled):
    bin = models.ForeignKey(Bin, on_delete=models.CASCADE, related_name="lids")


# -- a soft-delete QuerySet (review M2) and a manager defining delete() (m13 / m24) --------------
class SoftDeleteQuerySet(models.QuerySet):
    """Overrides ``delete()`` (a soft delete: an UPDATE, no cascade)."""

    def delete(self) -> Any:
        return self.update(name="removed")


class SuperDeleteQuerySet(models.QuerySet):
    """Overrides ``delete()`` and calls Django's: still not Django's own function."""

    def delete(self) -> Any:
        return super().delete()


class AsyncSoftDeleteQuerySet(models.QuerySet):
    """Overrides only ``adelete()`` (an async soft delete), which Django's ``qs.adelete()`` calls
    (re-review of #22)."""

    async def adelete(self) -> Any:
        return await self.aupdate(name="removed")


class AliasedDeleteQuerySet(models.QuerySet):
    """``delete`` is another of Django's own QuerySet functions (an alias): not Django's delete."""

    delete = models.QuerySet.update  # ty: ignore[incompatible-method-override] - the alias under test


class RawDeleteQuerySet(models.QuerySet):
    """Overrides only ``_raw_delete()``, which Django's ``Collector.delete`` calls for a fast delete
    (a soft delete that removes nothing; re-review r1 of #22)."""

    def _raw_delete(self, using: Any) -> int:
        return 0


# Inherited overrides (third review t7): the subclass defines nothing itself.
class InheritedSoftDeleteQuerySet(SoftDeleteQuerySet):
    """Inherits ``SoftDeleteQuerySet.delete``."""


class InheritedAsyncSoftDeleteQuerySet(AsyncSoftDeleteQuerySet):
    """Inherits ``AsyncSoftDeleteQuerySet.adelete``."""


class InheritedRawDeleteQuerySet(RawDeleteQuerySet):
    """Inherits ``RawDeleteQuerySet._raw_delete``."""


class SoftDeletable(_Labelled):
    name = models.CharField(max_length=10)

    objects = SoftDeleteQuerySet.as_manager()
    aobjects = AsyncObjects()


class _DeletingManager(models.Manager):
    """A manager that defines ``delete()`` itself (its QuerySet class is Django's)."""

    def delete(self) -> Any:
        return self.get_queryset().delete()


class ManagerDeletable(_Labelled):
    objects = _DeletingManager()
    aobjects = AsyncObjects()


# -- a fast-deleted relation whose base manager overrides _raw_delete (re-review r1) ---------------
class Dock(_Labelled):
    """Deleting a dock cascades to its crates; nothing else references a crate, so they are
    fast-deleted through ``Crate._base_manager``, whose QuerySet class overrides ``_raw_delete``."""

    name = models.CharField(max_length=10)


class Crate(_Labelled):
    dock = models.ForeignKey(Dock, on_delete=models.CASCADE, related_name="crates")

    objects = RawDeleteQuerySet.as_manager()

    class Meta:
        app_label = LABEL
        apps = registry
        base_manager_name = "objects"


class Wharf(_Labelled):
    """As ``Dock``, but its bales' base manager QuerySet class only inherits the ``_raw_delete``
    override (third review t7)."""

    name = models.CharField(max_length=10)


class Bale(_Labelled):
    wharf = models.ForeignKey(Wharf, on_delete=models.CASCADE, related_name="bales")

    objects = InheritedRawDeleteQuerySet.as_manager()

    class Meta:
        app_label = LABEL
        apps = registry
        base_manager_name = "objects"


# -- lazy field updates whose base manager overrides update() --------------------------------------
class UpdatingQuerySet(models.QuerySet):
    """Overrides only ``update()``, which Django's ``Collector.delete`` calls for a SET_NULL or
    ``SET(value)`` relation (e.g. to stamp or audit the row)."""

    def update(self, **kwargs: Any) -> int:
        return 0


class InheritedUpdatingQuerySet(UpdatingQuerySet):
    """Inherits ``UpdatingQuerySet.update``."""


class Pier(_Labelled):
    """Deleting a pier sets its buoys' ``pier`` to NULL through ``Buoy._base_manager``."""

    name = models.CharField(max_length=10)


class Buoy(_Labelled):
    pier = models.ForeignKey(Pier, null=True, on_delete=models.SET_NULL, related_name="buoys")

    objects = UpdatingQuerySet.as_manager()

    class Meta:
        app_label = LABEL
        apps = registry
        base_manager_name = "objects"


class Quay(_Labelled):
    """As ``Pier``, with ``SET(value)`` and a QuerySet class that only inherits the override."""

    name = models.CharField(max_length=10)


class Bollard(_Labelled):
    quay = models.ForeignKey(
        Quay, null=True, on_delete=_handler(models.SET(7)), related_name="bollards"
    )

    objects = InheritedUpdatingQuerySet.as_manager()

    class Meta:
        app_label = LABEL
        apps = registry
        base_manager_name = "objects"


class Pontoon(_Labelled):
    """An anchor protects it and a float's ``pontoon`` is SET_NULL through an ``update`` override."""

    name = models.CharField(max_length=10)


class Anchor(_Labelled):
    pontoon = models.ForeignKey(Pontoon, on_delete=models.PROTECT, related_name="anchors")


class Float(_Labelled):
    pontoon = models.ForeignKey(Pontoon, null=True, on_delete=models.SET_NULL, related_name="+")

    objects = UpdatingQuerySet.as_manager()

    class Meta:
        app_label = LABEL
        apps = registry
        base_manager_name = "objects"


class Jetty(_Labelled):
    """Its rows are updated from evaluated instances (``UpdateQuery.update_batch``): Django never
    calls the ``update`` override of ``Cleat`` or ``Skiff``."""

    name = models.CharField(max_length=10)


class Cleat(_Labelled):
    jetty = models.ForeignKey(
        Jetty, null=True, default=None, on_delete=models.SET_DEFAULT, related_name="cleats"
    )

    objects = UpdatingQuerySet.as_manager()

    class Meta:
        app_label = LABEL
        apps = registry
        base_manager_name = "objects"


class Skiff(_Labelled):
    """Not fast-deleted (``Oar`` references it); where constraint checks cannot be deferred its
    nullable ``jetty`` is set to NULL first."""

    jetty = models.ForeignKey(Jetty, null=True, on_delete=models.CASCADE, related_name="skiffs")

    objects = UpdatingQuerySet.as_manager()

    class Meta:
        app_label = LABEL
        apps = registry
        base_manager_name = "objects"


class Oar(_Labelled):
    skiff = models.ForeignKey(Skiff, on_delete=models.CASCADE, related_name="oars")


# -- multi-table inheritance (#22: the parents of collected children) ------------------------------
class Harbor(_Labelled):
    name = models.CharField(max_length=10)


class Vessel(_Labelled):
    name = models.CharField(max_length=10)


class Ferry(Vessel):
    """Its trips reference it, so a CASCADE from the harbor loads its ferries with ``only("pk")``:
    their parents' fields are deferred."""

    harbor = models.ForeignKey(Harbor, on_delete=models.CASCADE, related_name="ferries")

    class Meta:
        app_label = LABEL
        apps = registry


class Trip(_Labelled):
    ferry = models.ForeignKey(Ferry, on_delete=models.CASCADE, related_name="trips")


class Barge(Vessel):
    """A child with a primary key of its own: ``only()`` defers its link to the parent too."""

    number = models.AutoField(primary_key=True)
    vessel = models.OneToOneField(
        Vessel, on_delete=models.CASCADE, parent_link=True, related_name="as_barge"
    )
    harbor = models.ForeignKey(Harbor, on_delete=models.CASCADE, related_name="barges")

    class Meta:
        app_label = LABEL
        apps = registry


class Engine(_Labelled):
    number = models.AutoField(primary_key=True)
    power = models.IntegerField()


class Hovercraft(Vessel, Engine):
    """A child of two parents."""

    class Meta:
        app_label = LABEL
        apps = registry


class Racer(Hovercraft):
    """A grandchild: its parents are three tables."""

    class Meta:
        app_label = LABEL
        apps = registry


class Remark(_Labelled):
    content_type = models.ForeignKey(ContentType, on_delete=models.DO_NOTHING, related_name="+")
    object_id = models.IntegerField()
    topic = GenericForeignKey()


class Stamp(_Labelled):
    """Restricts the remarks, which are collected before it."""

    remark = models.ForeignKey(Remark, null=True, on_delete=models.RESTRICT, related_name="stamps")
    content_type = models.ForeignKey(ContentType, on_delete=models.DO_NOTHING, related_name="+")
    object_id = models.IntegerField()
    topic = GenericForeignKey()


class Topic(_Labelled):
    """Two generic relations."""

    remarks = GenericRelation(Remark)
    stamps = GenericRelation(Stamp)


class Load(_Labelled):
    barge = models.ForeignKey(Barge, on_delete=models.CASCADE, related_name="loads")


class Hull(_Labelled):
    code = models.CharField(max_length=10, unique=True)


class HullTag(_Labelled):
    """References the parent of a multi-table child by another field than its key."""

    hull = models.ForeignKey(Hull, to_field="code", on_delete=models.CASCADE, related_name="tags")


class Raft(Hull):
    class Meta:
        app_label = LABEL
        apps = registry


class Canoe(Hull):
    """Its link refers to the parent by another field than its key."""

    hull = models.OneToOneField(
        Hull,
        to_field="code",
        on_delete=models.CASCADE,
        parent_link=True,
        primary_key=True,
        related_name="canoe",
    )

    class Meta:
        app_label = LABEL
        apps = registry


class Notice(_Labelled):
    """Referenced through a private field with a ``bulk_related_objects`` of the user's own."""

    class Meta:
        app_label = LABEL
        apps = registry


class OwnRelation(models.Field):
    """A field with its own ``bulk_related_objects``, as a third-party generic relation has."""

    def contribute_to_class(self, cls: Any, name: Any, private_only: bool = False) -> None:
        super().contribute_to_class(cls, name, private_only=True)

    def bulk_related_objects(self, objs: Any, using: Any = None) -> Any:
        raise AssertionError("the user's bulk_related_objects ran")


Notice.add_to_class("readers", OwnRelation())


# -- a manager that hands out an evaluated QuerySet (re-review r2) --------------------------------
class _EvaluatedManager(models.Manager):
    """``get_queryset()`` returns a QuerySet whose result cache is already filled (without I/O), so
    ``Model.aobjects.all()`` wraps it as a prefetched manager QuerySet, which ``adelete()``
    accepts."""

    def get_queryset(self) -> Any:
        queryset = super().get_queryset()
        queryset._result_cache = [self.model(pk=1, name="kept")]
        return queryset


class Kept(_Labelled):
    name = models.CharField(max_length=10)

    objects = _EvaluatedManager()
    aobjects = AsyncObjects()


def soft_delete_queryset(cls: Any = SoftDeleteQuerySet) -> Any:
    """An unevaluated ``cls`` QuerySet over ``SoftDeletable`` (no I/O)."""
    return cls(model=SoftDeletable)


def base_manager_of_hub() -> Any:
    """A ``BaseManager.from_queryset(QuerySet)`` manager (a manager that is no ``Manager``) bound to
    ``Hub``: it has no ``delete()`` either."""
    from django.db.models import QuerySet
    from django.db.models.manager import BaseManager

    from harness.catalog.models import Hub

    manager = BaseManager.from_queryset(QuerySet)()
    manager.model = Hub
    return manager
