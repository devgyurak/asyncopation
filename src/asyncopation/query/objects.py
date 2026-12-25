"""``AsyncObjects``: the ``aobjects`` descriptor and its manager-level object (ADR-0009).

A plain descriptor, not a Django ``Manager``: it defines no ``contribute_to_class``, so it never
lands in ``_meta.managers``, never becomes ``_default_manager`` and never suppresses the implicit
``objects`` (ADR-0006). ``Model.aobjects`` is a new instance of the declared ``AsyncObjects``
(sub)class bound to the accessed class and its default manager. A name on it resolves, first match
wins (ADR-0009 Decision 3):

1. ``model`` and ``name``, which a subclass cannot shadow;
2. the subclass's own attributes (async manager methods, evaluator overrides);
3. the evaluators (``EVALUATORS`` below and ``aiterator``), each on a fresh ``aq()`` of the bound manager;
4. a name Django marks queryset-only (``delete``, ``adelete``) that the manager does not define:
   ``AttributeError``, as on Django's manager (ADR-0013 Decision 1); then the blocking tables of
   ``query/queryset.py`` (sync evaluators, Django's coroutines);
5. the bound manager: a QuerySet method Django copied onto it goes straight to ``aq(manager)``, a
   name the manager defines itself is proxied and its result re-wrapped (Decision 4).

``super()`` never reaches ``__getattr__``: in a subclass it reaches only what this class defines.
No method of a Django manager runs a coroutine here (non-negotiable #1).
"""

from __future__ import annotations

import inspect
from collections.abc import AsyncGenerator, Coroutine, Iterable, Mapping
from types import MemberDescriptorType
from typing import TYPE_CHECKING, Any, NoReturn, Self, overload

from django.db.models import QuerySet

from asyncopation._django import managers as dm
from asyncopation._django.raw import RawQuerySet
from asyncopation.query.queryset import (
    BLOCKED_NAMES,
    aq,
    call_on_manager_queryset,
    manager_queryset,
    refuse_blocked,
    wrap_result,
)
from asyncopation.query.raw import AsyncRawQuerySet

__all__ = ["AsyncObjects"]

# The queryset-only names whose refusal suggests `.all()` first (the others, Django's
# `resolve_expression` or a user's own queryset-only method, get no hint).
_DELETES = frozenset({"delete", "adelete"})

_MISSING = object()

# The manager-level coroutine evaluators (step 3): the single source of their names (`aiterator`, an
# async generator, is the one evaluator beside them).
EVALUATORS = (
    "alist",
    "aget",
    "afirst",
    "alast",
    "aearliest",
    "alatest",
    "acount",
    "aexists",
    "acontains",
    "aaggregate",
    "ain_bulk",
    "aexplain",
    "acreate",
    "abulk_create",
    "aupdate",
    "abulk_update",
    "aget_or_create",
    "aupdate_or_create",
)

# Names a subclass may not shadow (ADR-0009 Decision 3, step 1). The machinery the binding and
# `aq()` rely on uses the reserved prefix `_asyncopation_` instead (documented, not checked): name
# mangling would not separate it from a subclass that is also called `AsyncObjects`.
_PROTECTED = ("model", "name")

# Never proxied to the manager (ADR-0009 Decision 1): the binding slots, and
# `contribute_to_class`, which Django calls on any class-body or `add_to_class` value that has it.
_NOT_PROXIED = frozenset({"_asyncopation_model", "_asyncopation_manager", "contribute_to_class"})


class AsyncObjects:
    """Declare ``aobjects = AsyncObjects()`` on a model, or ``AsyncObjects.attach(Model)``.

    Subclass it to add async manager methods; they do I/O through the evaluators reached from
    ``self`` (``await self.filter(...).aget(...)``) and read the bound model as ``self.model``.
    A subclass must be constructible without arguments (``attach`` calls ``cls()``); its
    ``__init__`` runs once, and every bound object copies the declared object's ``__dict__`` and
    slots. Names starting with ``_asyncopation_`` are reserved for the binding.

    Unlike Django's manager descriptor it does not refuse a swapped-out model (``AUTH_USER_MODEL``
    replacing ``auth.User``): guard A102 reserves the ``swapped`` name for ``compile/scope.py``, so
    attach it to the model that is in use.
    """

    name: str = "aobjects"
    # The slot names of the class and its bases, as stored (computed once per class).
    _asyncopation_slots: tuple[str, ...] = ()
    # The binding: None on the declared (unbound) object.
    _asyncopation_model: Any = None
    _asyncopation_manager: Any = None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls._asyncopation_slots = _slots(cls)
        for attr in _PROTECTED:
            owner = next(klass for klass in cls.__mro__ if attr in vars(klass))
            if owner is not AsyncObjects:
                raise TypeError(
                    f"{cls.__name__} would shadow AsyncObjects.{attr} (defined by "
                    f"{owner.__name__}); give that attribute another name"
                )

    def __set_name__(self, owner: type, name: str) -> None:
        self.name = name

    @overload
    def __get__(self, instance: None, owner: type) -> Self: ...
    @overload
    def __get__(self, instance: object, owner: type | None = None) -> NoReturn: ...
    def __get__(self, instance: Any, owner: Any = None) -> Self:
        if instance is not None:
            raise AttributeError(
                f"{self.name} isn't accessible via {type(instance).__name__} instances"
            )
        if owner is None:
            raise AttributeError(f"{self.name} needs the model class")
        if owner._meta.abstract:
            raise AttributeError(f"{self.name} isn't available; {owner.__name__} is abstract")
        return self._asyncopation_bind(owner, dm.default_manager(owner))

    @classmethod
    def attach(cls, model: type, name: str = "aobjects") -> None:
        """Add the descriptor to a model that cannot declare it (``auth.User``, ``ContentType``)."""
        descriptor = cls()
        descriptor.name = name
        setattr(model, name, descriptor)

    def _asyncopation_bind(self, model: Any, manager: Any) -> Self:
        # Not copy.copy: binding must not run a `__copy__` a subclass defines.
        bound = object.__new__(type(self))
        bound.__dict__.update(self.__dict__)
        # Computed in `__init_subclass__`; recomputed for a class whose own `__init_subclass__`
        # did not reach ours (it skipped `super()`).
        slots = vars(type(self)).get("_asyncopation_slots")
        for slot in _slots(type(self)) if slots is None else slots:
            try:
                value = object.__getattribute__(self, slot)
            except AttributeError:
                continue
            object.__setattr__(bound, slot, value)
        bound._asyncopation_model = model
        bound._asyncopation_manager = manager
        return bound

    def _asyncopation_aq_manager(self, what: str = "aq()") -> Any:
        """The bound manager, for ``aq(Model.aobjects)`` (ADR-0009 Decision 7) and the evaluators."""
        if self._asyncopation_manager is None:
            raise self._asyncopation_unbound(what)
        return self._asyncopation_manager

    def _asyncopation_unbound(self, what: str) -> AttributeError:
        return AttributeError(
            f"{self.name} is not bound to a model; read {what} from the model class "
            f"(Model.{self.name})"
        )

    @property
    def model(self) -> Any:
        """The bound model: the class ``aobjects`` was read from."""
        if self._asyncopation_model is None:
            raise self._asyncopation_unbound("model")
        return self._asyncopation_model

    # -- evaluators (step 3) ---------------------------------------------------------------------
    async def alist(self) -> list[Any]:
        """``await Model.aobjects.alist()``: the rows of a fresh QuerySet (never cached here)."""
        return await aq(self._asyncopation_aq_manager("alist()")).alist()

    async def aget(self, *args: Any, **kwargs: Any) -> Any:
        """The one object matching the arguments, as ``Model.objects.get()``."""
        return await aq(self._asyncopation_aq_manager("aget()")).aget(*args, **kwargs)

    async def afirst(self) -> Any:
        """The first object (ordered by ``pk`` when the QuerySet has no ordering), or ``None``."""
        return await aq(self._asyncopation_aq_manager("afirst()")).afirst()

    async def alast(self) -> Any:
        """The last object (by ``pk`` when the QuerySet has no ordering), or ``None``."""
        return await aq(self._asyncopation_aq_manager("alast()")).alast()

    async def aearliest(self, *fields: Any) -> Any:
        """The first object by ``fields``, or by ``Meta.get_latest_by``."""
        return await aq(self._asyncopation_aq_manager("aearliest()")).aearliest(*fields)

    async def alatest(self, *fields: Any) -> Any:
        """The last object by ``fields``, or by ``Meta.get_latest_by``."""
        return await aq(self._asyncopation_aq_manager("alatest()")).alatest(*fields)

    async def acontains(self, obj: Any) -> bool:
        """Whether the manager's rows have ``obj``."""
        return await aq(self._asyncopation_aq_manager("acontains()")).acontains(obj)

    async def aaggregate(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """The aggregates over every row, by name."""
        return await aq(self._asyncopation_aq_manager("aaggregate()")).aaggregate(*args, **kwargs)

    async def ain_bulk(self, id_list: Any = None, *, field_name: str = "pk") -> dict[Any, Any]:
        """The objects by ``field_name`` (a unique field): those of ``id_list``, or every one."""
        return await aq(self._asyncopation_aq_manager("ain_bulk()")).ain_bulk(
            id_list, field_name=field_name
        )

    async def aexplain(self, *, format: str | None = None, **options: Any) -> str:
        """The database's EXPLAIN output for a query of every row."""
        return await aq(self._asyncopation_aq_manager("aexplain()")).aexplain(
            format=format, **options
        )

    async def acount(self) -> int:
        """The number of rows (``COUNT(*)``)."""
        return await aq(self._asyncopation_aq_manager("acount()")).acount()

    async def aexists(self) -> bool:
        """Whether there is any row (a ``LIMIT 1`` query)."""
        return await aq(self._asyncopation_aq_manager("aexists()")).aexists()

    def aiterator(self, chunk_size: int = 2000) -> AsyncGenerator[Any]:
        """Iterate every row ``chunk_size`` at a time without keeping them, as
        ``Model.objects.aiterator()`` (see ``AsyncQuerySet.aiterator``)."""
        return aq(self._asyncopation_aq_manager("aiterator()")).aiterator(chunk_size)

    def acreate(self, **kwargs: Any) -> Coroutine[Any, Any, Any]:
        """``aq(Model.objects).acreate(**kwargs)``: create an object, save it and return it."""
        return aq(self._asyncopation_aq_manager("acreate()")).acreate(**kwargs)

    def abulk_create(
        self,
        objs: Iterable[Any],
        batch_size: int | None = None,
        ignore_conflicts: bool = False,
        update_conflicts: bool = False,
        update_fields: Iterable[str] | None = None,
        unique_fields: Iterable[str] | None = None,
    ) -> Coroutine[Any, Any, list[Any]]:
        """``aq(Model.objects).abulk_create(objs, ...)``: insert ``objs`` in batches."""
        return aq(self._asyncopation_aq_manager("abulk_create()")).abulk_create(
            objs, batch_size, ignore_conflicts, update_conflicts, update_fields, unique_fields
        )

    def aupdate(self, **kwargs: Any) -> Coroutine[Any, Any, int]:
        """``aq(Model.objects).aupdate(**kwargs)``: update every row of the manager."""
        return aq(self._asyncopation_aq_manager("aupdate()")).aupdate(**kwargs)

    def abulk_update(
        self, objs: Iterable[Any], fields: Iterable[str], batch_size: int | None = None
    ) -> Coroutine[Any, Any, int]:
        """``aq(Model.objects).abulk_update(objs, fields)``: write ``fields`` of ``objs`` in batches."""
        return aq(self._asyncopation_aq_manager("abulk_update()")).abulk_update(
            objs, fields, batch_size
        )

    def aget_or_create(
        self, defaults: Mapping[str, Any] | None = None, **kwargs: Any
    ) -> Coroutine[Any, Any, tuple[Any, bool]]:
        """``aq(Model.objects).aget_or_create(defaults, **kwargs)``: ``(object, created)``."""
        return aq(self._asyncopation_aq_manager("aget_or_create()")).aget_or_create(
            defaults, **kwargs
        )

    def aupdate_or_create(
        self,
        defaults: Mapping[str, Any] | None = None,
        create_defaults: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> Coroutine[Any, Any, tuple[Any, bool]]:
        """``aq(Model.objects).aupdate_or_create(defaults, ...)``: ``(object, created)``."""
        return aq(self._asyncopation_aq_manager("aupdate_or_create()")).aupdate_or_create(
            defaults, create_defaults, **kwargs
        )

    def __repr__(self) -> str:
        # Never touches the database (a Manager's repr does not either).
        if self._asyncopation_model is None:
            return f"<{type(self).__name__} {self.name!r} (unbound)>"
        return f"<{type(self).__name__} of {self._asyncopation_model._meta.label}>"

    # -- steps 4 and 5 ---------------------------------------------------------------------------
    def _asyncopation_queryset_only(self, name: str) -> AttributeError:
        # Django keeps `delete()` / `adelete()` off managers: neither exists here (ADR-0013
        # Decision 1), as `Model.objects.delete` does not; a manager that defines the name keeps
        # the blocking tables.
        hint = (
            f"filter first, e.g. aobjects.all().{name}()"
            if name in _DELETES
            else "Django keeps it off managers"
        )
        return AttributeError(
            f"{type(self).__name__!r} object has no attribute {name!r} (QuerySet.{name}() is "
            f"queryset-only: {hint})"
        )

    if TYPE_CHECKING:  # `__getattr__` runs the manager's

        def raw(
            self,
            raw_query: str,
            params: Any = (),
            translations: dict[str, str] | None = None,
            using: str | None = None,
        ) -> AsyncRawQuerySet: ...

    def __getattr__(self, name: str) -> Any:
        if name in _NOT_PROXIED or (name.startswith("__") and name.endswith("__")):
            # Protocol lookups (copy, pickle, async for) and the binding slots never reach the
            # manager; nor does contribute_to_class (ADR-0009 Decision 1).
            raise AttributeError(name)
        manager = self._asyncopation_manager
        if manager is None:
            raise self._asyncopation_unbound(name)
        if name in BLOCKED_NAMES:
            # Refused before the manager is read: only its class is looked at, so a property of
            # that name never runs. A queryset-only name the manager's class does not define says
            # so first (ADR-0013 Decision 1); a manager's own `adelete` is a coroutine method.
            defined = hasattr(type(manager), name)
            if not defined and dm.is_queryset_only(manager, name):
                raise self._asyncopation_queryset_only(name)
            if defined and name == "adelete":
                raise _refused(manager, name, "is the manager's own adelete()")
            refuse_blocked(name)
        # Read once: the queryset-only test runs only for a name the manager lacks, and an
        # attribute it has (a property, say) is not read a second time below.
        attribute = getattr(manager, name, _MISSING)
        if attribute is _MISSING and dm.is_queryset_only(manager, name):
            raise self._asyncopation_queryset_only(name)
        if dm.is_queryset_copy(manager, name):
            # `manager_method` is `getattr(self.get_queryset(), name)(...)` at call time: the
            # QuerySet comes from `aq(manager)` on each call, one clone fewer than the manager.
            def copied(*args: Any, **kwargs: Any) -> Any:
                return call_on_manager_queryset(manager, name, args, kwargs)

            copied.__name__ = name
            return copied
        try:
            if attribute is _MISSING:
                # Read again for the manager's own AttributeError (its message, or a property's).
                attribute = getattr(manager, name)
        except AttributeError:
            if _is_class_data_descriptor(type(self), name):
                # A property or slot of the class raised and the lookup fell through to here
                # (ADR-0009 Decision 3): say so instead of blaming the manager.
                raise AttributeError(
                    f"{type(self).__name__}.{name} raised AttributeError, and the manager has no "
                    f"attribute {name!r} either"
                ) from None
            raise
        if inspect.iscoroutinefunction(attribute) or inspect.isasyncgenfunction(attribute):
            raise _refused(manager, name, "is a coroutine or an async generator")
        if not callable(attribute) or isinstance(attribute, type):
            if _is_async_value(attribute):
                # The manager owns it: refused, never closed here.
                raise _refused(manager, name, "is an awaitable or an async generator")
            return self._asyncopation_adapt(attribute, manager, django_source=False)
        django_source = (
            name not in vars(manager)
            and getattr(attribute, "__func__", None) in dm.DJANGO_QUERYSET_SOURCES
        )

        def call(*args: Any, **kwargs: Any) -> Any:
            value = attribute(*args, **kwargs)
            if _is_async_value(value):
                _discard(value)
                raise _refused(manager, name, "returned an awaitable or an async generator")
            return self._asyncopation_adapt(value, manager, django_source)

        call.__name__ = name
        call.__doc__ = getattr(attribute, "__doc__", None)
        return call

    def _asyncopation_adapt(self, value: Any, manager: Any, django_source: bool) -> Any:
        """Re-wrap what the manager handed out (ADR-0009 Decision 4): nothing sync leaks."""
        if isinstance(value, dm.BaseManager):
            if value.model is None:
                raise TypeError(
                    f"{type(manager).__name__} returned a manager that is not attached to a model; "
                    f"aobjects can only re-bind a model's manager"
                )
            # `db_manager()`, or any manager a manager method returns (ADR-0009 Decision 4).
            return self._asyncopation_bind(value.model, value)
        if isinstance(value, RawQuerySet):
            return AsyncRawQuerySet(value)
        if isinstance(value, QuerySet):
            if django_source:
                return manager_queryset(value)
            return wrap_result(value)
        return value


def _slots(cls: type) -> tuple[str, ...]:
    """The slot names (as stored, so private ones are mangled) every class of the MRO declares."""
    return tuple(
        name
        for klass in cls.__mro__
        for name, value in vars(klass).items()
        if isinstance(value, MemberDescriptorType)
    )


def _is_class_data_descriptor(cls: type, name: str) -> bool:
    for klass in cls.__mro__:
        if name in vars(klass):
            return inspect.isdatadescriptor(vars(klass)[name])
    return False


def _is_async_value(value: Any) -> bool:
    return inspect.isawaitable(value) or inspect.isasyncgen(value)


def _discard(value: Any) -> None:
    """Close a refused coroutine a call just returned if it has not started (so no thread has).
    A started or closed one (suspended in a task, running, finished, or closed unstarted) is left
    as it is, like a future or task: closing a suspended coroutine leaves the task driving it
    unfinished, and closing a running one raises `ValueError` instead of the refusal. An unstarted
    async generator needs nothing."""
    if inspect.iscoroutine(value) and inspect.getcoroutinestate(value) == inspect.CORO_CREATED:
        value.close()


def _refused(manager: Any, name: str, why: str) -> NotImplementedError:
    return NotImplementedError(
        f"{type(manager).__name__}.{name} {why}: not supported on aobjects, because Django's "
        f"async manager methods run on sync_to_async (a thread); write an async method on an "
        f"AsyncObjects subclass that awaits the evaluators instead"
    )
