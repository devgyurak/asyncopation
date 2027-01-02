"""``aq(qs).adelete()`` run to its end on the gated recording driver of ``compile_env`` (no
database; ADR-0013 Decision 1, re-review r1 / r2 of #22): the collect core, the delete core and the
wrapper's own reset after the delete (the caller's result cache emptied, later reads through a
``FETCH_RAISE_PEERS`` clone, a prefetched manager wrapper no longer shared by ``all()``).

The QuerySets have their result cache filled by hand (no I/O): ``evaluated_rims()`` is the harness
``Rim`` (nothing references it, so it is fast-deleted: ``BEGIN``, one ``DELETE``, ``COMMIT``).
Every function only observes and returns; the tests assert.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db.models import QuerySet
from django.test import override_settings

from asyncopation import aq
from asyncopation.testing import ExecResult
from harness.catalog.models import Rim, Spoke
from tests.support.engine import routers
from tests.support.engine.evaluate import ALIAS, CompileEnv

SPOKE_ROW = (101, 11, 0)
"""``(id, hub_id, position)`` of the spoke ``routed_adelete`` deletes."""

RIM_ROW = (301, 101, "rim-1")
"""``(id, spoke_id, label)`` of the rim the fake driver answers a ``Rim`` read with."""


def evaluated_rims() -> QuerySet[Any]:
    """``Rim.objects.filter(label="rim-1")`` whose result cache holds one rim (filled without I/O,
    as ``list(qs)`` would)."""
    queryset = Rim.objects.using(ALIAS).filter(label="rim-1")
    rim = Rim(pk=RIM_ROW[0], spoke_id=RIM_ROW[1], label=RIM_ROW[2])
    rim._state.adding = False
    rim._state.db = ALIAS
    queryset._result_cache = [rim]
    return queryset


def cached_rows(queryset: QuerySet[Any]) -> list[Any] | None:
    """The QuerySet's result cache (``None``: not evaluated)."""
    return queryset._result_cache


def fetch_mode_name(queryset: QuerySet[Any]) -> str:
    return type(queryset._fetch_mode).__name__  # ty: ignore[missing-attribute] - missing from django-types


def result_items(result: tuple[int, dict[str, int]]) -> tuple[int, list[tuple[str, int]]]:
    total, per_model = result
    return total, list(per_model.items())


@dataclass(frozen=True)
class Deleted:
    result: Any
    error: BaseException | None
    kinds: list[str]


async def adelete_on_fake_driver(env: CompileEnv, wrapper: Any, *queued: Any) -> Deleted:
    """``await wrapper.adelete()`` with ``queued`` driver results; what it returned or raised and
    the driver calls it made."""
    env.default.queue(*queued)
    try:
        result = await wrapper.adelete()
    except Exception as exc:
        return Deleted(None, exc, env.default.kinds())
    return Deleted(result_items(result), None, env.default.kinds())


async def fast_delete_of_one_rim(env: CompileEnv, wrapper: Any) -> Deleted:
    """``adelete_on_fake_driver`` of a ``Rim`` wrapper whose ``DELETE`` reports one row."""
    return await adelete_on_fake_driver(env, wrapper, ExecResult(rowcount=1))


async def routed_adelete(env: CompileEnv) -> tuple[list[str], list[str]]:
    """``adelete()`` of one spoke (read) and its rims (fast-deleted) under a router that reads from
    ``default`` and writes to ``other``: the driver calls on each."""
    env.other.queue([SPOKE_ROW], ExecResult(rowcount=1), ExecResult(rowcount=1))
    with override_settings(DATABASE_ROUTERS=[routers.WRITE_TO_OTHER_PATH]):
        await aq(Spoke.objects.filter(pk=SPOKE_ROW[0])).adelete()
    return env.default.kinds(), env.other.kinds()


async def alist_on_fake_driver(env: CompileEnv, wrapper: Any) -> list[Any]:
    """``await wrapper.alist()`` answered with ``RIM_ROW``."""
    env.default.queue([RIM_ROW])
    return await wrapper.alist()


__all__ = [
    "RIM_ROW",
    "Deleted",
    "adelete_on_fake_driver",
    "alist_on_fake_driver",
    "cached_rows",
    "evaluated_rims",
    "fast_delete_of_one_rim",
    "fetch_mode_name",
    "result_items",
    "routed_adelete",
]
