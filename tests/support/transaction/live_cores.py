"""The ``async_atomic`` enter / exit cores over the sync control runner, step by step beside
Django's own ``transaction.atomic`` on Django's sync connection (ADR-0011 Validation,
differential).

A case is a script of steps: ``enter`` (``enter:nosp`` without a savepoint, ``enter:durable``),
``exit`` / ``exit:error`` (the innermost block exits normally or with ``ScenarioError``) and
``hook:<label>`` (``on_commit``). Django's side steps ``Atomic.__enter__`` / ``__exit__`` by hand;
our side keeps one ``AtomicState`` per transaction and drives ``check_durable`` / ``enter_core`` /
``exit_core`` with ``run_control_sync``. After every step each side records a ``Step``: the
savepoint ids by shape (``"sid"`` or ``None``), ``needs_rollback``, the pending hook labels, the
hooks that ran and the error the step raised. Both sides run in one worker thread, one after the
other, on the same connection (tests only).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.db import connections, transaction

from tests.support.capture.counts import Counts, SyncCounter
from tests.support.seeded import in_sync
from tests.support.transaction.live_sql import (
    ALIAS,
    ScenarioError,
    error_name,
    normalized_controls,
)

CORE_CASES: dict[str, tuple[str, ...]] = {
    # tests/transactions (AtomicTests, AtomicMergeTests, AtomicErrorsTests)
    "commit": ("enter", "hook:a", "exit"),
    "rollback": ("enter", "hook:a", "exit:error"),
    "nested-commit-commit": ("enter", "hook:a", "enter", "hook:b", "exit", "exit"),
    "nested-commit-rollback": ("enter", "hook:a", "enter", "hook:b", "exit:error", "exit"),
    "nested-rollback-commit": ("enter", "hook:a", "enter", "hook:b", "exit", "exit:error"),
    "nested-rollback-rollback": ("enter", "enter", "exit:error", "exit:error"),
    "merged-commit-commit": ("enter", "hook:a", "enter:nosp", "hook:b", "exit", "exit"),
    "merged-commit-rollback": ("enter", "hook:a", "enter:nosp", "hook:b", "exit:error", "exit"),
    "merged-rollback-commit": ("enter", "enter:nosp", "exit", "exit:error"),
    "merged-rollback-rollback": ("enter", "enter:nosp", "exit:error", "exit:error"),
    "savepoint-refused-while-marked": (
        "enter",
        "enter:nosp",
        "exit:error",
        "enter",
        "exit",
        "exit",
    ),
    "durable-outermost": ("enter:durable", "hook:a", "exit"),
    "durable-nested": ("enter", "enter:durable", "exit"),
    # tests/transaction_hooks (TestConnectionOnCommit)
    "hooks-run-in-registration-order": ("enter", "hook:a", "hook:b", "hook:c", "exit"),
    "hooks-discarded-from-rolled-back-savepoint": (
        "enter",
        "hook:a",
        "enter",
        "hook:b",
        "exit:error",
        "hook:c",
        "exit",
    ),
    "hooks-inner-savepoint-rolled-back-with-outer": (
        "enter",
        "enter",
        "hook:a",
        "exit",
        "exit:error",
    ),
    "hooks-no-savepoint-merged-with-outer": ("enter", "enter:nosp", "hook:a", "exit", "exit"),
    "hooks-inner-savepoint-does-not-affect-outer": (
        "enter",
        "hook:a",
        "enter",
        "hook:b",
        "exit",
        "exit",
    ),
    "hooks-deep-savepoint-rollback": (
        "enter",
        "hook:a",
        "enter",
        "hook:b",
        "enter",
        "hook:c",
        "exit",
        "exit:error",
        "hook:d",
        "exit",
    ),
    "hooks-dropped-after-merged-failure": (
        "enter",
        "hook:a",
        "enter:nosp",
        "hook:b",
        "exit:error",
        "exit:error",
    ),
}


@dataclass(frozen=True)
class Step:
    savepoint_ids: tuple[str | None, ...]
    needs_rollback: bool
    pending: tuple[str, ...]
    ran: tuple[str, ...]
    error: str | None


@dataclass(frozen=True)
class CoreTrace:
    django: list[Step]
    ours: list[Step]
    django_controls: list[str]
    ours_controls: list[str]
    django_queries: Counts  # (#9) per alias, everything Django's connection logged
    ours_queries: Counts

    def column(self, side: str, attribute: str) -> list[Any]:
        """``attribute`` of every step of ``side`` (``"django"`` or ``"ours"``)."""
        return [getattr(step, attribute) for step in getattr(self, side)]


@dataclass
class _Labelled:
    """A commit hook that records its label when it runs."""

    label: str
    ran: list[str]

    def __call__(self) -> None:
        self.ran.append(self.label)


def _shape(ids: list[Any]) -> tuple[str | None, ...]:
    return tuple(None if sid is None else "sid" for sid in ids)


def _labels(hooks: list[Any]) -> tuple[str, ...]:
    return tuple(func.label for _sids, func, _robust in hooks)


def _parse(step: str) -> tuple[str, str]:
    verb, _, argument = step.partition(":")
    return verb, argument


# --------------------------------------------------------------------------- Django's side
def _django_step(step: str, stack: list[Any], ran: list[str]) -> None:
    verb, argument = _parse(step)
    if verb == "enter":
        block = transaction.atomic(
            using=ALIAS, savepoint=argument != "nosp", durable=argument == "durable"
        )
        block.__enter__()
        stack.append(block)
    elif verb == "exit":
        block = stack.pop()
        if argument == "error":
            error = ScenarioError("block failed")
            block.__exit__(ScenarioError, error, None)
        else:
            block.__exit__(None, None, None)
    else:
        transaction.on_commit(_Labelled(argument, ran), using=ALIAS)


def _django_snapshot(ran: list[str], error: BaseException | None) -> Step:
    connection = connections[ALIAS]
    return Step(
        _shape(connection.savepoint_ids),
        connection.needs_rollback,
        _labels(connection.run_on_commit),
        tuple(ran),
        error_name(error),
    )


def _django_trace(script: tuple[str, ...]) -> list[Step]:
    stack: list[Any] = []
    ran: list[str] = []
    trace = []
    for step in script:
        error: BaseException | None = None
        try:
            _django_step(step, stack, ran)
        except Exception as exc:
            error = exc
        trace.append(_django_snapshot(ran, error))
    return trace


# --------------------------------------------------------------------------- our side
@dataclass
class _Ours:
    state: Any = None
    """The ``AtomicState`` of the open transaction (``None`` outside one)."""
    last: Any = None
    """The state the last outermost exit left behind, so the step after it shows what the exit
    did to it (Django's connection keeps its attributes after the block too)."""
    ran: list[str] = field(default_factory=list)


def _our_step(step: str, ours: _Ours, run: Callable[[Any], Any]) -> None:
    from asyncopation.transaction.core import (
        AtomicState,
        Block,
        check_durable,
        enter_core,
        exit_core,
    )

    verb, argument = _parse(step)
    if verb == "enter":
        block = Block(savepoint=argument != "nosp", durable=argument == "durable")
        check_durable(ours.state, block.durable)
        state = ours.state if ours.state is not None else AtomicState()
        run(enter_core(state, block, broken=False))
        ours.state, ours.last = state, None
    elif verb == "exit":
        state = ours.state
        error = ScenarioError("block failed") if argument == "error" else None
        result = run(exit_core(state, state.atomic_blocks[-1], error, broken=False))
        if result.outermost:
            hooks = state.take_hooks() if state.committed else []
            for _sids, func, _robust in hooks:
                func()
            ours.state, ours.last = None, state
    else:
        ours.state.add_hook(_Labelled(argument, ours.ran), False)


def _our_snapshot(ours: _Ours, error: BaseException | None) -> Step:
    state = ours.state if ours.state is not None else ours.last
    if state is None:
        return Step((), False, (), tuple(ours.ran), error_name(error))
    return Step(
        _shape(state.savepoint_ids),
        state.needs_rollback,
        _labels(state.run_on_commit),
        tuple(ours.ran),
        error_name(error),
    )


def _our_trace(script: tuple[str, ...]) -> list[Step]:
    from tests.support.sync_runner import run_control_sync

    ours = _Ours()

    def run(core: Any) -> Any:
        return run_control_sync(core, ALIAS)

    trace = []
    for step in script:
        error: BaseException | None = None
        try:
            _our_step(step, ours, run)
        except Exception as exc:
            error = exc
        trace.append(_our_snapshot(ours, error))
    return trace


# --------------------------------------------------------------------------- both
def _traces(script: tuple[str, ...]) -> CoreTrace:
    with SyncCounter() as django_log:
        django = _django_trace(script)
    with SyncCounter() as our_log:
        ours = _our_trace(script)
    return CoreTrace(
        django,
        ours,
        normalized_controls(django_log.sql(ALIAS)),
        normalized_controls(our_log.sql(ALIAS)),
        django_log.counts,
        our_log.counts,
    )


async def core_trace(name: str) -> CoreTrace:
    """Case ``name`` through Django's ``atomic`` and through our cores (one worker thread)."""
    script = CORE_CASES[name]

    def run() -> CoreTrace:
        return _traces(script)

    return await in_sync(run)
