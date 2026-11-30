"""`run_scopeless_core`: the runner of the cores that yield `Evaluate` / `BatchSize` (ADR-0007
Decision 1 amendment of #14, ADR-0010 Decisions 4, 5 and 8), over recording drivers."""

import pytest

from harness.catalog.models import Book
from tests.support.engine.catalog import BOOK_ROWS
from tests.support.engine.runs import BrokenRepr, Interrupt
from tests.support.engine.scopeless import (
    OTHER,
    attribute_of,
    batch_size_core,
    cancelled_in_flight,
    catching_evaluate_core,
    django_batch_size,
    evaluating_core,
    mixing_core,
    raising_finally_core,
    scoped,
    scoped_requests,
    scopeless,
    scopeless_requests,
)


async def test_an_evaluate_request_is_answered_with_the_result_list(compile_env):
    # given
    compile_env.default.queue(list(BOOK_ROWS))
    # when
    outcome = await scopeless(evaluating_core(Book.objects.all(), []))
    # then
    assert attribute_of(outcome.result, "title") == ["alpha", "beta", "gamma"]
    assert compile_env.default.kinds() == ["fetch_all"]


async def test_an_evaluate_request_fills_the_result_cache_of_its_queryset(compile_env):
    # given
    compile_env.default.queue(list(BOOK_ROWS))
    queryset = Book.objects.all()
    # when
    outcome = await scopeless(evaluating_core(queryset, []))
    # then
    assert queryset._result_cache == outcome.result


async def test_an_evaluate_request_runs_on_the_alias_of_its_queryset(compile_env):
    # given
    compile_env.other.queue(list(BOOK_ROWS))
    # when
    await scopeless(evaluating_core(Book.objects.using(OTHER), []))
    # then
    assert (compile_env.default.kinds(), compile_env.other.kinds()) == ([], ["fetch_all"])


async def test_every_synchronous_stretch_of_the_core_runs_outside_compile_scope(compile_env):
    # given
    compile_env.default.queue(list(BOOK_ROWS))
    log = []
    # when
    await scopeless(evaluating_core(Book.objects.all(), log), log)
    # then
    assert log == [("before", False), ("after", False), ("finally", False)]


async def test_an_evaluation_error_is_thrown_into_the_core(compile_env):
    # given: an unsupported prefetch_related lookup is refused by `evaluate_list`
    queryset = Book.objects.prefetch_related("tags")
    # when
    outcome = await scopeless(catching_evaluate_core(queryset))
    # then
    assert outcome.result == "caught NotImplementedError"
    assert compile_env.default.statements == []


async def test_a_batch_size_request_is_answered_like_django_s_own_operations(compile_env):
    # given
    fields = (Book._meta.pk,)
    # when
    outcome = await scopeless(batch_size_core("default", fields, 70_000))
    # then
    assert outcome.result == django_batch_size(fields, 70_000)


async def test_a_batch_size_request_opens_its_alias_first(compile_env):
    # when
    await scopeless(batch_size_core(OTHER, (Book._meta.pk,), 3))
    # then
    assert (compile_env.default.opened, compile_env.other.opened) == (False, True)
    assert set(compile_env.opened_when_wrapper_asked) == {True}


@pytest.mark.parametrize("name", ["compile", "execute", "convert"])
async def test_a_compile_scope_request_is_refused_with_a_type_error(compile_env, name):
    # given
    log = []
    # when
    outcome = await scopeless(mixing_core(scoped_requests()[name], log), log)
    # then: raised to the caller (not thrown into the core), and the core is closed
    assert outcome.error_type == "TypeError"
    assert "run_core" in str(outcome.error)
    assert log == ["GeneratorExit"]


@pytest.mark.parametrize("name", ["evaluate", "batch-size"])
async def test_run_core_refuses_a_scopeless_request_with_a_type_error(compile_env, name):
    # given
    log = []
    # when
    outcome = await scoped(mixing_core(scopeless_requests()[name], log), log)
    # then
    assert outcome.error_type == "TypeError"
    assert "run_scopeless_core" in str(outcome.error)
    assert log == ["GeneratorExit"]


async def test_a_run_cancelled_in_flight_ends_cancelled_and_closes_the_core(compile_env):
    # given
    log = []
    core = evaluating_core(Book.objects.all(), log)
    # when
    outcome = await cancelled_in_flight(compile_env, core, log)
    # then: the `finally` ran, outside compile_scope
    assert outcome.cancelled is True
    assert log == [("before", False), ("finally", False)]


@pytest.mark.parametrize(
    "error", [RuntimeError("cleanup failed"), BrokenRepr()], ids=["error", "broken-repr"]
)
async def test_a_cleanup_error_is_attached_to_the_cancellation(compile_env, error):
    # given
    core = raising_finally_core(Book.objects.all(), error)
    # when
    outcome = await cancelled_in_flight(compile_env, core, [])
    # then
    assert outcome.cancelled is True
    assert len(outcome.notes) == 1
    assert outcome.notes[0].startswith("closing the core also raised")


async def test_a_base_exception_raised_by_the_close_propagates(compile_env):
    # given
    core = raising_finally_core(Book.objects.all(), Interrupt("interrupted"))
    # when
    outcome = await cancelled_in_flight(compile_env, core, [])
    # then
    assert outcome.cancelled is False
    assert outcome.error_type == "Interrupt"
