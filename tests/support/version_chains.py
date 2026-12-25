"""Classes that derive from one another and each declare an async version of the same method: the base functions
go on from one to the next, as ``super()`` does (ADR-0023 Decision 3)."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.db import models

from asyncopation import (
    AsyncModel,
    adelete,
    adelete_base,
    aq,
    aq_base,
    asave,
    asave_base,
    async_override,
)
from tests.support.afetch_unit import saved
from tests.support.engine.evaluate import CompileEnv
from tests.support.relations.fake import said
from tests.support.relations.models import Named, _meta
from tests.support.writes.fake import count, rows

LOG: list[str] = []


def _never(self: Any, *args: Any, **kwargs: Any) -> Any:
    raise AssertionError("a synchronous method ran on the event loop")


# -- QuerySet and manager classes ------------------------------------------------------------------------------
class SoftQuerySet(models.QuerySet):
    delete = update = _never

    @async_override
    async def adelete(self) -> Any:
        LOG.append("soft")
        return await aq(self).aupdate(name="deleted")

    @async_override
    async def aupdate(self, **kwargs: Any) -> Any:
        LOG.append("soft update")
        return await aq_base(self).aupdate(**kwargs)

    async def apurge(self) -> Any:
        """``super().delete()`` in a method of another name: this class is left out, whoever calls."""
        return await aq_base(self).adelete()

    async def abefore_update(self) -> None:
        """For the classes that derive from this one."""


class AuditedQuerySet(SoftQuerySet):
    delete = update = _never

    @async_override
    async def adelete(self) -> Any:
        LOG.append("audited")
        return await aq_base(self).adelete()

    @async_override
    async def aupdate(self, **kwargs: Any) -> Any:
        LOG.append("audited update")
        return await aq_base(self).aupdate(**kwargs)


class PurgingQuerySet(SoftQuerySet):
    """Its version calls a method that uses the base function itself."""

    delete = _never

    @async_override
    async def adelete(self) -> Any:
        LOG.append("purging")
        return await self.apurge()


class Retiring(SoftQuerySet):
    """It has no version, so the parent's is the next one."""

    async def aretire(self) -> Any:
        return await aq_base(self).adelete()

    async def aretire_in_a_task(self) -> Any:
        return await asyncio.gather(*(call() for call in [lambda: aq_base(self).adelete()]))


class Hooked(SoftQuerySet):
    update = _never

    @async_override
    async def aupdate(self, **kwargs: Any) -> Any:
        LOG.append("hooked update")
        await self.abefore_update()
        return await aq_base(self).aupdate(**kwargs)


class Hooking(Hooked):
    """The version of its parent calls a method that this class overrides."""

    async def abefore_update(self) -> None:
        if "hook" not in LOG:
            LOG.append("hook")
            await aq_base(self).adelete()


class PastItsOwn(SoftQuerySet):
    """`super().delete()` in another method leaves the class's own `delete()` out, as it should."""

    delete = _never

    async def aretire(self) -> Any:
        return await aq_base(self).adelete()


class NoOverrideOfItsOwn(SoftQuerySet):
    @async_override
    async def adelete(self) -> Any:
        LOG.append("no override")
        return await aq_base(self).adelete()


class Twice(SoftQuerySet):
    """The first call has returned when the second one asks which class calls."""

    delete = _never

    @async_override
    async def adelete(self) -> Any:
        await aq_base(self).adelete()
        return await aq_base(self).adelete()


async def through_a_function(queryset: Any, **named: Any) -> Any:
    """A base function called outside of every class."""
    return await aq_base(queryset, **named).adelete()


class Delegating(SoftQuerySet):
    delete = _never

    @async_override
    async def adelete(self) -> Any:
        LOG.append("delegating")
        return await through_a_function(self, behind=Delegating)


def _one_function(klass: str) -> Any:
    async def adelete(self: Any) -> Any:
        LOG.append(klass)
        return await aq_base(self).adelete()

    return async_override(adelete)


class MadeByAFunction(models.QuerySet):
    delete = _never
    adelete = _one_function("made")


class MadeByAFunctionAgain(MadeByAFunction):
    delete = _never
    adelete = _one_function("made again")


class SameFunction(models.QuerySet):
    delete = _never

    @async_override
    async def adelete(self) -> Any:
        LOG.append("shared")
        return await aq_base(self).adelete()


class SameFunctionAgain(SameFunction):
    delete = _never
    adelete = SameFunction.adelete


_TEXT = """
async def adelete(self):
    LOG.append("same text")
    return await aq_base(self).adelete()
"""


def _in_a_file(name: str) -> Any:
    """The code of two of these is equal, though each is a function of its own."""
    found: dict[str, Any] = {}
    exec(compile(_TEXT, name, "exec"), globals(), found)
    return async_override(found["adelete"])


class SameText(models.QuerySet):
    delete = _never
    adelete = _in_a_file("one.py")


class SameTextAgain(SameText):
    delete = _never
    adelete = _in_a_file("another.py")


def _logged(method: Any) -> Any:
    @functools.wraps(method)
    async def around(self: Any) -> Any:
        LOG.append("decorated")
        return await method(self)

    return around


class OtherShapes(SoftQuerySet):
    """The call stands in the body of this class, whatever became of the function."""

    @_logged
    async def adecorated(self) -> Any:
        return await aq_base(self).adelete()

    @property
    def retired(self) -> Any:
        return aq_base(self).adelete()

    @staticmethod
    async def astatic(queryset: Any) -> Any:
        return await aq_base(queryset).adelete()


async def _added_later(self: Any) -> Any:
    return await aq_base(self).adelete()


async def through_a_method_added_later() -> Any:
    class Extended(SoftQuerySet):
        async def aretire(self) -> Any:
            return await aq_base(self).adelete()

    queryset: Any = Extended(HardChild)
    await queryset.aretire()
    Extended.alater = _added_later
    return await queryset.alater()


class Legacy(models.QuerySet):
    """Of another package: a method without an async version."""

    delete = _never


class StandsForLegacy(Legacy):
    """Its version does the work of the inherited `delete()`; what its other method calls is that `delete()`."""

    @async_override
    async def adelete(self) -> Any:
        LOG.append("stands")
        return await aq_base(self).adelete()

    async def aretire(self) -> Any:
        return await aq_base(self).adelete()


class LeavesItToAnotherMethod(Legacy):
    @async_override
    async def adelete(self) -> Any:
        return await self.adelete_rows()

    async def adelete_rows(self) -> Any:
        return await aq_base(self).adelete()


class HelperOfLegacy(Legacy):
    async def aretire(self) -> Any:
        return await aq_base(self).adelete()


class InFrontOfTheHelper(HelperOfLegacy):
    @async_override
    async def adelete(self) -> Any:
        return await aq_base(self).adelete()


class AuditMixin:
    """It has more to do and knows no other class."""

    @async_override
    async def adelete(self) -> Any:
        LOG.append("audit")
        return await aq_base(self).adelete()


class AuditedLegacy(AuditMixin, Legacy):
    """Its version stands for `Legacy.delete()`, which the one of the mixin passes."""

    delete = _never

    @async_override
    async def adelete(self) -> Any:
        LOG.append("audited legacy")
        return await aq_base(self).adelete()

    async def aretire(self) -> Any:
        return await aq_base(self).adelete()


class AuditedStandsForLegacy(AuditMixin, Legacy):
    @async_override
    async def adelete(self) -> Any:
        LOG.append("stands")
        return await aq_base(self).adelete()

    async def aretire(self) -> Any:
        return await aq_base(self).adelete()


class NamesTheClassBehind(StandsForLegacy):
    """`super(StandsForLegacy, self).delete()`: its version stands for nothing behind the class it names."""

    @async_override
    async def adelete(self) -> Any:
        return await aq_base(self, behind=StandsForLegacy).adelete()


async def _of_another_object() -> Any:
    return await AuditMixin.adelete(CallsAFunctionForAnother(HardChild))


class CallsAFunctionForAnother(AuditedStandsForLegacy):
    """The version of the other object did not run: this one, on the stack, does not count for it."""

    @async_override
    async def adelete(self) -> Any:
        return await _of_another_object()


class LeavesItToAMethod(models.QuerySet):
    """Both spellings; the base function is called in a method of another name."""

    delete = _never

    @async_override
    async def adelete(self) -> Any:
        return await self.adelete_rows()

    async def adelete_rows(self) -> Any:
        return await aq_base(self).adelete()


class SyncOnlyInFront(LeavesItToAMethod):
    """Python calls the inherited `adelete()`, past this one."""

    delete = _never


class SyncOnlyMixin:
    delete = _never


class PastAMixin(SyncOnlyMixin, LeavesItToAMethod):
    """Python's `super()` goes to the next `adelete()`, past the mixin's `delete()`."""

    delete = _never

    @async_override
    async def adelete(self) -> Any:
        return await super().adelete()


class WrappedByTheNext(models.QuerySet):
    delete = _never

    @async_override
    async def adelete(self) -> Any:
        LOG.append("front")
        return await aq_base(self).adelete()


class WrapsTheOneInFront(models.QuerySet):
    """`functools.wraps` for the signature alone: the function was not written here."""

    delete = _never

    @async_override
    @functools.wraps(WrappedByTheNext.adelete)
    async def adelete(self) -> Any:
        LOG.append("back")
        return await aq(self).aupdate(name="deleted")


class FrontAndBack(WrappedByTheNext, WrapsTheOneInFront):
    pass


class Naming(AuditedQuerySet):
    async def apurge_all(self) -> Any:
        """`super(SoftQuerySet, self).delete()`."""
        return await aq_base(self, behind=SoftQuerySet).adelete()


class Between(SameFunction):
    delete = _never

    @async_override
    async def adelete(self) -> Any:
        LOG.append("between")
        return await aq_base(self).adelete()


class SameFunctionInFront(Between):
    """`super()` in the function means the class it was written in: in Django the one between is passed by too."""

    delete = _never
    adelete = SameFunction.adelete


class FirstManager(models.Manager):
    create = _never

    @async_override
    async def acreate(self, **kwargs: Any) -> Any:
        LOG.append("first manager")
        return await aq_base(self).acreate(**{**kwargs, "name": "first"})


class SecondManager(FirstManager):
    create = _never

    @async_override
    async def acreate(self, **kwargs: Any) -> Any:
        LOG.append("second manager")
        return await aq_base(self).acreate(**kwargs)


class PlainManager(models.Manager):
    create = _never


class AboveAPlainManager(PlainManager):
    create = _never

    @async_override
    async def acreate(self, **kwargs: Any) -> Any:
        return await aq_base(self).acreate(**kwargs)

    @classmethod
    def create_manager(cls, model: Any) -> Any:
        manager = cls()
        manager.model = model
        return manager


class UnmarkedQuerySet(models.QuerySet):
    async def adelete(self) -> Any:
        raise AssertionError("Django's would run in a thread")


class AboveUnmarked(UnmarkedQuerySet):
    @async_override
    async def adelete(self) -> Any:
        return await aq_base(self).adelete()


class Managed(Named):
    objects = SecondManager()

    Meta = _meta()


# -- models ----------------------------------------------------------------------------------------------------
class SoftModel(Named):
    Meta = _meta(abstract=True)

    delete = save = _never

    @async_override
    async def adelete(self, **kwargs: Any) -> Any:  # ty: ignore[incompatible-method-override]
        LOG.append(" ".join(["soft", *sorted(kwargs)]))
        return await aq(models.QuerySet(type(self)).filter(pk=self.pk)).aupdate(name="deleted")

    @async_override
    async def asave(self, **kwargs: Any) -> None:  # ty: ignore[incompatible-method-override]
        LOG.append(" ".join(["soft save", *sorted(kwargs)]))
        await asave_base(self, **kwargs)


class ChildModel(SoftModel):
    Meta = _meta()

    delete = save = _never

    @async_override
    async def adelete(self, **kwargs: Any) -> Any:
        LOG.append(f"child {sorted(kwargs)}")
        return await adelete_base(self, **kwargs)

    @async_override
    async def asave(self, **kwargs: Any) -> None:
        LOG.append(f"child save {sorted(kwargs)}")
        await asave_base(self, **kwargs)


class HardChild(SoftModel):
    """No method of its own: outside of the version of its parent, the base function leaves that one out."""

    Meta = _meta()


class BehindTheMixin(AsyncModel, SoftModel):
    Meta = _meta()

    delete = save = _never

    @async_override
    async def adelete(self, **kwargs: Any) -> Any:
        LOG.append("in front")
        return await adelete_base(self, **kwargs)

    async def asave(self, **kwargs: Any) -> None:
        LOG.append("in front save")
        await super().asave(**kwargs)


class OnlyBehind(AsyncModel, SoftModel):
    Meta = _meta()


class WithoutSoftDelete(Named):
    """Its version stands for its own ``delete()``: the port is behind it."""

    Meta = _meta()

    delete = _never

    @async_override
    async def adelete(self, **kwargs: Any) -> Any:  # ty: ignore[incompatible-method-override]
        LOG.append("alone")
        return await adelete_base(self, **kwargs)


class PlainAsyncModel(AsyncModel, Named):
    """The methods of the mixin are no version that a call from outside would skip."""

    Meta = _meta()


class RetiringModel(SoftModel):
    Meta = _meta()

    async def aretire(self) -> Any:
        return await adelete_base(self)

    async def apublish(self) -> None:
        await asave_base(self, force_update=True)


class LegacyModel(Named):
    Meta = _meta(abstract=True)

    delete = _never
    save = _never


class StandsForLegacyModel(LegacyModel):
    Meta = _meta()

    @async_override
    async def adelete(self, **kwargs: Any) -> Any:  # ty: ignore[incompatible-method-override]
        return await adelete_base(self, **kwargs)

    @async_override
    async def asave(self, **kwargs: Any) -> None:  # ty: ignore[incompatible-method-override]
        await asave_base(self, **kwargs)

    async def aretire(self) -> Any:
        return await adelete_base(self)

    async def apublish(self) -> None:
        await asave_base(self)


class StandsForLegacyAsyncModel(AsyncModel, LegacyModel):
    """The same with ``super()``, which ends in the mixin's methods."""

    Meta = _meta()

    async def adelete(self, **kwargs: Any) -> Any:
        LOG.append("stands")
        return await super().adelete(**kwargs)

    async def aretire(self) -> Any:
        return await super().adelete()


class HelpedModel(Named):
    """Both spellings, with the base functions in methods of another name."""

    Meta = _meta(abstract=True)

    delete = _never
    save = _never

    @async_override
    async def adelete(self, **kwargs: Any) -> Any:  # ty: ignore[incompatible-method-override]
        return await self.adelete_row()

    async def adelete_row(self) -> Any:
        return await adelete_base(self)

    @async_override
    async def asave(self, **kwargs: Any) -> None:  # ty: ignore[incompatible-method-override]
        await asave_base(self, **kwargs)


class SyncOnlyModel(HelpedModel):
    Meta = _meta()

    delete = _never
    save = _never


class TimedAsyncModel(AsyncModel, Named):
    """The coroutine of the mixin runs in another task than the one that asked for it."""

    Meta = _meta(abstract=True)

    delete = _never

    async def adelete(self, **kwargs: Any) -> Any:
        LOG.append("timed")
        return await asyncio.wait_for(super().adelete(**kwargs), 5)

    @async_override
    async def asave(self, **kwargs: Any) -> None:
        await super().asave(**kwargs)


class Timed(TimedAsyncModel):
    Meta = _meta()


class SyncOnlyAsyncModel(TimedAsyncModel):
    Meta = _meta()

    delete = _never
    save = _never


class AsksForAnother(AsyncModel, LegacyModel):
    """`hard()` returns the coroutine of `super()`, which the version of another object awaits."""

    Meta = _meta()

    async def adelete(self, **kwargs: Any) -> Any:
        return await _of(AsksForAnother).hard()

    def hard(self) -> Any:
        return super().adelete()


class MarkedUser(AbstractBaseUser):
    """`AbstractBaseUser.save()` is ported, so no version has to stand for it."""

    name = models.CharField(max_length=20)

    Meta = _meta()

    async def publish(self) -> None:
        await asave_base(self, force_update=True)


class NewerDelete(SoftModel):
    Meta = _meta()

    delete = _never


class TwinOfTheMixin(AsyncModel, Named):
    Meta = _meta()

    delete = _never

    async def adelete(self, **kwargs: Any) -> Any:
        LOG.append("twin")
        return await super().adelete(**kwargs)


class TwinBelowATwin(TwinOfTheMixin):
    """The base function goes on with an ``async def`` twin of an ``AsyncModel``, which needs no mark."""

    Meta = _meta(proxy=True)

    delete = _never

    async def adelete(self, **kwargs: Any) -> Any:
        LOG.append("twin below")
        return await adelete_base(self, **kwargs)


class MarkedAboveATwin(TwinOfTheMixin):
    """The same, in a marked method."""

    Meta = _meta(proxy=True)

    delete = _never

    @async_override
    async def adelete(self, **kwargs: Any) -> Any:
        LOG.append("marked")
        return await adelete_base(self, **kwargs)


# -- calls -----------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Chain:
    log: list[str]
    statements: list[str]


def _of(model: Any) -> Any:
    return saved(model(pk=1, name="n"))


CHAINS: dict[str, tuple[Callable[[], Awaitable[Any]], Chain]] = {
    "queryset": (
        lambda: aq(AuditedQuerySet(HardChild)).adelete(),
        Chain(
            ["audited", "soft", "audited update", "soft update"],
            ["UPDATE relation_refusals_hardchild"],
        ),
    ),
    "queryset-through-another-method": (
        lambda: aq(PurgingQuerySet(HardChild)).adelete(),
        Chain(["purging"], ["begin", "DELETE relation_refusals_hardchild", "commit"]),
    ),
    "queryset-without-the-synchronous-method": (
        lambda: aq(NoOverrideOfItsOwn(HardChild)).adelete(),
        Chain(["no override", "soft", "soft update"], ["UPDATE relation_refusals_hardchild"]),
    ),
    "queryset-twice": (
        lambda: aq(Twice(HardChild)).adelete(),
        Chain(["soft", "soft update"] * 2, ["UPDATE relation_refusals_hardchild"] * 2),
    ),
    "queryset-through-a-function-that-names-the-class": (
        lambda: aq(Delegating(HardChild)).adelete(),
        Chain(["delegating", "soft", "soft update"], ["UPDATE relation_refusals_hardchild"]),
    ),
    "queryset-with-one-function-twice": (
        lambda: aq(SameFunctionAgain(HardChild)).adelete(),
        Chain(["shared"], ["begin", "DELETE relation_refusals_hardchild", "commit"]),
    ),
    "queryset-in-a-method-of-the-class-with-the-version": (
        lambda: SoftQuerySet(HardChild).apurge(),
        Chain([], ["begin", "DELETE relation_refusals_hardchild", "commit"]),
    ),
    "queryset-in-a-method-of-a-class-without-a-version": (
        lambda: Retiring(HardChild).aretire(),
        Chain(["soft", "soft update"], ["UPDATE relation_refusals_hardchild"]),
    ),
    "queryset-in-a-function-inside-of-a-method": (
        lambda: Retiring(HardChild).aretire_in_a_task(),
        Chain(["soft", "soft update"], ["UPDATE relation_refusals_hardchild"]),
    ),
    "queryset-in-a-hook-of-the-parent-s-version": (
        lambda: aq(Hooking(HardChild)).aupdate(name="x"),
        Chain(
            ["hooked update", "hook", "soft", "hooked update", "soft update", "soft update"],
            ["UPDATE relation_refusals_hardchild"] * 2,
        ),
    ),
    "queryset-with-one-function-around-another": (
        lambda: aq(SameFunctionInFront(HardChild)).adelete(),
        Chain(["shared"], ["begin", "DELETE relation_refusals_hardchild", "commit"]),
    ),
    "queryset-with-the-same-text-in-two-files": (
        lambda: aq(SameTextAgain(HardChild)).adelete(),
        Chain(["same text"] * 2, ["begin", "DELETE relation_refusals_hardchild", "commit"]),
    ),
    "queryset-in-a-decorated-method": (
        lambda: OtherShapes(HardChild).adecorated(),
        Chain(["decorated", "soft", "soft update"], ["UPDATE relation_refusals_hardchild"]),
    ),
    "queryset-in-a-property": (
        lambda: OtherShapes(HardChild).retired,
        Chain(["soft", "soft update"], ["UPDATE relation_refusals_hardchild"]),
    ),
    "queryset-in-a-static-method": (
        lambda: OtherShapes.astatic(OtherShapes(HardChild)),
        Chain(["soft", "soft update"], ["UPDATE relation_refusals_hardchild"]),
    ),
    "queryset-in-a-method-added-later": (
        through_a_method_added_later,
        Chain(["soft", "soft update"] * 2, ["UPDATE relation_refusals_hardchild"] * 2),
    ),
    "queryset-with-a-version-for-the-inherited-method": (
        lambda: aq(StandsForLegacy(HardChild)).adelete(),
        Chain(["stands"], ["begin", "DELETE relation_refusals_hardchild", "commit"]),
    ),
    "queryset-with-a-version-that-another-one-passes-on-for": (
        lambda: aq(AuditedStandsForLegacy(HardChild)).adelete(),
        Chain(["stands", "audit"], ["begin", "DELETE relation_refusals_hardchild", "commit"]),
    ),
    "queryset-with-a-version-that-wraps-another": (
        lambda: aq(FrontAndBack(HardChild)).adelete(),
        Chain(["front", "back"], ["UPDATE relation_refusals_hardchild"]),
    ),
    "queryset-named-in-a-method": (
        lambda: Naming(HardChild).apurge_all(),
        Chain([], ["begin", "DELETE relation_refusals_hardchild", "commit"]),
    ),
    "async-model-with-a-twin-for-the-inherited-method": (
        lambda: adelete(_of(StandsForLegacyAsyncModel)),
        Chain(["stands"], ["DELETE relation_refusals_standsforlegacyasyncmodel"]),
    ),
    "queryset-named": (
        lambda: through_a_function(SoftQuerySet(HardChild), behind=SoftQuerySet),
        Chain([], ["begin", "DELETE relation_refusals_hardchild", "commit"]),
    ),
    "manager": (
        lambda: aq(Managed.objects).acreate(name="n"),
        Chain(["second manager", "first manager"], ["INSERT relation_refusals_managed"]),
    ),
    "model": (
        lambda: adelete(_of(ChildModel), using="default"),
        Chain(["child ['using']", "soft using"], ["UPDATE relation_refusals_childmodel"]),
    ),
    "model-saved": (
        lambda: asave(_of(ChildModel), force_update=True),
        Chain(
            ["child save ['force_update']", "soft save force_update"],
            ["UPDATE relation_refusals_childmodel"],
        ),
    ),
    "model-in-a-method-of-a-class-without-a-version": (
        lambda: _of(RetiringModel).aretire(),
        Chain(["soft"], ["UPDATE relation_refusals_retiringmodel"]),
    ),
    "model-saved-in-a-method-of-a-class-without-a-version": (
        lambda: _of(RetiringModel).apublish(),
        Chain(["soft save force_update"], ["UPDATE relation_refusals_retiringmodel"]),
    ),
    "model-saved-named": (
        lambda: asave_base(_of(HardChild), force_update=True, behind=SoftModel),
        Chain([], ["UPDATE relation_refusals_hardchild"]),
    ),
    "queryset-method-past-the-override-of-its-class": (
        lambda: PastItsOwn(HardChild).aretire(),
        Chain(["soft", "soft update"], ["UPDATE relation_refusals_hardchild"]),
    ),
    "model-whose-save-is-ported": (
        lambda: _of(MarkedUser).publish(),
        Chain([], ["UPDATE relation_refusals_markeduser"]),
    ),
    "async-model-awaited-in-another-task": (
        lambda: _of(Timed).adelete(),
        Chain(["timed"], ["DELETE relation_refusals_timed"]),
    ),
    "async-model-twin-below-a-twin": (
        lambda: adelete(_of(TwinBelowATwin)),
        Chain(["twin below", "twin"], ["DELETE relation_refusals_twinofthemixin"]),
    ),
    "async-model-marked-above-a-twin": (
        lambda: adelete(_of(MarkedAboveATwin)),
        Chain(["marked", "twin"], ["DELETE relation_refusals_twinofthemixin"]),
    ),
    "async-model-from-outside": (
        lambda: adelete_base(_of(PlainAsyncModel)),
        Chain([], ["DELETE relation_refusals_plainasyncmodel"]),
    ),
    "async-model-saved-from-outside": (
        lambda: asave_base(_of(PlainAsyncModel), force_update=True),
        Chain([], ["UPDATE relation_refusals_plainasyncmodel"]),
    ),
    "model-named": (
        lambda: adelete_base(_of(HardChild), behind=SoftModel),
        Chain([], ["DELETE relation_refusals_hardchild"]),
    ),
    "model-alone": (
        lambda: adelete(_of(WithoutSoftDelete)),
        Chain(["alone"], ["DELETE relation_refusals_withoutsoftdelete"]),
    ),
    "async-model-without-its-own": (
        lambda: _of(OnlyBehind).adelete(),
        Chain(["soft"], ["UPDATE relation_refusals_onlybehind"]),
    ),
    "async-model": (
        lambda: adelete(_of(BehindTheMixin)),
        Chain(["in front", "soft"], ["UPDATE relation_refusals_behindthemixin"]),
    ),
    "async-model-by-its-method": (
        lambda: _of(BehindTheMixin).adelete(),
        Chain(["in front", "soft"], ["UPDATE relation_refusals_behindthemixin"]),
    ),
    "async-model-saved": (
        lambda: asave(_of(BehindTheMixin), force_update=True),
        Chain(
            ["in front save", "soft save force_update"], ["UPDATE relation_refusals_behindthemixin"]
        ),
    ),
}
"""Name: (call, the versions that run and the statements)."""
NOT_WRITTEN = r"written in a method of these classes, .* `behind={}`"
LEGACY = r"Legacy{0} overrides {1}\(\), and no async version stands for it here"
IN_FRONT = r"{0} overrides {1}\(\), and no async version stands for it here"
REFUSED: dict[str, tuple[Callable[[], Awaitable[Any]], str]] = {
    "queryset": (
        lambda: through_a_function(SoftQuerySet(HardChild)),
        r"SoftQuerySet has an adelete\(\).*" + NOT_WRITTEN.format("SoftQuerySet"),
    ),
    "manager": (
        lambda: aq_base(Managed.objects).acreate(name="n"),
        r"SecondManager has an acreate\(\)",
    ),
    "model": (
        lambda: adelete_base(_of(ChildModel)),
        r"ChildModel has an adelete\(\).*" + NOT_WRITTEN.format("ChildModel"),
    ),
    "model-saved": (lambda: asave_base(_of(HardChild)), r"SoftModel has an asave\(\)"),
    "made-by-one-function": (
        lambda: aq(MadeByAFunctionAgain(HardChild)).adelete(),
        r"MadeByAFunctionAgain and MadeByAFunction have methods made by one function",
    ),
    "newer-synchronous-method": (
        lambda: adelete(_of(NewerDelete)),
        r"overrides delete\(\) below the class whose adelete\(\) it inherits",
    ),
    "override-behind-a-method-of-the-class-with-its-version": (
        lambda: StandsForLegacy(HardChild).aretire(),
        LEGACY.format("", "delete"),
    ),
    "override-behind-a-method-the-version-calls": (
        lambda: aq(LeavesItToAnotherMethod(HardChild)).adelete(),
        LEGACY.format("", "delete"),
    ),
    "override-behind-the-class-a-version-names": (
        lambda: NamesTheClassBehind(HardChild).adelete(),
        LEGACY.format("", "delete"),
    ),
    "override-behind-a-version-of-another-object": (
        lambda: CallsAFunctionForAnother(HardChild).adelete(),
        LEGACY.format("", "delete"),
    ),
    "override-in-front-of-a-method-the-version-calls": (
        lambda: SyncOnlyInFront(HardChild).adelete(),
        IN_FRONT.format("SyncOnlyInFront", "delete"),
    ),
    "override-python-s-super-went-past": (
        lambda: PastAMixin(HardChild).adelete(),
        IN_FRONT.format("SyncOnlyMixin", "delete"),
    ),
    "override-of-a-model-in-front-of-a-method-the-version-calls": (
        lambda: _of(SyncOnlyModel).adelete(),
        IN_FRONT.format("SyncOnlyModel", "delete"),
    ),
    "override-of-save-in-front-of-a-marked-asave": (
        lambda: _of(SyncOnlyModel).asave(),
        IN_FRONT.format("SyncOnlyModel", "save"),
    ),
    "override-of-an-async-model-in-front-of-another-task": (
        lambda: _of(SyncOnlyAsyncModel).adelete(),
        IN_FRONT.format("SyncOnlyAsyncModel", "delete"),
    ),
    "override-of-save-of-an-async-model-in-front-of-a-marked-asave": (
        lambda: _of(SyncOnlyAsyncModel).asave(),
        IN_FRONT.format("SyncOnlyAsyncModel", "save"),
    ),
    "override-behind-a-method-that-returns-the-coroutine": (
        lambda: _of(AsksForAnother).adelete(),
        IN_FRONT.format("LegacyModel", "delete"),
    ),
    "override-behind-a-method-of-a-class-between": (
        lambda: InFrontOfTheHelper(HardChild).aretire(),
        LEGACY.format("", "delete"),
    ),
    "override-behind-the-class-that-is-named": (
        lambda: through_a_function(StandsForLegacy(HardChild), behind=StandsForLegacy),
        LEGACY.format("", "delete"),
    ),
    "override-behind-a-version-that-another-method-went-on-to": (
        lambda: AuditedStandsForLegacy(HardChild).aretire(),
        LEGACY.format("", "delete"),
    ),
    "override-a-spent-version-does-not-stand-for": (
        lambda: aq(AuditedLegacy(HardChild)).adelete(),
        LEGACY.format("", "delete"),
    ),
    "override-of-a-model-behind-another-method": (
        lambda: _of(StandsForLegacyModel).aretire(),
        LEGACY.format("Model", "delete"),
    ),
    "override-of-save-behind-another-method": (
        lambda: _of(StandsForLegacyModel).apublish(),
        LEGACY.format("Model", "save"),
    ),
    "override-of-an-async-model-behind-another-method": (
        lambda: _of(StandsForLegacyAsyncModel).aretire(),
        LEGACY.format("Model", "delete"),
    ),
    "unmarked-behind-the-caller": (
        lambda: aq(AboveUnmarked(HardChild)).adelete(),
        r"would skip the adelete\(\) of UnmarkedQuerySet",
    ),
    "manager-without-a-version-behind-the-caller": (
        lambda: aq(AboveAPlainManager.create_manager(HardChild)).acreate(name="n"),
        r"PlainManager overrides create\(\)",
    ),
}
"""Calls of a base function that cannot tell what to go on with, or would leave a method out."""


async def run_chain(env: CompileEnv, call: Callable[[], Awaitable[Any]]) -> Chain:
    LOG.clear()
    env.default.queue(count(1) if call is not CHAINS["manager"][0] else rows((1,)))
    await call()
    return Chain(list(LOG), said(env))
