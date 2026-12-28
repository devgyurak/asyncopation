"""Authentication on Asyncopation's connections (ADR-0026): :func:`alogin`, and in ``asyncopation.auth.backends`` the
``ModelBackend`` for ``AUTHENTICATION_BACKENDS``. Importing this package imports no model."""

from __future__ import annotations

from asyncopation.auth.login import alogin

__all__ = ["alogin"]
