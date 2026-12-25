"""Classes that derive from one another and each declare an async version of the same method: the base functions
go on from one to the next, as ``super()`` does (ADR-0023 Decision 3)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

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
        """What ``super().delete()`` in a method of another name is."""
        return await aq_base(self).adelete()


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


class Helper(models.QuerySet):
    """Its version goes on with another object, in whose version it is called."""

    caller: Any = None

    @async_override
    async def aupdate(self, **kwargs: Any) -> Any:
        LOG.append("helper")
        return await aq_base(self.caller).adelete()


class Delegating(SoftQuerySet):
    delete = _never

    @async_override
    async def adelete(self) -> Any:
        LOG.append("delegating")
        helper = Helper(self.model)
        helper.caller = self
        return await helper.aupdate()


class SameFunction(models.QuerySet):
    delete = _never

    @async_override
    async def adelete(self) -> Any:
        LOG.append("shared")
        return await aq_base(self).adelete()


class SameFunctionAgain(SameFunction):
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
    """It should call ``super().adelete()``."""

    Meta = _meta(proxy=True)

    delete = _never

    async def adelete(self, **kwargs: Any) -> Any:
        return await adelete_base(self, **kwargs)


class MarkedAboveATwin(TwinOfTheMixin):
    """The same, in a marked method."""

    Meta = _meta(proxy=True)

    delete = _never

    @async_override
    async def adelete(self, **kwargs: Any) -> Any:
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
        Chain(["purging", "soft", "soft update"], ["UPDATE relation_refusals_hardchild"]),
    ),
    "queryset-without-the-synchronous-method": (
        lambda: aq(NoOverrideOfItsOwn(HardChild)).adelete(),
        Chain(["no override", "soft", "soft update"], ["UPDATE relation_refusals_hardchild"]),
    ),
    "queryset-twice": (
        lambda: aq(Twice(HardChild)).adelete(),
        Chain(["soft", "soft update"] * 2, ["UPDATE relation_refusals_hardchild"] * 2),
    ),
    "queryset-through-the-version-of-another-class": (
        lambda: aq(Delegating(HardChild)).adelete(),
        Chain(
            ["delegating", "helper", "soft", "soft update"], ["UPDATE relation_refusals_hardchild"]
        ),
    ),
    "queryset-with-one-function-twice": (
        lambda: aq(SameFunctionAgain(HardChild)).adelete(),
        Chain(["shared"], ["begin", "DELETE relation_refusals_hardchild", "commit"]),
    ),
    # the one version there is stays out of it
    "queryset-outside-of-a-version": (
        lambda: SoftQuerySet(HardChild).apurge(),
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
    "model-outside-of-a-version": (
        lambda: adelete_base(_of(HardChild)),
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
UNKNOWN: dict[str, tuple[Callable[[], Awaitable[Any]], str]] = {
    "queryset": (
        lambda: AuditedQuerySet(HardChild).apurge(),
        r"AuditedQuerySet and SoftQuerySet each have an adelete\(\)",
    ),
    "model": (
        lambda: adelete_base(_of(ChildModel)),
        r"ChildModel and SoftModel each have an adelete\(\)",
    ),
    "newer-synchronous-method": (
        lambda: adelete(_of(NewerDelete)),
        r"overrides delete\(\) below the class whose adelete\(\) it inherits",
    ),
    "model-saved": (
        lambda: asave_base(_of(ChildModel)),
        r"ChildModel and SoftModel each have an asave\(\)",
    ),
    "twin-below-a-twin": (
        lambda: adelete(_of(TwinBelowATwin)),
        r"TwinBelowATwin and TwinOfTheMixin .* call `super\(\)\.adelete\(\)`",
    ),
    "marked-above-a-twin": (
        lambda: adelete(_of(MarkedAboveATwin)),
        r"skip the adelete\(\) of TwinOfTheMixin, .* call `super\(\)\.adelete\(\)`",
    ),
}
"""Calls of a base function that cannot tell what to go on with, or would leave a method out."""


async def run_chain(env: CompileEnv, call: Callable[[], Awaitable[Any]]) -> Chain:
    LOG.clear()
    env.default.queue(count(1) if call is not CHAINS["manager"][0] else rows((1,)))
    await call()
    return Chain(list(LOG), said(env))
