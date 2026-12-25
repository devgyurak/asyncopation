"""Models with something that observes ``Model.__init__`` or ``from_db`` (ADR-0017): unmanaged, in a
private app registry, over the harness authors' table. ``SEEN`` records what each hook saw."""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Callable, Generator
from typing import Any
from unittest import mock

from django.apps.registry import Apps
from django.db import models
from django.db.models.fields.related_descriptors import ForeignKeyDeferredAttribute  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.query_utils import DeferredAttribute
from django.db.models.signals import post_init, pre_init

from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation._django.instances import plain_from_db
from harness.catalog.models import Author, Book
from tests.support.engine.stages import (
    QUERYSETS,
    ROWS,
    django_materialized_rows,
    materialized_rows,
)

registry = Apps()
SEEN: list[Any] = []


class _Meta:
    app_label = "plain_unit"
    apps = registry
    managed = False
    db_table = Author._meta.db_table


class PlainAuthor(models.Model):
    name = models.CharField(max_length=100)

    class Meta(_Meta):
        pass

    def __str__(self) -> str:
        return self.name


class InitAuthor(models.Model):
    name = models.CharField(max_length=100)

    class Meta(_Meta):
        pass

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        SEEN.append(("init", self.name))

    def __str__(self) -> str:
        return self.name


class _AfterModel:
    def __init__(self) -> None:
        super().__init__()
        SEEN.append(("base after Model", type(self).__name__))


class BaseAfterModelAuthor(models.Model, _AfterModel):
    name = models.CharField(max_length=100)

    class Meta(_Meta):
        pass

    def __str__(self) -> str:
        return self.name


class NewAuthor(models.Model):
    name = models.CharField(max_length=100)

    class Meta(_Meta):
        pass

    def __new__(cls, *args: Any, **kwargs: Any) -> Any:
        SEEN.append(("new", args))
        return super().__new__(cls)

    def __str__(self) -> str:
        return self.name


class SetattrAuthor(models.Model):
    name = models.CharField(max_length=100)

    class Meta(_Meta):
        pass

    def __setattr__(self, name: str, value: Any) -> None:
        SEEN.append(("setattr", name))
        super().__setattr__(name, value)

    def __str__(self) -> str:
        return self.name


class _CountingMeta(type(models.Model)):
    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        SEEN.append(("metaclass call", args))
        return super().__call__(*args, **kwargs)


class MetaclassAuthor(models.Model, metaclass=_CountingMeta):
    name = models.CharField(max_length=100)

    class Meta(_Meta):
        pass

    def __str__(self) -> str:
        return self.name


class _UpperDescriptor(DeferredAttribute):
    def __set__(self, instance: Any, value: Any) -> None:
        SEEN.append(("descriptor", value))
        instance.__dict__[self.field.attname] = value.upper()


class _UpperField(models.CharField):
    descriptor_class = _UpperDescriptor


class DescriptorAuthor(models.Model):
    name = _UpperField(max_length=100)

    class Meta(_Meta):
        pass

    def __str__(self) -> str:
        return self.name


class FromDbAuthor(models.Model):
    name = models.CharField(max_length=100)

    class Meta(_Meta):
        pass

    def __str__(self) -> str:
        return self.name

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any, *, fetch_mode: Any = None) -> Any:
        SEEN.append(("from_db", tuple(field_names), tuple(values)))
        return super().from_db(db, field_names, values, fetch_mode=fetch_mode)  # ty: ignore[unknown-argument]


class GetattributeAuthor(models.Model):
    name = models.CharField(max_length=100)

    class Meta(_Meta):
        pass

    def __getattribute__(self, name: str) -> Any:
        SEEN.append(("getattribute", name))
        return super().__getattribute__(name)

    def __str__(self) -> str:
        return self.name


class _StateDescriptor:
    def __get__(self, instance: Any, owner: Any) -> Any:
        return self if instance is None else instance.__dict__["_state"]

    def __set__(self, instance: Any, value: Any) -> None:
        SEEN.append(("state", type(value).__name__))
        instance.__dict__["_state"] = value


class StateAuthor(models.Model):
    name = models.CharField(max_length=100)

    class Meta(_Meta):
        pass

    def __str__(self) -> str:
        return self.name


StateAuthor._state = _StateDescriptor()  # ty: ignore[invalid-assignment]


class DescriptorProxy(DescriptorAuthor):
    class Meta:
        app_label = "plain_unit"
        apps = registry
        proxy = True


class DescriptorChild(DescriptorAuthor):
    class Meta:
        app_label = "plain_unit"
        apps = registry
        managed = False


class _OwnKeyDescriptor(ForeignKeyDeferredAttribute):
    pass


class _OwnKey(models.ForeignKey):
    descriptor_class = _OwnKeyDescriptor


class OwnKeyBook(models.Model):
    author = _OwnKey(PlainAuthor, null=True, on_delete=models.DO_NOTHING, related_name="+")

    class Meta:
        app_label = "plain_unit"
        apps = registry
        managed = False
        db_table = Book._meta.db_table

    def __str__(self) -> str:
        return str(self.pk)


# Models whose hook is not on a column of their own, with the columns of a row.
HOOKED_ELSEWHERE: dict[str, tuple[Any, list[str]]] = {
    "proxy": (DescriptorProxy, ["id", "name"]),
    "child": (DescriptorChild, ["id", "name", "descriptorauthor_ptr_id"]),
    "foreign-key": (OwnKeyBook, ["id", "author_id"]),
}

HOOKED: dict[str, Any] = {
    "getattribute": GetattributeAuthor,
    "state": StateAuthor,
    "init": InitAuthor,
    "base-after-model": BaseAfterModelAuthor,
    "new": NewAuthor,
    "setattr": SetattrAuthor,
    "metaclass-call": MetaclassAuthor,
    "descriptor": DescriptorAuthor,
    "from-db": FromDbAuthor,
}


def _receiver(sender: Any, **kwargs: Any) -> None:
    SEEN.append(("signal", sender.__name__, sorted(kwargs)))


@contextlib.contextmanager
def _connected(signal: Any, sender: Any) -> Generator[None]:
    signal.connect(_receiver, sender=sender)
    try:
        yield
    finally:
        signal.disconnect(_receiver, sender=sender)


def _patched_init() -> Any:
    original = models.Model.__init__

    def __init__(self: Any, *args: Any, **kwargs: Any) -> None:
        SEEN.append(("patched init", args))
        original(self, *args, **kwargs)

    return mock.patch.object(models.Model, "__init__", __init__)


LATE: dict[str, Callable[[], Any]] = {
    "pre-init-receiver": lambda: _connected(pre_init, PlainAuthor),
    "post-init-receiver": lambda: _connected(post_init, PlainAuthor),
    "receiver-of-every-model": lambda: _connected(post_init, None),
    "init-replaced-on-model": _patched_init,
}

AUTHORS = [(1, "ann"), (2, "bob")]


def raw_state(obj: Any) -> Any:
    """``__dict__`` and ``_state.__dict__`` in order, also those of the related objects cached on it; of
    the peers, which are weak references, the number."""
    return _raw(obj, ())


def _raw(obj: Any, parents: tuple[Any, ...]) -> Any:
    if any(obj is parent for parent in parents):
        # A one-to-one relation caches the parent on the related object: do not follow it back.
        return "the parent"
    if not isinstance(obj, models.Model):
        return type(obj), obj
    shown = {"peers": len, "fields_cache": lambda cache: _cached(cache, (*parents, obj))}
    state = [(name, shown.get(name, _same)(value)) for name, value in vars(obj._state).items()]
    values = [(name, type(value), value) for name, value in vars(obj).items() if name != "_state"]
    return type(obj), next(iter(vars(obj))), values, state


def _cached(cache: dict[str, Any], parents: tuple[Any, ...]) -> list[Any]:
    return [(name, _raw(value, parents)) for name, value in cache.items()]


def _same(value: Any) -> Any:
    return value


def raw_states(name: str, alias: str) -> tuple[list[Any], list[Any]]:
    """(ours, Django's) raw states of a case of ``tests.support.engine.stages``."""
    build = QUERYSETS[name]
    ours = materialized_rows(build(alias), ROWS[name], alias)
    django_s = django_materialized_rows(build(alias), ROWS[name], alias)
    return [raw_state(obj) for obj in ours], [raw_state(obj) for obj in django_s]


def inits(build: Callable[[str], Any], rows: list[Any], alias: str) -> int:
    """How often ``Model.__init__`` ran while the queryset was materialized from ``rows``."""
    code, calls = models.Model.__init__.__code__, 0

    def profile(frame: Any, event: str, _arg: Any) -> None:
        nonlocal calls
        calls += event == "call" and frame.f_code is code

    queryset = build(alias)
    before = sys.getprofile()
    sys.setprofile(profile)
    try:
        materialized_rows(queryset, rows, alias)
    finally:
        sys.setprofile(before)
    return calls


def _observed(build: Any, model: Any, alias: str) -> tuple[list[Any], list[Any]]:
    SEEN.clear()
    result = build(model._base_manager.using(alias).fetch_mode(FETCH_RAISE_PEERS), AUTHORS, alias)
    return list(SEEN), [raw_state(obj) for obj in result]


def observed(model: Any, alias: str) -> tuple[Any, Any]:
    """(ours, Django's): what the hooks saw, and the instances."""
    return _observed(materialized_rows, model, alias), _observed(
        django_materialized_rows, model, alias
    )


def observed_related(model: Any, alias: str) -> tuple[Any, Any]:
    """The same for ``model`` behind a ``select_related`` populator."""
    owner = _owner_of(model)
    rows = [(7, 1, 1, "ann"), (8, None, None, None)]

    def run(build: Any) -> Any:
        SEEN.clear()
        queryset = owner._base_manager.using(alias).select_related("author")
        result = build(queryset.fetch_mode(FETCH_RAISE_PEERS), rows, alias)
        return list(SEEN), [raw_state(obj) for obj in result]

    return run(materialized_rows), run(django_materialized_rows)


_OWNERS: dict[Any, Any] = {}


def _owner_of(model: Any) -> Any:
    if model not in _OWNERS:
        meta = type(
            "Meta",
            (),
            {
                "app_label": "plain_unit",
                "apps": registry,
                "managed": False,
                "db_table": Book._meta.db_table,
            },
        )
        _OWNERS[model] = type(
            f"{model.__name__}Book",
            (models.Model,),
            {
                "__module__": __name__,
                "Meta": meta,
                "author": models.ForeignKey(
                    model, null=True, on_delete=models.DO_NOTHING, related_name="+"
                ),
            },
        )
    return _OWNERS[model]


def is_built_without_init(model: Any, init_list: list[str]) -> bool:
    return plain_from_db(model, FETCH_RAISE_PEERS, init_list) is not None


PLAIN_QUERIES: dict[str, tuple[Callable[[str], Any], list[Any]]] = {
    "root": (lambda alias: PlainAuthor._meta.base_manager.using(alias).all(), AUTHORS),
    "select-related": (
        lambda alias: _owner_of(PlainAuthor)._base_manager.using(alias).select_related("author"),
        [(7, 1, 1, "ann")],
    ),
}
