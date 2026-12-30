"""``SESSION_ENGINE = "asyncopation.sessions.db"``: Django's database sessions, with async methods that run on our
connections (ADR-0026 Decisions 1 and 6).

The rows, the cookies and the session data are Django's, so a project can change to this engine and back while its
sessions go on. The synchronous methods are Django's too, but a test that rolls back refuses their load and
delete. The class must keep the name ``SessionStore``: the salt of the signature contains it. It has no ``__init__``, so that the middleware
creates it on the event loop.
"""

# Ported from django/contrib/sessions/backends/db.py::SessionStore._aget_session_from_db, SessionStore.aexists, SessionStore.asave, SessionStore.adelete, SessionStore.aclear_expired @ 6.1.4
# Changes: `aq()`, `asave()`, `adelete()` and `async_atomic()` instead of Django's manager and its `sync_to_async`.

from __future__ import annotations

import logging
from typing import Any

from django.core.exceptions import SuspiciousOperation
from django.db import DatabaseError, IntegrityError

from asyncopation._django.save import write_alias
from asyncopation._django.sessions import (
    CreateError,
    DjangoSessionStore,
    UpdateError,
    refuse_async_init_receivers,
    saves_on_the_loop,
    timezone,
)
from asyncopation.connection.django_guard import refuse_session_use
from asyncopation.deletion import adelete
from asyncopation.drivers import passwords
from asyncopation.query import aq
from asyncopation.transaction import async_atomic
from asyncopation.writes import asave
from asyncopation.writes.api import refuse_model

__all__ = ["SessionStore"]


@saves_on_the_loop
class SessionStore(DjangoSessionStore):
    """Django's ``SessionStore`` of ``django.contrib.sessions.backends.db``. A subclass that overrides a synchronous
    method, ``create_model_instance()`` for example, defines the async one beside it."""

    def _get_session_from_db(self) -> Any:
        refuse_session_use(self.model.objects, "load")
        return super()._get_session_from_db()

    def delete(self, session_key: str | None = None) -> None:
        if session_key is not None or self.session_key is not None:
            refuse_session_use(self.model.objects, "delete")
        super().delete(session_key)

    async def _aget_session_from_db(self) -> Any:
        refuse_async_init_receivers(self.model)
        try:
            return await aq(self.model.objects).aget(
                session_key=self.session_key, expire_date__gt=timezone.now()
            )
        except (self.model.DoesNotExist, SuspiciousOperation) as e:
            if isinstance(e, SuspiciousOperation):
                logger = logging.getLogger(f"django.security.{e.__class__.__name__}")
                summary = passwords.password_error_summary(e)
                logger.warning(summary if summary is not None else str(e))
            self._session_key = None

    async def aexists(self, session_key: str) -> bool:
        return await aq(self.model.objects.filter(session_key=session_key)).aexists()

    def _refuse_to_save(self) -> None:
        """What ``asave()`` of the row raises, before the session gets a key: a later save would otherwise update a row
        that does not exist."""
        refuse_async_init_receivers(self.model)
        refuse_model(self.model, "asave()")

    async def acreate(self) -> None:
        self._refuse_to_save()
        await super().acreate()

    async def asave(self, must_create: bool = False) -> None:
        """See save(). A block of its own, so a savepoint inside an open ``async_atomic()``."""
        self._refuse_to_save()
        if self.session_key is None:
            return await self.acreate()
        data = await self._aget_session(no_load=must_create)
        obj = await self.acreate_model_instance(data)
        using = write_alias(self.model, obj)
        try:
            async with async_atomic(using=using):
                await asave(
                    obj, force_insert=must_create, force_update=not must_create, using=using
                )
        except IntegrityError as e:
            if must_create:
                raise CreateError from e
            raise
        except DatabaseError as e:
            if not must_create:
                raise UpdateError from e
            raise

    async def adelete(self, session_key: str | None = None) -> None:
        if session_key is None:
            if self.session_key is None:
                return
            session_key = self.session_key
        refuse_async_init_receivers(self.model)
        try:
            obj = await aq(self.model.objects).aget(session_key=session_key)
            await adelete(obj)
        except self.model.DoesNotExist:
            pass

    @classmethod
    async def aclear_expired(cls) -> None:
        model = cls.get_model_class()
        refuse_async_init_receivers(model)
        await aq(model.objects.filter(expire_date__lt=timezone.now())).adelete()
