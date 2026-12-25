"""Models whose deletion runs code of the project (ADR-0023): ``SET(function)``, a function as the default of a
``SET_DEFAULT`` field and ``on_delete`` handlers. One pair of models per function, in the private registry; the
collect core and Django's ``Collector`` collect them alike."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db import models
from django.db.models import CASCADE, PROTECT, RESTRICT, SET, SET_DEFAULT, SET_NULL
from django.utils.asyncio import async_unsafe

from asyncopation import adelete, aq_base, async_override, async_version_of
from asyncopation.drivers.base import ExecResult
from tests.support.afetch_unit import saved
from tests.support.deletion.models import _Labelled
from tests.support.engine.evaluate import CompileEnv
from tests.support.relations.fake import said

ROWS = (1, 2, 3)
"""The pks of each referring model's rows: 1 and 2 refer to target 1, 3 to target 2."""


def _pair(name: str, on_delete: Any, **options: Any) -> tuple[Any, Any]:
    """``<name>Target`` and ``<name>``, which refers to it."""
    module = {"__module__": __name__}
    target = type(f"{name}Target", (_Labelled,), dict(module))
    options = {"null": True, "related_name": "children", **options}
    fields = {
        "target": models.ForeignKey(target, on_delete=on_delete, **options),
        "note": models.CharField(max_length=10),
    }
    return target, type(name, (_Labelled,), {**module, **fields})


# -- values ------------------------------------------------------------------------------------------------
def sentinel() -> int:
    return 2


def default_key() -> int:
    return 2


def default_object() -> Any:
    return DefaultObjectTarget(pk=2)


# -- handlers ----------------------------------------------------------------------------------------------
def cascade(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    CASCADE(collector, field, sub_objs, using)


def protect(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    PROTECT(collector, field, sub_objs, using)


def restrict(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    RESTRICT(collector, field, sub_objs, using)


def split(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    """Deletes the first row and sets the others to NULL; reads a field no relation refers to."""
    rows = sorted(sub_objs, key=lambda row: (row.note, row.pk))
    collector.collect(rows[:1], field.remote_field.model, True, source_attr=field.name)
    collector.add_field_update(field, None, rows[1:])
    collector.add_dependency(field.remote_field.model, field.model)


def set_null_lazily(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    SET_NULL(collector, field, sub_objs, using)


set_null_lazily.lazy_sub_objs = True  # ty: ignore[missing-attribute]


def collect_and_protect(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    """Django has collected the rows when the error comes."""
    collector.collect(sub_objs, field.remote_field.model, True)
    PROTECT(collector, field, sub_objs, using)


def two_updates(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    """The later update of a row wins, so their order matters."""
    collector.add_field_update(field, 2, sub_objs)
    collector.add_field_update(field, None, sub_objs)


def change_the_list(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    rows = list(sub_objs)
    collector.collect(rows, field.remote_field.model, True)
    rows.clear()


def collect_and_fail(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    """The rows are protected themselves: in Django the handler does not get to its own error."""
    collector.collect(sub_objs, field.remote_field.model, True)
    raise ValueError("the handler failed")


SetCallableTarget, SetCallable = _pair("OwnSetCallable", SET(sentinel))
DefaultKeyTarget, DefaultKey = _pair("OwnDefaultKey", SET_DEFAULT, default=default_key)
DefaultObjectTarget, DefaultObject = _pair("OwnDefaultObject", SET_DEFAULT, default=default_object)
CascadeTarget, Cascade = _pair("OwnCascade", cascade)
ProtectTarget, Protect = _pair("OwnProtect", protect)
RestrictTarget, Restrict = _pair("OwnRestrict", restrict)
SplitTarget, Split = _pair("OwnSplit", split)
LazyTarget, Lazy = _pair("OwnLazy", set_null_lazily)
CollectProtectTarget, CollectProtect = _pair("OwnCollectProtect", collect_and_protect)
TwoUpdatesTarget, TwoUpdates = _pair("OwnTwoUpdates", two_updates)
ChangedListTarget, ChangedList = _pair("OwnChangedList", change_the_list)
CollectFailTarget, CollectFail = _pair("OwnCollectFail", collect_and_fail)


class Protecting(_Labelled):
    parent = models.ForeignKey(CollectFail, on_delete=PROTECT, related_name="protecting")


PAIRS: dict[str, tuple[Any, Any]] = {
    "own-set-callable": (SetCallableTarget, SetCallable),
    "own-default-key": (DefaultKeyTarget, DefaultKey),
    "own-default-object": (DefaultObjectTarget, DefaultObject),
    "own-cascade": (CascadeTarget, Cascade),
    "own-protect": (ProtectTarget, Protect),
    "own-restrict": (RestrictTarget, Restrict),
    "own-split": (SplitTarget, Split),
    "own-lazy": (LazyTarget, Lazy),
    "own-collect-protect": (CollectProtectTarget, CollectProtect),
    "own-two-updates": (TwoUpdatesTarget, TwoUpdates),
    "own-changed-list": (ChangedListTarget, ChangedList),
    "own-collect-fail": (CollectFailTarget, CollectFail),
}
RAISING = ["own-collect-fail", "own-collect-protect", "own-protect", "own-restrict"]
"""The cases that end in Django's ``ProtectedError`` or ``RestrictedError``."""


def rows() -> list[Any]:
    """Two targets per pair and the rows that refer to them."""
    found: list[Any] = []
    for target, referrer in PAIRS.values():
        found += [target(pk=1), target(pk=2)]
        found += [
            referrer(pk=pk, target_id=owner, note=note)
            for pk, owner, note in zip(ROWS, (1, 1, 2), "bac", strict=True)
        ]
    return [*found, Protecting(pk=1, parent_id=1)]


# -- declared async versions ---------------------------------------------------------------------------------
CALLS: list[Any] = []
"""What the async versions below were called with."""


def blocking() -> int:
    """Stands for a function that queries: it must not be called when its async version is declared."""
    raise AssertionError("the synchronous function was called")


def blocking_object() -> Any:
    raise AssertionError("the synchronous function was called")


def blocking_handler(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    raise AssertionError("the synchronous handler was called")


@async_version_of(blocking)
async def ablocking() -> int:
    CALLS.append("ablocking")
    return 2


@async_version_of(blocking_object)
async def ablocking_object() -> Any:
    CALLS.append("ablocking_object")
    return VersionedObjectTarget(pk=2)


@async_version_of(blocking_handler)
async def ablocking_handler(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    CALLS.append(("ablocking_handler", field.name, [row.pk for row in sub_objs], using))
    CALLS.append([sorted(row.get_deferred_fields()) for row in sub_objs])
    collector.add_field_update(field, 2, sub_objs)


VersionedSetTarget, VersionedSet = _pair("OwnVersionedSet", SET(blocking))
VersionedDefaultTarget, VersionedDefault = _pair(
    "OwnVersionedDefault", SET_DEFAULT, default=blocking
)
VersionedObjectTarget, VersionedObject = _pair(
    "OwnVersionedObject", SET_DEFAULT, default=blocking_object
)
VersionedHandlerTarget, VersionedHandler = _pair("OwnVersionedHandler", blocking_handler)
VERSIONED: dict[str, tuple[Any, Any]] = {
    "set": (VersionedSetTarget, VersionedSet),
    "default": (VersionedDefaultTarget, VersionedDefault),
    "default-object": (VersionedObjectTarget, VersionedObject),
    "handler": (VersionedHandlerTarget, VersionedHandler),
}


def versioned_rows() -> list[Any]:
    return [
        row
        for target, referrer in VERSIONED.values()
        for row in (target(pk=1), target(pk=2), referrer(pk=1, target_id=1, note="a"))
    ]


# -- deleting on the recording driver -------------------------------------------------------------------------
@dataclass(frozen=True)
class Deletion:
    error: BaseException | None
    calls: list[Any]
    statements: list[str]
    parameters: list[tuple[Any, ...]]

    @property
    def notes(self) -> str:
        return " ".join(getattr(self.error, "__notes__", []))


async def delete_first(env: CompileEnv, target: Any, *queued: Any) -> Deletion:
    """``adelete(target(pk=1))``."""
    CALLS.clear()
    env.default.queue(*queued)
    error = None
    try:
        await adelete(saved(target(pk=1)))
    except Exception as exc:
        error = exc
    statements = [s for s in env.default.statements if s.sql]
    return Deletion(error, list(CALLS), said(env), [tuple(s.params or ()) for s in statements])


def row_of(pk: int = 1, target: int = 1) -> tuple[Any, ...]:
    return (pk, target, "a")


# -- a QuerySet class with a version of update() ---------------------------------------------------------------
class VersionedUpdates(models.QuerySet):
    def update(self, **kwargs: Any) -> int:
        raise AssertionError("the synchronous method was called")

    @async_override
    async def aupdate(self, **kwargs: Any) -> int:
        CALLS.append(("aupdate", kwargs))
        return await aq_base(self).aupdate(**kwargs, note="set null")


class UpdatedTarget(_Labelled):
    pass


class Updated(_Labelled):
    target = models.ForeignKey(UpdatedTarget, on_delete=SET_NULL, null=True)
    note = models.CharField(max_length=10)
    objects = VersionedUpdates.as_manager()

    class Meta(_Labelled.Meta):
        abstract = False
        base_manager_name = "objects"


class UnversionedUpdates(models.QuerySet):
    def update(self, **kwargs: Any) -> int:
        raise AssertionError("the synchronous method was called")


class NotUpdatedTarget(_Labelled):
    pass


class NotUpdated(_Labelled):
    target = models.ForeignKey(NotUpdatedTarget, on_delete=set_null_lazily, null=True)
    note = models.CharField(max_length=10)
    objects = UnversionedUpdates.as_manager()

    class Meta(_Labelled.Meta):
        abstract = False
        base_manager_name = "objects"


# -- a default of a field class of the project -----------------------------------------------------------------
class OwnDefaultForeignKey(models.ForeignKey):
    def get_default(self) -> Any:
        return super().get_default()


class OwnFieldTarget(_Labelled):
    pass


class OwnField(_Labelled):
    target = OwnDefaultForeignKey(OwnFieldTarget, on_delete=SET_DEFAULT, default=blocking)
    note = models.CharField(max_length=10)


# -- code that cannot run on the event loop ------------------------------------------------------------------
@async_unsafe
def querying() -> Any:
    """Refused on the event loop as the first query of a function is."""


@async_unsafe
def querying_default() -> Any: ...


@async_unsafe
def querying_handler(collector: Any, field: Any, sub_objs: Any, using: str) -> None: ...


async def coroutine_value() -> int:
    raise AssertionError("it ran")


async def coroutine_handler(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    raise AssertionError("it ran")


class CallableObject:
    async def __call__(self) -> int:
        raise AssertionError("it ran")


def _reads_data_late(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    collector.collect(sub_objs)
    collector.data  # noqa: B018


def _uses_sort(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    collector.sort()


kept: list[Any] = []


def _keeps_the_collector(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    kept[:] = [collector, field]


QueryingSetTarget, _ = _pair("OwnQueryingSet", SET(querying))
QueryingDefaultTarget, _ = _pair("OwnQueryingDefault", SET_DEFAULT, default=querying_default)
QueryingHandlerTarget, _ = _pair("OwnQueryingHandler", querying_handler)
CoroutineSetTarget, _ = _pair("OwnCoroutineSet", SET(coroutine_value))
CoroutineObjectTarget, _ = _pair("OwnCoroutineObject", SET(CallableObject()))
CoroutineHandlerTarget, _ = _pair("OwnCoroutineHandler", coroutine_handler)
ReadsDataTarget, _ = _pair("OwnReadsData", _reads_data_late)
UsesSortTarget, _ = _pair("OwnUsesSort", _uses_sort)
KeepsCollectorTarget, _ = _pair("OwnKeepsCollector", _keeps_the_collector)

LOUD: dict[str, tuple[Any, list[Any], str]] = {
    "set": (QueryingSetTarget, [[row_of()]], "querying queries the database"),
    "default": (QueryingDefaultTarget, [[row_of()]], "querying_default queries the database"),
    "handler": (QueryingHandlerTarget, [[row_of()]], "querying_handler queries the database"),
}
REFUSED: dict[str, tuple[Any, list[Any], str]] = {
    "coroutine-value": (CoroutineSetTarget, [[row_of()]], "coroutine_value answered an awaitable"),
    "coroutine-object": (CoroutineObjectTarget, [[row_of()]], "answered an awaitable"),
    "coroutine-handler": (
        CoroutineHandlerTarget,
        [[row_of()]],
        "coroutine_handler answered an awaitable",
    ),
    "data-after-a-call": (ReadsDataTarget, [[row_of()]], "collector.data was read after a call"),
    "update-of-a-queryset": (NotUpdatedTarget, [], "UnversionedUpdates overrides update()"),
    "own-get-default": (
        OwnFieldTarget,
        [[row_of()]],
        "OwnDefaultForeignKey overrides get_default()",
    ),
    "another-attribute": (UsesSortTarget, [[row_of()]], "collector.sort is not available"),
}


async def call_a_kept_collector(env: CompileEnv) -> None:
    await delete_first(env, KeepsCollectorTarget, [row_of()], ExecResult(rowcount=1))
    collector, field = kept
    collector.add_field_update(field, None, [])
