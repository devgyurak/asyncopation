"""Django's error for a broken transaction, the one name of ``django.db.transaction`` we use.

Everything else in ``django.db.transaction`` is Django's *sync* transaction machinery and stays
banned (guards A101/A102). ``asyncopation`` raises this exact type when a pinned connection's
transaction is broken (a statement was cancelled inside it, ADR-0001 Decision 6c), by the
``async_atomic`` rollback gate and a marked or broken block exit (ADR-0011 Decisions 7 and 8), and
when the pinned executor gave up waiting for another task's stream close while being cancelled
(``PinnedExecutor.close_streams()``, ADR-0001 Decision 7 (2)), so code that already catches
Django's exception keeps working.
"""

from __future__ import annotations

from django.db.transaction import TransactionManagementError

__all__ = ["TransactionManagementError"]
