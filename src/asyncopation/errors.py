"""Public exceptions that asyncopation raises itself (not mapped driver errors: see ``drivers``).

This module imports nothing, so ``import asyncopation`` can expose these names without loading
Django or a database driver (an import-linter contract keeps it that way).
"""

from __future__ import annotations

__all__ = [
    "ConcurrentQueryError",
    "SyncEvaluationError",
    "TransactionEscapeError",
    "TransactionEscapeWarning",
]


class ConcurrentQueryError(RuntimeError):
    """A connection pinned to one task was used in a way that would corrupt it (ADR-0001).

    Raised for use from a task other than the owner, re-entrant use while a statement or stream is
    in flight, and any use after the pinned block exited. A ``RuntimeError``, not a ``DatabaseError``:
    retry loops that catch database errors must not swallow a programmer error.
    """


class SyncEvaluationError(RuntimeError):
    """A synchronous QuerySet evaluator was called on an ``aq()`` wrapper (ADR-0006).

    ``list(aq(qs))``, ``aq(qs).get()``, ``len(aq(qs))`` and the other synchronous evaluators would
    run blocking database I/O, so the wrapper refuses them and names the ``a*`` method to await.
    ``aprefetch_related_objects()`` raises it for a QuerySet of Django's own too, when reading its objects
    would run a query (ADR-0010 Decision 6).
    """


class TransactionEscapeError(RuntimeError):
    """Django's own connection was about to write, or to lock rows, inside an open ``async_atomic`` block (ADR-0016).

    ``obj.asave()``, ``objects.acreate()``, ``book.tags.aadd()`` and synchronous code run there, outside the
    transaction. In a test that rolls back also: synchronous code was about to load or delete a stored session of
    ``asyncopation.sessions.db``, which that connection does not see (ADR-0026). Raised before the statement is sent.
    ``allow_django_connection()`` permits it. A ``RuntimeError``, not a ``DatabaseError``, for the reason given at
    ``ConcurrentQueryError``.
    """


class TransactionEscapeWarning(RuntimeWarning):
    """Django's own connection read a table inside an open ``async_atomic`` block (ADR-0016): it does not see what
    the block wrote. As an error (``warnings.filterwarnings("error", category=...)``) it is raised at the ``await``
    that caused it, which the warning cannot point at: the read runs in a thread.
    """
