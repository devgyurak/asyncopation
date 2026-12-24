"""Models (their own registry, no tables) that ``asave()`` / ``acreate()`` / ``abulk_create()`` refuse, or
run user code for."""

from __future__ import annotations

from typing import Any

from django.apps.registry import Apps
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models, transaction
from django.db.models.functions import UUID4  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation import asave_base, asave_override
from tests.support.connection_entry import has_entry

ALIAS = "default"
_registry = Apps()


def _meta(**options: Any) -> type:
    return type("Meta", (), {"app_label": "write_refusals", "apps": _registry, **options})


class Named(models.Model):
    name = models.CharField(max_length=20)

    Meta = _meta(abstract=True)

    def __str__(self) -> str:
        return self.name


class Plain(Named):
    Meta = _meta()


class PlainProxy(Plain):
    Meta = _meta(proxy=True)


class OnlyKey(models.Model):
    """A table with nothing but its key."""

    id = models.IntegerField(primary_key=True)

    Meta = _meta()

    def __str__(self) -> str:
        return str(self.pk)


class CheckedFirst(Named):
    Meta = _meta(select_on_save=True)


class Ancestor(Named):
    Meta = _meta()


class FirstParent(Ancestor):
    first_link = models.OneToOneField(
        Ancestor, models.CASCADE, primary_key=True, parent_link=True, related_name="+"
    )

    Meta = _meta()


class SecondParent(Ancestor):
    second_link = models.OneToOneField(
        Ancestor, models.CASCADE, primary_key=True, parent_link=True, related_name="+"
    )

    Meta = _meta()


class Diamond(FirstParent, SecondParent):
    """Two parents with one common ancestor."""

    Meta = _meta()


# -- related managers ---------------------------------------------------------------------------------
class Owner(Named):
    code = models.CharField(max_length=20, null=True, unique=True)  # noqa: DJ001 - a key may be missing

    Meta = _meta()


class OwnedByCode(Named):
    owner = models.ForeignKey(Owner, models.CASCADE, to_field="code", related_name="by_code")

    Meta = _meta()


class CreatingManager(models.Manager):
    def create(self, **kwargs: Any) -> Any:
        raise AssertionError("create() ran")


class OwnedWithManager(Named):
    owner = models.ForeignKey(Owner, models.CASCADE, related_name="with_manager")

    objects = CreatingManager()

    Meta = _meta()


# -- save() and asave() -------------------------------------------------------------------------------
class OwnSave(Named):
    Meta = _meta()

    def save(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("save() ran")


class InheritsOwnSave(OwnSave):
    Meta = _meta(proxy=True)


class UnmarkedAsave(Named):
    """Its ``asave()`` ends in Django's, which saves in a thread."""

    Meta = _meta()

    async def asave(self, *args: Any, **kwargs: Any) -> None:
        await super().asave(*args, **kwargs)


class MarkedBase(Named):
    Meta = _meta(abstract=True)

    def save(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("save() ran")

    @asave_override
    async def asave(self, **kwargs: Any) -> None:  # ty: ignore[incompatible-method-override]
        self.given = kwargs
        self.name = self.name.upper()
        await asave_base(self, **kwargs)


class Marked(MarkedBase):
    Meta = _meta()


class NewerSave(MarkedBase):
    """Its ``save()`` does something the ``asave()`` it inherits does not know of."""

    Meta = _meta()

    def save(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("save() ran")


# -- the steps of save() ------------------------------------------------------------------------------
def _never(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("an overridden step ran")


STEPS = ("save_base", "_save_parents", "_save_table", "_do_update", "_do_insert")
STEP_MODELS: dict[str, Any] = {
    step: type(
        f"Overrides{step.title().replace('_', '')}",
        (Named,),
        {"__module__": __name__, "Meta": _meta(), step: _never},
    )
    for step in STEPS
}


def _queryset_class(*names: str) -> type[models.QuerySet[Any]]:
    return type("CustomQuerySet", (models.QuerySet,), dict.fromkeys(names, _never))


def _with_base_manager(step: str, prefix: str = "BaseManager", **options: Any) -> Any:
    return type(
        f"{prefix}{step.title().replace('_', '')}",
        (Named,),
        {
            "__module__": __name__,
            "Meta": _meta(base_manager_name="objects", **options),
            "objects": _queryset_class(step).as_manager(),
        },
    )


BASE_MANAGER_MODELS: dict[str, Any] = {
    "_insert": _with_base_manager("_insert"),
    "_update": _with_base_manager("_update"),
    "exists": _with_base_manager("exists", select_on_save=True),
    "aggregate": _with_base_manager("aggregate", order_with_respect_to="name"),
}
UNUSED_STEPS: dict[str, Any] = {
    step: _with_base_manager(step, "Unused") for step in ("exists", "aggregate")
}


class OnlyKeyAsked(models.Model):
    """Django's save asks whether the row of a table without other columns exists."""

    id = models.IntegerField(primary_key=True)
    objects = _queryset_class("exists").as_manager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return str(self.pk)


class OnlyLinkAsked(Plain):
    """The same for a child that adds no column."""

    objects = _queryset_class("exists").as_manager()

    Meta = _meta(base_manager_name="objects")


class Pictured(Named):
    """Building an instance reads the dimension field."""

    image = models.ImageField(width_field="width")
    width = models.PositiveIntegerField(null=True)

    Meta = _meta()


class SelectingProxy(UNUSED_STEPS["exists"]):
    class Meta:
        app_label = "write_refusals"
        proxy = True
        select_on_save = True


class SelectingChild(UNUSED_STEPS["exists"]):
    """Django reads ``select_on_save`` from the saved model, for the parent's table too."""

    own = models.Manager()

    Meta = _meta(base_manager_name="own", select_on_save=True)


class ChildOfSelecting(BASE_MANAGER_MODELS["exists"]):
    """Its parent's option is not its own: nothing asks for a row."""

    own = models.Manager()
    note = models.TextField()

    Meta = _meta(base_manager_name="own")


class InsertingManager(models.Manager):
    def _insert(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("_insert() ran")


class InsertedByItsManager(Named):
    objects = InsertingManager()

    Meta = _meta(base_manager_name="objects")


class ChildOfBaseManager(BASE_MANAGER_MODELS["_update"]):
    """The parent's row is written through the parent's base manager, the child's through its own."""

    own = models.Manager()

    Meta = _meta(base_manager_name="own")


# -- create() and bulk_create() ------------------------------------------------------------------------
def custom_queryset(name: str) -> Any:
    """A QuerySet of ``Plain`` whose class overrides ``name``."""
    return _queryset_class(name)(Plain, using=ALIAS)


def custom_manager(name: str) -> Any:
    """A manager of ``Plain`` that overrides ``name`` itself."""
    manager = type("CustomManager", (models.Manager,), {name: _never})()
    manager.model = Plain
    return manager


# -- user code that runs while a statement is built or its rows are read --------------------------------
class ScopeNotingField(models.IntegerField):
    """Notes whether ``connections["default"]`` was the compile-only wrapper at each call."""

    calls: list[tuple[str, bool]]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.calls = []

    def pre_save(self, model_instance: Any, add: bool) -> Any:
        self.calls.append(("pre_save", has_entry(ALIAS)))
        return super().pre_save(model_instance, add)

    def from_db_value(self, value: Any, expression: Any, connection: Any) -> Any:
        self.calls.append(("from_db_value", has_entry(ALIAS)))
        return value


class NotedKey(models.ForeignKey):
    """A foreign key with a ``pre_save()`` of its own."""

    def pre_save(self, model_instance: Any, add: bool) -> Any:
        return super().pre_save(model_instance, add)


class Noted(Named):
    count = ScopeNotingField(db_default=3)

    Meta = _meta()


class StampedKey(models.Model):
    """Fields that ``pre_save()`` sets: the key, a relation and a plain one."""

    key = models.DateField(auto_now_add=True, primary_key=True)
    plain: Any = NotedKey(Plain, models.CASCADE)
    changed = models.DateField(auto_now=True)
    name = models.CharField(max_length=20)

    Meta = _meta()

    def __str__(self) -> str:
        return self.name


class StampedChild(StampedKey):
    seen = models.DateField(auto_now=True)

    Meta = _meta()


class StampingField(models.CharField):
    """Sets itself and ``note`` without reading them."""

    def pre_save(self, model_instance: Any, add: bool) -> Any:
        model_instance.editor = model_instance.note = "me"
        return "me"


class Stamped(Named):
    editor = StampingField(max_length=20)
    note = models.CharField(max_length=20)

    Meta = _meta()


class ElsewhereField(models.CharField):
    """Its class attribute keeps the value in ``instance._elsewhere``, not under the attname."""

    def contribute_to_class(self, cls: Any, name: str, private_only: bool = False) -> None:
        super().contribute_to_class(cls, name, private_only)
        setattr(
            cls,
            name,
            property(
                lambda obj: obj._elsewhere, lambda obj, value: setattr(obj, "_elsewhere", value)
            ),
        )


class KeptElsewhere(Named):
    secret = ElsewhereField(max_length=20)

    Meta = _meta()


class Remark(models.Model):
    """Ordered within the object a generic foreign key points to."""

    content_type = models.ForeignKey(ContentType, models.CASCADE)
    object_id = models.IntegerField()
    target = GenericForeignKey()

    class Meta:
        app_label = "write_refusals"
        apps = _registry
        order_with_respect_to = "target"

    def __str__(self) -> str:
        return str(self.pk)


class LinkedElsewhere(Plain):
    """Its parent link is no ``DeferredAttribute``."""

    Meta = _meta()


_linked_elsewhere: Any = LinkedElsewhere
_linked_elsewhere.plain_ptr_id = property(lambda obj: 1, lambda obj, value: None)


class DatabaseKeyed(Named):
    """The database makes the pk."""

    id: Any = models.UUIDField(primary_key=True, db_default=UUID4())

    Meta = _meta()


class AtomicField(models.IntegerField):
    """Its ``pre_save()`` opens a transaction or registers a hook on Django's connection."""

    def pre_save(self, model_instance: Any, add: bool) -> Any:
        if model_instance.name == "atomic":
            with transaction.atomic(using=ALIAS):
                return 1
        transaction.on_commit(lambda: None, using=ALIAS)
        return 1


class UsesConnection(Named):
    count = AtomicField()

    Meta = _meta()
