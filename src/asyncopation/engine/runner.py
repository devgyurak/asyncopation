"""The sans-I/O protocol and its async runner (ADR-0007 Decision 1).

A core is a generator that yields requests and receives their results; it contains no ``await`` and
no I/O, so a recording driver or a sync runner can drive it. The first three requests are
``Compile`` (a Django ``Query`` becomes a ``CompiledQuery``, synchronously inside ``compile_scope``),
``Execute`` (a ``CompiledQuery`` runs on the current executor) and ``Convert`` (the row of an
aggregation goes through the compiler's converters, which run user ``from_db_value`` code, so it is
served outside any ``compile_scope``, as ``materialize`` is: ADR-0008 Validation). An exception
from a request is thrown back into the core with ``generator.throw()``; a cancellation is not (the
run ends with ``close()``, which raises ``GeneratorExit`` in the core), so a core must not catch
``GeneratorExit`` (an ``except BaseException`` must re-raise). A ``finally`` may run cleanup, but
an error it raises never replaces the original exception: the runner attaches it to the original
as a note.

Three more requests serve the cores of ``afetch()`` and of ``prefetch_related`` (ADR-0010
Decisions 4 to 8, ADR-0007 Decision 1 amendments of #14 and #17): ``Evaluate`` (a QuerySet, answered
by its materialized result list on its own alias, as ``alist()`` builds it, its own prefetches
included), ``BatchSize`` (``bulk_batch_size`` of an alias's compile-only wrapper) and ``InScope`` (a
call that needs an alias's connection: it runs inside ``compile_scope`` with the compile-only
wrapper). Such a core is driven by :func:`run_scopeless_core`, which takes no alias and runs the
core's synchronous stretches, which call user managers, routers and model code, outside
``compile_scope``; it rejects the three compile-scope requests, and ``run_core`` rejects these
three, so the two kinds of core cannot be mixed unnoticed.

The write requests of #22 (ADR-0013 Decision 7) are served by ``run_core`` only: ``Execute`` of a
``ROWCOUNT`` statement is answered by its row count (``None`` for an EMPTY one); ``Atomic`` and
``MarkForRollbackOnError`` carry a nested core, which a nested ``run_core`` drives inside
``async_atomic`` or ``mark_for_rollback_on_error`` on the run's alias (so the nested run resolves
the pinned executor and the compile ``autocommit`` flag inside the block; any ``Exception``
leaving it leaves the block first and is then thrown into the outer core); ``SendSignal`` is
answered by ``Signal.asend`` outside any ``compile_scope`` (receivers are user code). ``Returning``
(ADR-0014 Decision 5) is a whole INSERT, or an UPDATE that returns rows: compiled in the scope,
executed, and its rows converted outside it. ``Await`` (ADR-0023) awaits code of the project; both runners serve it. ``Scopeless`` (ADR-0014 Decision 6) carries a nested core of
the other kind, which ``run_scopeless_core`` drives outside the scope: a load in the middle of a write. ``Batch``
and ``Savepoint`` arrive with the cores that need them.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Generator, Mapping
from dataclasses import dataclass
from typing import Any

from asyncopation._django import aggregation
from asyncopation._django import query as dq
from asyncopation.compile.scope import compile_scope
from asyncopation.connection import lifecycle
from asyncopation.connection.executor import current_executor, pinned_snapshot, restore_pinned
from asyncopation.engine.compiled import (
    CompiledQuery,
    ResultKind,
    compile_returning,
    compile_statement,
)
from asyncopation.engine.evaluate import evaluate_list, require_alias
from asyncopation.engine.execute import (
    execute_multi,
    execute_returning,
    execute_rowcount,
    execute_single,
)
from asyncopation.transaction.atomic import async_atomic, mark_for_rollback_on_error

__all__ = [
    "Atomic",
    "Await",
    "BatchSize",
    "Compile",
    "Convert",
    "Core",
    "Evaluate",
    "Execute",
    "InScope",
    "MarkForRollbackOnError",
    "Request",
    "Returning",
    "Scopeless",
    "SendSignal",
    "run_core",
    "run_scopeless_core",
]


@dataclass(frozen=True, slots=True)
class Compile:
    """Compile ``query`` (a Django ``Query``); the answer is a :class:`CompiledQuery`."""

    query: Any
    kind: ResultKind
    elide_empty: bool = True


@dataclass(frozen=True, slots=True)
class Execute:
    """Run ``compiled``; the answer is the rows (MULTI), the first row or ``None`` (SINGLE), or the
    row count, ``None`` for an EMPTY statement (ROWCOUNT)."""

    compiled: CompiledQuery


@dataclass(frozen=True, slots=True)
class Convert:
    """Convert the ``row`` of the aggregation ``outer_query`` that ``compiled`` ran; the answer is
    the ``{alias: value}`` dict (``empty_set_result`` stands for a missing row, as in Django)."""

    compiled: CompiledQuery
    outer_query: Any
    row: Any
    empty_set_result: list[Any]


@dataclass(frozen=True, slots=True)
class Evaluate:
    """Evaluate ``queryset`` on its own alias (``queryset.db``, resolved per request); the answer is
    its result list (instances, or the rows of a ``values()`` / ``values_list()`` QuerySet), and its
    result cache is filled, as ``alist()`` does."""

    queryset: Any


@dataclass(frozen=True, slots=True)
class BatchSize:
    """``connections[alias].ops.bulk_batch_size(fields, objs)`` for ``count`` objects, read from
    the compile-only wrapper of ``alias`` once it is open; the answer is the batch size."""

    alias: str
    fields: tuple[Any, ...]
    count: int


@dataclass(frozen=True, slots=True)
class InScope:
    """``call(wrapper)`` with the compile-only wrapper of ``alias``, inside its ``compile_scope`` once
    it is open; the answer is what the call returns. For Django code that reads
    ``connections[alias]`` while it builds a query or a match value."""

    alias: str
    call: Callable[[Any], Any]


@dataclass(frozen=True, slots=True)
class Atomic:
    """Run the nested ``core`` inside ``async_atomic(alias, savepoint=savepoint)`` on the run's alias;
    the answer is the nested core's result (Django's ``with transaction.atomic(using, savepoint)``)."""

    core: Generator[Any, Any, Any]
    savepoint: bool = True


@dataclass(frozen=True, slots=True)
class MarkForRollbackOnError:
    """Run the nested ``core`` inside ``mark_for_rollback_on_error(alias)``; the answer is its result
    (Django's ``with transaction.mark_for_rollback_on_error(using)``)."""

    core: Generator[Any, Any, Any]


@dataclass(frozen=True, slots=True)
class SendSignal:
    """``await signal.asend(sender=sender, **named)``, served outside ``compile_scope``; the answer
    is the list of ``(receiver, response)`` pairs."""

    signal: Any
    sender: Any
    named: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Returning:
    """Run the INSERT or UPDATE ``query``; the answer is the list of the converted rows of its
    returning ``fields``, as ``execute_sql(fields)`` / ``execute_returning_sql(fields)`` return them."""

    query: Any
    fields: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class _Done:
    """The core returned ``value``: a ``StopIteration`` never crosses the ``compile_scope`` exit."""

    value: Any


@dataclass(frozen=True, slots=True)
class Scopeless:
    """Run the nested scopeless ``core`` with :func:`run_scopeless_core`, outside any scope; the answer is
    its result. Its queries run on the aliases its QuerySets route to, on the pinned connection of a
    block that is open there."""

    core: Generator[Any, Any, Any]


@dataclass(frozen=True, slots=True)
class Await:
    """``await call()``, code of the project (ADR-0023): in the task of the run and outside any scope, so its
    queries use the pinned connection of a block that is open. The answer is its result."""

    call: Callable[[], Awaitable[Any]]


type Request = (
    Compile
    | Execute
    | Convert
    | Atomic
    | MarkForRollbackOnError
    | SendSignal
    | Returning
    | Scopeless
    | Evaluate
    | BatchSize
    | InScope
    | Await
)
# Served by run_core (`Convert`, `Atomic`, `MarkForRollbackOnError`, `SendSignal` and `Scopeless` outside
# any scope).
_RUN_CORE = (
    Compile,
    Execute,
    Convert,
    Atomic,
    MarkForRollbackOnError,
    SendSignal,
    Returning,
    Scopeless,
    Await,
)
_SCOPELESS = (Evaluate, BatchSize, InScope, Await)
type Core[T] = Generator[Request, Any, T]


def _describe(error: Exception) -> str:
    """``repr(error)``, or the type name when the ``repr`` itself fails: a note must never
    replace the original exception."""
    try:
        return repr(error)
    except Exception:
        return f"{type(error).__name__} (its repr failed)"


async def run_core[T](core: Core[T], alias: str) -> T:
    """Drive ``core`` against the current executor of ``alias`` and return its result.

    Every synchronous stretch of the core (between two requests) and every ``Compile`` run inside
    ``compile_scope``, so Django code the core calls (expression resolution) that reads
    ``connections[alias]`` sees the compile-only wrapper; the scope never spans an ``await``. The
    final ``close()`` runs inside the scope for failed or cancelled runs only (a core that
    returned or raised is finished); an error it raises is attached to the original exception as a note
    and never replaces it. ``Convert`` runs outside any scope: converters and user
    ``from_db_value`` code see the real connection registry, as in ``materialize``; so does
    ``SendSignal`` (receivers) and the core of a ``Scopeless``. ``Atomic`` / ``MarkForRollbackOnError`` run their nested core with a
    nested ``run_core`` on ``alias`` inside the block, so it resolves the executor of the block.
    """
    await lifecycle.ensure_driver(alias)  # the compile-only wrapper needs the alias's server info
    executor = current_executor(alias)
    wrapper = lifecycle.compile_wrapper(alias)
    autocommit = not executor.pinned

    def step(advance: Callable[..., Request], *args: Any) -> Request | _Done:
        with compile_scope(alias, wrapper, autocommit=autocommit):
            try:
                return advance(*args)
            except StopIteration as stop:
                return _Done(stop.value)
            finally:
                del args  # an error that was thrown in: its traceback holds this frame

    try:
        request = step(next, core)
        while not isinstance(request, _Done):
            _require(request, _RUN_CORE, "run_core", "run_scopeless_core")
            try:
                answer: Any
                if isinstance(request, Compile):
                    answer = compile_statement(
                        request.query,
                        alias,
                        wrapper,
                        autocommit=autocommit,
                        kind=request.kind,
                        elide_empty=request.elide_empty,
                    )
                elif isinstance(request, Execute):
                    requested = request.compiled.requested
                    if requested is ResultKind.MULTI:
                        answer = await execute_multi(request.compiled, executor)
                    elif requested is ResultKind.SINGLE:
                        answer = await execute_single(request.compiled, executor)
                    else:
                        answer = await execute_rowcount(request.compiled, executor)
                elif isinstance(request, Convert):
                    answer = aggregation.finish_aggregation(
                        request.compiled.compiler,
                        request.outer_query,
                        request.row,
                        request.empty_set_result,
                    )
                elif isinstance(request, Returning):
                    answer = await execute_returning(
                        compile_returning(
                            request.query,
                            alias,
                            wrapper,
                            autocommit=autocommit,
                            fields=request.fields,
                        ),
                        executor,
                    )
                else:
                    answer = await _serve_write(request, alias)
            except Exception as exc:
                request = step(core.throw, exc)
            else:
                request = step(core.send, answer)
            # Not kept across the next request: an `asend` answer holds the receivers, and a weak
            # receiver collected meanwhile must not be called again (Django's loop would not).
            answer = None
        return request.value
    except BaseException as original:
        # A cancelled or failed run must not leave the generator suspended. An Exception raised
        # while closing never replaces the original (async-correctness rule 4): an error from
        # close() (a finally that raises, a core that ignores GeneratorExit) is attached to it as
        # a note, while a BaseException (a nested cancellation, KeyboardInterrupt) propagates.
        # Only close() is guarded: a ScopeContextError on entering or leaving the scope is a
        # programming error (the context state is corrupt), so it is never hidden behind the
        # original and propagates chained to it. A core that returned or raised is finished.
        with compile_scope(alias, wrapper, autocommit=autocommit):
            try:
                core.close()
            except Exception as close_error:
                original.add_note(f"closing the core also raised {_describe(close_error)}")
        raise


async def _serve_write(request: Request, alias: str) -> Any:
    """Serve ``Atomic``, ``MarkForRollbackOnError``, ``Scopeless``, ``Await`` and ``SendSignal`` (none inside
    a scope)."""
    if isinstance(request, Await):
        return await request.call()
    if isinstance(request, Atomic):
        async with async_atomic(alias, savepoint=request.savepoint):
            return await run_core(request.core, alias)
    if isinstance(request, MarkForRollbackOnError):
        with mark_for_rollback_on_error(alias):
            return await run_core(request.core, alias)
    if isinstance(request, Scopeless):
        return await run_scopeless_core(request.core)
    assert isinstance(request, SendSignal)  # `_require` refused the others
    # `asend` copies this Context for its receivers and writes the copy back; a receiver's pin
    # closed meanwhile must not stay in it (ADR-0013 Decision 10, ADR-0001 Decision 3).
    snapshot = pinned_snapshot()
    try:
        return await request.signal.asend(sender=request.sender, **request.named)
    finally:
        restore_pinned(snapshot)


def _require(request: Any, kinds: tuple[type, ...], runner: str, other: str) -> None:
    """Refuse a request this runner does not serve: a programming error (a core mixing the two
    kinds of request, or yielding something that is no request), raised to the runner's caller,
    never thrown into the core that yielded it (when that core runs nested in an ``Atomic`` /
    ``MarkForRollbackOnError``, the nested run's caller is the outer core, which receives it)."""
    if isinstance(request, kinds):
        return
    if isinstance(request, (*_RUN_CORE, *_SCOPELESS)):
        raise TypeError(
            f"{runner}() cannot serve a {type(request).__name__} request"
            f" (a core yielding it is driven by {other}())"
        )
    raise TypeError(f"{runner}() got a {type(request).__name__} from the core, which is no request")


async def run_scopeless_core[T](core: Core[T]) -> T:
    """Drive ``core``, a core that yields only ``Evaluate``, ``BatchSize``, ``InScope`` and ``Await``, and return
    its result.

    No alias and no ``compile_scope``: the core's synchronous stretches build QuerySets through user
    managers and routers and run model ``__init__``, descriptor ``__set__`` and ``to_python``, which
    must see Django's real connection registry (ADR-0008 Decision 2); each ``Evaluate`` compiles in
    its own scope inside ``evaluate_list``, as ``alist()`` does, on the alias its QuerySet routes to,
    so one run may use several aliases. A request ``run_core`` serves (``Compile``, ``Execute``,
    ``Convert``, ``Atomic``, ``MarkForRollbackOnError``, ``SendSignal``, ``Scopeless``) raises
    ``TypeError`` (it is not thrown into the core). An exception from serving a request is thrown
    into the core; a cancelled or failed run ends with ``close()``, also outside any scope, whose
    ``Exception`` is attached to the original as a note (the contract of :func:`run_core`).
    """

    def step(advance: Callable[..., Request], *args: Any) -> Request | _Done:
        try:
            return advance(*args)
        except StopIteration as stop:
            return _Done(stop.value)
        finally:
            del args  # an error that was thrown in: its traceback holds this frame

    try:
        request = step(next, core)
        while not isinstance(request, _Done):
            _require(request, _SCOPELESS, "run_scopeless_core", "run_core")
            try:
                answer: Any
                if isinstance(request, Evaluate):
                    answer = await evaluate_list(request.queryset)
                elif isinstance(request, Await):
                    answer = await request.call()
                elif isinstance(request, InScope):
                    alias = require_alias(request.alias)
                    await lifecycle.ensure_driver(alias)
                    wrapper = lifecycle.compile_wrapper(alias)
                    autocommit = not current_executor(alias).pinned
                    with compile_scope(alias, wrapper, autocommit=autocommit):
                        answer = request.call(wrapper)
                else:
                    assert isinstance(request, BatchSize)  # `_require` refused the others
                    await lifecycle.ensure_driver(require_alias(request.alias))
                    answer = dq.bulk_batch_size(
                        lifecycle.compile_wrapper(request.alias), request.fields, request.count
                    )
            except Exception as exc:
                request = step(core.throw, exc)
            else:
                request = step(core.send, answer)
        return request.value
    except BaseException as original:
        # As in run_core, without the scope: an Exception from close() becomes a note on the
        # original, a BaseException raised while closing propagates.
        try:
            core.close()
        except Exception as close_error:
            original.add_note(f"closing the core also raised {_describe(close_error)}")
        raise
