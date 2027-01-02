"""Models for the system check ``asyncopation.W004`` (their own registry, no tables): managers and QuerySet classes
with a method of their own that Django calls when it reads rows and Asyncopation does not."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest import mock

from django.apps.registry import Apps
from django.core import checks
from django.db import models
from django.db.models import QuerySet
from django.db.models.manager import BaseManager

from asyncopation import AsyncModel, AsyncObjects
from asyncopation._django import own_iteration
from asyncopation._django.save import refuse_steps
from asyncopation.apps import check_skipped_iteration

_registry = Apps()
METHODS = ("_fetch_all", "_prefetch_related_objects", "__iter__", "aiterator", "__aiter__")


def _overriding(name: str) -> Any:
    def method(self: Any, *args: Any, **kwargs: Any) -> Any:
        return getattr(QuerySet, name)(self, *args, **kwargs)

    method.__name__ = name
    return method


def _class(title: str, *bases: type, **attributes: Any) -> Any:
    return type(title, bases, {"__module__": __name__, "__qualname__": title, **attributes})


def _model(title: str, *bases: type, aobjects: bool | None = True, **attributes: Any) -> Any:
    options = attributes.pop("options", {})
    meta = type("Meta", (), {"app_label": "iteration_check", "apps": _registry, **options})
    if aobjects is not False:  # None: takes an inherited one away
        attributes["aobjects"] = AsyncObjects() if aobjects else None
    return _class(title, *(bases or (models.Model,)), Meta=meta, **attributes)


Own = {name: _class(f"Own{name}", QuerySet, **{name: _overriding(name)}) for name in METHODS}
"""A QuerySet class for each method, which overrides that one."""
Rows = Own["_fetch_all"]


class Plain(QuerySet):
    """Changes other methods only."""

    def count(self) -> int:
        return 0

    def recent(self) -> Any:
        return self.filter(pk__gt=1)


class ByHand(models.Manager):
    def get_queryset(self) -> Any:
        return Rows(self.model, using=self._db)


class Failing(models.Manager.from_queryset(Rows)):  # ty: ignore[unsupported-base]
    def get_queryset(self) -> Any:
        raise LookupError("no tenant")


class Methods:
    """For a manager and its QuerySets, without being a QuerySet class."""

    def recent(self) -> Any:
        return None


class FailingWithoutAClass(models.Manager.from_queryset(Methods)):  # ty: ignore[unsupported-base, invalid-argument-type]
    def get_queryset(self) -> Any:
        raise LookupError("no tenant")


class Wrong(models.Manager):
    def get_queryset(self) -> Any:
        return [1, 2]


class OwnAiterator(models.Manager):
    def aiterator(self, chunk_size: int = 2000) -> Any:
        return self.get_queryset().aiterator(chunk_size)


class OnTheBase(BaseManager):
    """Not made by ``from_queryset()``: it has no ``_queryset_class``, and passes names on by itself."""

    def get_queryset(self) -> Any:
        return Rows(self.model, using=self._db)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return getattr(self.get_queryset(), name)


class FailingOnTheBase(OnTheBase):
    """Every name that it does not have asks ``get_queryset()``, and so fails with its error."""

    def get_queryset(self) -> Any:
        raise LookupError("no tenant")


class Factory(models.Manager):
    """Django only calls ``_queryset_class``: it can be a function."""

    _queryset_class: Any = staticmethod(lambda **given: Rows(**given))


_mixin = _class("Mixin", object, __iter__=_overriding("__iter__"))
_MANAGERS: dict[str, dict[str, Any]] = {
    "plain-manager": {"objects": models.Manager()},
    "other-methods": {"objects": Plain.as_manager()},
    "inherited": {"objects": _class("Derived", Rows).as_manager()},
    "mixin-in-front": {"objects": _class("Front", _mixin, QuerySet).as_manager()},
    "mixin-behind": {"objects": _class("Behind", QuerySet, _mixin).as_manager()},
    "django-s-own-again": {
        "objects": _class("Same", QuerySet, _fetch_all=QuerySet._fetch_all).as_manager()
    },
    "back-to-django-s": {
        "objects": _class("Back", Rows, _fetch_all=QuerySet._fetch_all).as_manager()
    },
    "switched-off": {"objects": _class("Off", QuerySet, __iter__=None).as_manager()},
    "from-queryset": {"objects": models.Manager.from_queryset(Rows)()},
    "get-queryset": {"objects": ByHand()},
    "get-queryset-without-from-queryset": {
        "objects": OnTheBase(),
        "options": {"base_manager_name": "objects"},
    },
    "get-queryset-fails": {"objects": Failing()},
    "get-queryset-fails-without-a-class": {"objects": FailingWithoutAClass()},
    "get-queryset-fails-for-every-name": {"objects": FailingOnTheBase()},
    "a-function-makes-the-queryset": {"objects": Factory()},
    "get-queryset-of-something-else": {"objects": Wrong()},
    "second-manager": {"objects": models.Manager(), "rows": Rows.as_manager()},
    "two-managers-of-a-class": {"objects": Rows.as_manager(), "rows": Rows.as_manager()},
    "two-classes-with-the-same-method": {
        "objects": Rows.as_manager(),
        "rows": _class("Other", QuerySet, _fetch_all=_overriding("_fetch_all")).as_manager(),
    },
    "manager-s-aiterator": {"objects": OwnAiterator()},
}
MODELS: dict[str, Any] = {
    name: _model(f"Model{index}", **managers)
    for index, (name, managers) in enumerate(_MANAGERS.items())
}
MODELS |= {
    f"own-{name}": _model(f"Own{index}", objects=Own[name].as_manager())
    for index, name in enumerate(METHODS)
}
MODELS["without-aobjects"] = _model("Without", aobjects=False, objects=Rows.as_manager())
MODELS["aobjects-taken-away"] = _model(
    "Away",
    _model("Base", options={"abstract": True}, objects=Rows.as_manager()),
    aobjects=None,
)
MODELS["async-model"] = _model(
    "Async", AsyncModel, models.Model, aobjects=False, objects=Rows.as_manager()
)
MODELS["proxy"] = _model("Proxy", MODELS["second-manager"], aobjects=False, options={"proxy": True})


def messages(*names: str) -> list[checks.CheckMessage]:
    config: Any = SimpleNamespace(get_models=lambda: [MODELS[name] for name in names])
    return check_skipped_iteration([config])


def reported(name: str) -> list[str]:
    """What the check says about the model, without the sentence that is always the same."""
    return [message.msg.split(", which")[0].partition(".")[2] for message in messages(name)]


def reported_without_django_s_copies(name: str) -> list[str]:
    """The same when Django made the copies of its managers in another way, so that none can be told."""
    with mock.patch.object(own_iteration, "MANAGER_METHOD_CODE", None):
        return reported(name)


def refused_by_a_save(name: str) -> str | None:
    """Why ``asave()`` refuses the model; None: it does not."""
    try:
        refuse_steps(MODELS[name], "asave()")
    except NotImplementedError as error:
        return str(error)
    return None
