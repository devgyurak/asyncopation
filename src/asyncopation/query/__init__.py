"""Layer 7 - public facade: ``aq()``, the ``aobjects`` descriptor and evaluation methods.

QuerySet building stays Django's (lazy, no I/O). ``aq()`` wraps any QuerySet or Manager by
composition and only adds async evaluation (ADR-0006); execution is delegated to
``asyncopation.engine``.
"""

from asyncopation.query.model import AsyncModel
from asyncopation.query.objects import AsyncObjects
from asyncopation.query.queryset import AsyncQuerySet, aq, aq_base
from asyncopation.query.refresh import arefresh_from_db

__all__ = ["AsyncModel", "AsyncObjects", "AsyncQuerySet", "aq", "aq_base", "arefresh_from_db"]
