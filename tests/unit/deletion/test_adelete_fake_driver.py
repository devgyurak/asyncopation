"""`aq(qs).adelete()` run past its call-time checks on the gated recording driver (no database;
ADR-0013 Decision 1, re-review r1 / r2 of #22): a fast delete whose QuerySet class overrides
`_raw_delete` is refused after the reads and before any write; a delete returns Django's counts,
empties the caller's result cache, and the wrapper reads again through a `FETCH_RAISE_PEERS`
clone; a prefetched manager wrapper (`Model.aobjects.all()` of a manager that hands out an
evaluated QuerySet) is no longer shared by `all()` once its rows are deleted."""

from asyncopation import aq
from asyncopation.testing import ExecResult
from tests.support.deletion.fake_adelete import (
    adelete_on_fake_driver,
    alist_on_fake_driver,
    cached_rows,
    evaluated_rims,
    fast_delete_of_one_rim,
    fetch_mode_name,
)
from tests.support.deletion.models import Dock, Kept
from tests.support.deletion.scripted import missing_words


# --------------------------------------------------------------------------- _raw_delete override
async def test_adelete_refuses_a_fast_delete_whose_queryset_overrides_raw_delete_before_any_write(
    compile_env,
):
    # given: dock-1's crates are fast-deleted through Crate's base manager (RawDeleteQuerySet)
    wrapper = aq(Dock.objects.filter(name="dock-1"))
    # when
    deleted = await adelete_on_fake_driver(compile_env, wrapper, [(1, "dock-1")])
    # then: the dock was read; no BEGIN, no DELETE
    assert type(deleted.error) is NotImplementedError
    assert missing_words(deleted.error, ("RawDeleteQuerySet", "_raw_delete()", "#22")) == []
    assert deleted.kinds == ["fetch_all"]


# --------------------------------------------------------------------------- an evaluated QuerySet
async def test_adelete_of_an_evaluated_queryset_returns_django_s_counts(compile_env):
    # given
    wrapper = aq(evaluated_rims())
    # when
    deleted = await fast_delete_of_one_rim(compile_env, wrapper)
    # then: Rim is fast-deleted in a transaction
    assert (deleted.result, deleted.error) == ((1, [("catalog.Rim", 1)]), None)
    assert deleted.kinds == ["begin", "execute", "commit"]


async def test_adelete_of_an_evaluated_queryset_empties_the_caller_s_result_cache(compile_env):
    # given: aq() wraps a QuerySet whose cache is filled as it is
    queryset = evaluated_rims()
    wrapper = aq(queryset)
    # when
    await fast_delete_of_one_rim(compile_env, wrapper)
    # then: as Django's delete(), the deleted rows are no longer cached
    assert cached_rows(queryset) is None


async def test_adelete_of_an_evaluated_queryset_reads_again_through_a_raising_clone(compile_env):
    # given
    queryset = evaluated_rims()
    wrapper = aq(queryset)
    await fast_delete_of_one_rim(compile_env, wrapper)
    # when
    rows = await alist_on_fake_driver(compile_env, wrapper)
    # then: the read filled a FETCH_RAISE_PEERS clone, never the caller's QuerySet
    assert len(rows) == 1
    assert fetch_mode_name(wrapper.queryset) == "FetchRaisePeers"
    assert cached_rows(queryset) is None


# --------------------------------------------------------------------------- a prefetched wrapper
async def test_all_after_adelete_of_a_prefetched_manager_wrapper_is_a_new_queryset(compile_env):
    # given: the manager hands out an evaluated QuerySet, so `all()` would share its cache
    wrapper = Kept.aobjects.all()
    await adelete_on_fake_driver(compile_env, wrapper, ExecResult(rowcount=1))
    # when
    chained = wrapper.all()
    # then: the emptied cache is not handed out again; `all()` is a new unevaluated QuerySet
    assert chained.queryset is not wrapper.queryset
    assert cached_rows(chained.queryset) is None


async def test_adelete_of_a_prefetched_manager_wrapper_is_accepted_and_deletes(compile_env):
    # given: `Model.aobjects.all()` of that manager is a QuerySet, not a manager wrapper
    wrapper = Kept.aobjects.all()
    # when
    deleted = await adelete_on_fake_driver(compile_env, wrapper, ExecResult(rowcount=1))
    # then
    assert (deleted.result, deleted.error) == ((1, [("deletion_unit.Kept", 1)]), None)
