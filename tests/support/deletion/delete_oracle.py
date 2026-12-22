"""Django's ``Collector.delete`` as the oracle of the delete core's request order (ADR-0013
Decision 5, review m20; no database).

Both sides start from the same collect: Django's collector and our plan are built over the
in-memory store (``tests/support/deletion/scripted.py``) while the scenario's receivers are
connected (they change what is collected). Then each side deletes and records one event list:

- ours: ``drive_scripted(delete_core(plan), send_signals=True)``; its requests become the events
  (``Atomic`` -> ``("atomic", savepoint)``, ``MarkForRollbackOnError`` -> ``("mark",)``, an
  executed statement -> ``("sql", sql, params)``, ``SendSignal`` -> ``("signal", name, sender,
  pk)``); ``SendSignal`` is answered by ``Signal.send`` so the receivers run (and may connect or
  disconnect others), but what they record is not an event: the request is.
- Django's: ``collector.delete()`` inside ``compile_scope`` on the same compile-only wrapper (the
  variant's backend: ``WRAPPERS``), with
  ``transaction.atomic`` / ``mark_for_rollback_on_error`` recording ``("atomic", savepoint)`` /
  ``("mark",)``, ``SQLCompiler.execute_sql`` recording ``("sql", sql, params)`` and answering the
  same scripted counts (``NO_RESULTS`` takes one too, as our ``update_batch`` does), and the
  scenario's receivers recording ``("signal", ...)`` when Django calls them.

A signal Django sends to nobody records nothing, so the event lists match only if the delete core
asks for a ``SendSignal`` exactly when a receiver would run (``Signal.asend``'s early return,
checked per instance; review M3).
"""

from __future__ import annotations

import contextlib
import itertools
from collections.abc import Callable, Generator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from django.core.exceptions import EmptyResultSet
from django.db.models import deletion as _deletion
from django.db.models import query as _query
from django.db.models import signals
from django.db.models.sql.compiler import SQLCompiler
from django.db.models.sql.constants import NO_RESULTS

from asyncopation.compile.scope import compile_scope
from asyncopation.deletion.delete import delete_core
from asyncopation.engine.compiled import ResultKind
from asyncopation.engine.runner import Atomic, Execute, MarkForRollbackOnError, SendSignal
from harness.catalog.models import Hub, Spoke
from tests.support.compile_wrappers import make_wrapper
from tests.support.deletion.scripted import django_collect, our_collect
from tests.support.engine.writes import drive_scripted
from tests.support.mysql_wrappers import make_mysql_wrapper

deletion: Any = _deletion
query_module: Any = _query

_NAMES = {id(signals.pre_delete): "pre_delete", id(signals.post_delete): "post_delete"}
_UIDS = itertools.count()


def _signal_event(signal: Any, sender: Any, instance: Any) -> tuple[Any, ...]:
    return ("signal", _NAMES[id(signal)], sender._meta.label, instance.pk)


# -- scenarios: which receivers are connected ---------------------------------------------------------
Sink = list[tuple[Any, ...]]


@contextlib.contextmanager
def _recording(sink: Sink, senders: tuple[Any, ...] | None) -> Generator[list[str]]:
    """Recording receivers on ``pre_delete`` / ``post_delete`` for ``senders`` (``None``: every
    sender); yields the list of dispatch uids to disconnect (a receiver may add to it)."""
    uids: list[str] = []

    def connect(sender: Any) -> None:
        for signal in (signals.pre_delete, signals.post_delete):

            def receiver(signal: Any = signal, **kwargs: Any) -> None:
                sink.append(_signal_event(signal, kwargs["sender"], kwargs["instance"]))

            uid = f"delete-oracle-{next(_UIDS)}"
            signal.connect(receiver, sender=sender, weak=False, dispatch_uid=uid)
            uids.append(uid)

    for sender in senders or (None,):
        connect(sender)
    try:
        yield uids
    finally:
        _disconnect_all(uids)


def _disconnect_all(uids: list[str]) -> None:
    for uid in uids:
        for signal in (signals.pre_delete, signals.post_delete):
            for sender in (None, Hub, Spoke):
                signal.disconnect(sender=sender, dispatch_uid=uid)


@contextlib.contextmanager
def _none(sink: Sink) -> Generator[None]:
    yield


@contextlib.contextmanager
def _all(sink: Sink) -> Generator[None]:
    with _recording(sink, None):
        yield


@contextlib.contextmanager
def _spokes_only(sink: Sink) -> Generator[None]:
    with _recording(sink, (Spoke,)):
        yield


@contextlib.contextmanager
def _hub_connects_spoke(sink: Sink) -> Generator[None]:
    """Recording receivers for ``Hub``; the hub's first ``pre_delete`` connects recording receivers
    for ``Spoke`` (none were connected while collecting)."""
    late: list[str] = []

    def connect_spokes(sender: Any, **kwargs: Any) -> None:
        if late:
            return
        late.append("connected")
        for signal in (signals.pre_delete, signals.post_delete):

            def receiver(signal: Any = signal, **kwargs: Any) -> None:
                sink.append(_signal_event(signal, kwargs["sender"], kwargs["instance"]))

            uid = f"delete-oracle-late-{next(_UIDS)}"
            signal.connect(receiver, sender=Spoke, weak=False, dispatch_uid=uid)
            late.append(uid)

    uid = f"delete-oracle-connector-{next(_UIDS)}"
    signals.pre_delete.connect(connect_spokes, sender=Hub, weak=False, dispatch_uid=uid)
    try:
        with _recording(sink, (Hub,)):
            yield
    finally:
        signals.pre_delete.disconnect(sender=Hub, dispatch_uid=uid)
        _disconnect_all(late[1:])


@contextlib.contextmanager
def _spoke_disconnects_itself(sink: Sink) -> Generator[None]:
    """A recording ``pre_delete`` receiver for ``Spoke`` that disconnects itself at its first call:
    the later spokes have no receiver."""
    uid = f"delete-oracle-once-{next(_UIDS)}"

    def once(sender: Any, instance: Any, **kwargs: Any) -> None:
        sink.append(_signal_event(signals.pre_delete, sender, instance))
        signals.pre_delete.disconnect(sender=Spoke, dispatch_uid=uid)

    signals.pre_delete.connect(once, sender=Spoke, weak=False, dispatch_uid=uid)
    try:
        yield
    finally:
        signals.pre_delete.disconnect(sender=Spoke, dispatch_uid=uid)


@contextlib.contextmanager
def _spoke_post_delete_disconnects_itself(sink: Sink) -> Generator[None]:
    """A recording ``post_delete`` receiver for ``Spoke`` (and no ``pre_delete`` one) that
    disconnects itself at its first call: the later spokes' ``post_delete`` has no receiver."""
    uid = f"delete-oracle-post-once-{next(_UIDS)}"

    def once(sender: Any, instance: Any, **kwargs: Any) -> None:
        sink.append(_signal_event(signals.post_delete, sender, instance))
        signals.post_delete.disconnect(sender=Spoke, dispatch_uid=uid)

    signals.post_delete.connect(once, sender=Spoke, weak=False, dispatch_uid=uid)
    try:
        yield
    finally:
        signals.post_delete.disconnect(sender=Spoke, dispatch_uid=uid)


@contextlib.contextmanager
def _spoke_post_delete_only(sink: Sink) -> Generator[None]:
    """A recording ``post_delete`` receiver for ``Spoke``; ``pre_delete`` has none."""
    uid = f"delete-oracle-post-only-{next(_UIDS)}"

    def receiver(sender: Any, instance: Any, **kwargs: Any) -> None:
        sink.append(_signal_event(signals.post_delete, sender, instance))

    signals.post_delete.connect(receiver, sender=Spoke, weak=False, dispatch_uid=uid)
    try:
        yield
    finally:
        signals.post_delete.disconnect(sender=Spoke, dispatch_uid=uid)


SCENARIOS: dict[str, Callable[[Sink], contextlib.AbstractContextManager[Any]]] = {
    "no-receivers": _none,
    "receivers-for-every-sender": _all,
    "receivers-for-spokes-only": _spokes_only,
    "hub-receiver-connects-spoke-receivers": _hub_connects_spoke,
    "spoke-receiver-disconnects-itself": _spoke_disconnects_itself,
    "spoke-post-delete-receiver-disconnects-itself": _spoke_post_delete_disconnects_itself,
    "spoke-post-delete-only": _spoke_post_delete_only,
}
SCENARIO_NAMES = sorted(SCENARIOS)

ANSWERS: dict[tuple[str, str], list[Any]] = {
    # the rims' fast delete, three field updates, the hub and the spokes
    ("hub-2", "postgresql"): [3, 1, 1, 1, 1, 3],
    # MySQL plans the spokes' NULL update first (no deferred constraint checks)
    ("hub-2", "mysql"): [3, 3, 1, 1, 1, 1, 3],
    # song-cross's note (a fast delete, or collected when every sender has receivers), the songs,
    # the album, the artist
    ("artist-2", "postgresql"): [1, 3, 1, 1],
    # the tracks' fast delete (Track kept in the data without instances), the record, the composer
    ("composer-1", "postgresql"): [3, 1, 1],
    ("hubs-2-to-5", "postgresql"): [6, 2, 2, 2, 4, 8],
}
"""Scripted row counts per ``(case, variant)``: one per executed statement, in order."""

WRAPPERS: dict[str, Callable[[str], Any]] = {
    "postgresql": make_wrapper,
    "mysql": make_mysql_wrapper,
}
"""The compile-only wrapper both sides compile on, per variant (a variant changes what the collect
and the SQL compiler see, so both follow it)."""


# -- the two sides ---------------------------------------------------------------------------------------
@dataclass(frozen=True)
class DeleteEvents:
    events: list[tuple[Any, ...]]
    result: Any
    error: str | None


def _describe(trace_or_none: Any) -> Any:
    if trace_or_none is None:
        return None
    total, per_model = trace_or_none
    return total, list(per_model.items())


def _our_events(requests: list[Any]) -> list[tuple[Any, ...]]:
    events: list[tuple[Any, ...]] = []
    for request in requests:
        if isinstance(request, Atomic):
            events.append(("atomic", request.savepoint))
        elif isinstance(request, MarkForRollbackOnError):
            events.append(("mark",))
        elif isinstance(request, Execute) and request.compiled.kind is not ResultKind.EMPTY:
            events.append(("sql", request.compiled.sql, tuple(request.compiled.params)))
        elif isinstance(request, SendSignal):
            events.append(_signal_event(request.signal, request.sender, request.named["instance"]))
    return events


def our_delete(
    case: str,
    alias: str,
    scenario: str,
    variant: str = "postgresql",
    *,
    answers: list[Any] | None = None,
) -> DeleteEvents:
    """Our collect, then the delete core, under ``scenario``'s receivers (``answers`` replaces the
    case's scripted row counts)."""
    ignored: Sink = []
    with SCENARIOS[scenario](ignored):
        run = our_collect(case, alias, variant)
        if run.error is not None:
            raise AssertionError(f"collecting {case} failed: {run.error!r}")
        trace = drive_scripted(
            delete_core(run.plan),
            alias,
            ANSWERS[case, variant] if answers is None else answers,
            wrapper=WRAPPERS[variant](alias),
            send_signals=True,
        )
    error = None if trace.error is None else type(trace.error).__name__
    return DeleteEvents(_our_events(trace.requests), _describe(trace.result), error)


@contextlib.contextmanager
def _recorded_django_io(events: Sink, answers: list[Any]) -> Generator[None]:
    """Django's transaction helpers and ``SQLCompiler.execute_sql`` recording into ``events``."""

    @contextlib.contextmanager
    def atomic(using: Any = None, savepoint: bool = True, durable: bool = False) -> Generator[None]:
        events.append(("atomic", savepoint))
        yield

    @contextlib.contextmanager
    def mark_for_rollback_on_error(using: Any = None) -> Generator[None]:
        events.append(("mark",))
        yield

    def execute_sql(self: Any, result_type: Any = None, *args: Any, **kwargs: Any) -> Any:
        try:
            sql, params = self.as_sql()
            if not sql:
                raise EmptyResultSet
        except EmptyResultSet:
            return None
        events.append(("sql", sql, tuple(params)))
        answer = answers.pop(0)
        return None if result_type == NO_RESULTS else answer

    fake = SimpleNamespace(atomic=atomic, mark_for_rollback_on_error=mark_for_rollback_on_error)
    saved = (deletion.transaction, query_module.transaction, SQLCompiler.execute_sql)
    deletion.transaction = fake
    query_module.transaction = fake
    SQLCompiler.execute_sql = execute_sql
    try:
        yield
    finally:
        deletion.transaction, query_module.transaction, SQLCompiler.execute_sql = saved


def django_delete(
    case: str,
    alias: str,
    scenario: str,
    variant: str = "postgresql",
    *,
    answers: list[Any] | None = None,
) -> DeleteEvents:
    """Django's collect, then ``Collector.delete()``, under ``scenario``'s receivers."""
    events: Sink = []
    answers = list(ANSWERS[case, variant] if answers is None else answers)
    with SCENARIOS[scenario](events):
        run = django_collect(case, alias, variant)
        if run.error is not None:
            raise AssertionError(f"Django could not collect {case}: {run.error!r}")
        error = None
        result = None
        with (
            compile_scope(alias, WRAPPERS[variant](alias), autocommit=True),
            _recorded_django_io(events, answers),
        ):
            try:
                result = run.collector.delete()
            except Exception as exc:
                error = type(exc).__name__
    if answers:
        raise AssertionError(f"Django left scripted answers over: {answers}")
    return DeleteEvents(events, _describe(result), error)


def signal_events(events: DeleteEvents) -> list[tuple[Any, ...]]:
    return [event for event in events.events if event[0] == "signal"]


def signal_senders(events: DeleteEvents) -> set[str]:
    return {event[2] for event in signal_events(events)}


def identifier_quotes(events: DeleteEvents) -> set[str]:
    """The identifier quote characters (``"`` PostgreSQL, a backtick MySQL) of the statements."""
    return {
        quote
        for event in events.events
        if event[0] == "sql"
        for quote in ('"', "`")
        if quote in event[1]
    }


__all__ = [
    "ANSWERS",
    "SCENARIOS",
    "SCENARIO_NAMES",
    "WRAPPERS",
    "DeleteEvents",
    "django_delete",
    "identifier_quotes",
    "our_delete",
    "signal_events",
    "signal_senders",
]
