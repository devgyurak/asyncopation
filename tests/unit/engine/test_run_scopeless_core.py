"""`run_scopeless_core`: the runner of the cores that yield `Evaluate` / `BatchSize` (ADR-0007
Decision 1 amendment of #14, ADR-0010 Decisions 4, 5 and 8), over recording drivers."""

import pytest

from asyncopation.engine.runner import Evaluate
from harness.catalog.models import Book
from tests.support.engine.catalog import BOOK_ROWS
from tests.support.engine.runs import BrokenRepr, Interrupt
from tests.support.engine.scopeless import (
    OTHER,
    attribute_of,
    batch_size_core,
    batch_size_with_server_side_binding,
    cancelled_in_flight,
    catching_evaluate_core,
    continuing_core,
    django_batch_size,
    evaluating_core,
    failed_with_failing_cleanup,
    mixing_core,
    raising_finally_core,
    scoped,
    scoped_requests,
    scopeless,
    scopeless_requests,
    stubborn_core,
)
from tests.support.engine.write_runs import WRITE_REQUEST_NAMES, write_requests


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


async def test_a_cancellation_is_never_thrown_into_the_core(compile_env):
    # given
    log = []
    core = mixing_core(Evaluate(Book.objects.all()), log)
    # when
    outcome = await cancelled_in_flight(compile_env, core, log)
    # then: the core only sees the close
    assert outcome.cancelled is True
    assert log == ["GeneratorExit"]
    assert outcome.in_flight == 0


async def test_an_evaluate_error_the_core_does_not_handle_propagates(compile_env):
    # given
    log = []
    core = mixing_core(Evaluate(Book.objects.prefetch_related("tags")), log)
    # when
    outcome = await scopeless(core, log)
    # then: thrown into the core, which lets it go
    assert outcome.error_type == "NotImplementedError"
    assert "prefetch_related evaluation is not implemented" in str(outcome.error)
    assert log == ["NotImplementedError"]


async def test_a_core_that_handles_an_error_may_ask_for_another_evaluation(compile_env):
    # given
    compile_env.default.queue(list(BOOK_ROWS))
    core = continuing_core(Book.objects.prefetch_related("tags"), Book.objects.all())
    # when
    outcome = await scopeless(core)
    # then
    assert outcome.result == "continued"
    assert compile_env.default.kinds() == ["fetch_all"]


async def test_the_cleanup_error_of_a_failed_run_is_attached_to_its_error(compile_env):
    # when
    outcome = await failed_with_failing_cleanup(compile_env, RuntimeError("cleanup failed"))
    # then
    assert outcome.error_type == "Interrupt"
    assert outcome.notes == ("closing the core also raised RuntimeError('cleanup failed')",)


async def test_a_core_that_ignores_the_close_keeps_the_cancellation_with_a_note(compile_env):
    # given
    log = []
    core = stubborn_core(Book.objects.all(), log)
    # when
    outcome = await cancelled_in_flight(compile_env, core, log)
    # then
    assert outcome.cancelled is True
    assert log == ["ignored GeneratorExit"]
    assert outcome.notes[0].startswith("closing the core also raised RuntimeError(")


@pytest.mark.parametrize("name", sorted(WRITE_REQUEST_NAMES))
async def test_a_write_request_is_refused_with_a_type_error_naming_run_core(compile_env, name):
    # given: the write requests of ADR-0013 Decision 7 are served by run_core only
    log = []
    # when
    outcome = await scopeless(mixing_core(write_requests()[name], log), log)
    # then: raised to the caller (not thrown into the core), and the core is closed
    assert outcome.error_type == "TypeError"
    assert f"a {WRITE_REQUEST_NAMES[name]} request" in str(outcome.error)
    assert "run_core()" in str(outcome.error)
    assert log == ["GeneratorExit"]


@pytest.mark.parametrize("value", [None, BrokenRepr()], ids=["none", "broken-repr"])
async def test_something_that_is_no_request_is_refused_with_a_type_error(compile_env, value):
    # given
    log = []
    # when
    outcome = await scopeless(mixing_core(value, log), log)
    # then
    assert outcome.error_type == "TypeError"
    assert "which is no request" in str(outcome.error)


@pytest.mark.parametrize(("fields", "count"), [(1, 70_000), (2, 70_000), (2, 10)])
async def test_a_batch_size_request_follows_the_parameter_limit_of_the_alias(
    compile_env, fields, count
):
    # given: server-side binding gives PostgreSQL a limit of 65535 parameters per statement
    chosen = (Book._meta.pk, Book._meta.get_field("title"))[:fields]
    # when
    outcome = await batch_size_with_server_side_binding(chosen, count)
    # then
    assert outcome.result == django_batch_size(chosen, count, server_side_binding=True)


async def test_a_batch_size_request_for_an_unknown_alias_raises_like_an_evaluate_does(compile_env):
    # when
    batch = await scopeless(batch_size_core("nowhere", (Book._meta.pk,), 3))
    evaluation = await scopeless(evaluating_core(Book.objects.using("nowhere"), []))
    # then
    assert batch.error_type == evaluation.error_type == "ConnectionDoesNotExist"
    assert str(batch.error) == str(evaluation.error)
