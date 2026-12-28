"""``AUTHENTICATION_BACKENDS = ["asyncopation.auth.backends.ModelBackend", ...]``: Django's ``ModelBackend``, whose async
methods run on our connections (ADR-0026 Decisions 1, 3 and 5).

Importing this module imports the models of ``django.contrib.auth``, as Django's own does. Every session names the
backend of its login by this path, so the class must not move.
"""

# Ported from django/contrib/auth/backends.py::ModelBackend.aauthenticate, ModelBackend._aget_permissions, ModelBackend.aget_user @ 6.1.4
# Changes: `aq()` instead of Django's managers; the user model is looked up at each call; the password is checked by
# `_django.passwords`, whose new hash is saved with `asave()`; a user model that `asave()` refuses is refused at the start.

from __future__ import annotations

from typing import Any

from asyncopation._django.auth_backend import (
    DjangoModelBackend,
    Permission,
    get_user_model,
    has_own_natural_key,
    sensitive_variables,
)
from asyncopation._django.passwords import is_password_of
from asyncopation.query import aq
from asyncopation.writes.api import asave, refuse_model

__all__ = ["ModelBackend"]


async def _save_password(user: Any) -> None:
    await asave(user, update_fields=["password"])


class ModelBackend(DjangoModelBackend):
    """Django's ``ModelBackend``. Its synchronous methods, for the admin and synchronous views, are Django's."""

    @sensitive_variables("password")
    async def aauthenticate(
        self, request: Any, username: Any = None, password: Any = None, **kwargs: Any
    ) -> Any:
        model = get_user_model()
        if username is None:
            username = kwargs.get(model.USERNAME_FIELD)
        if username is None or password is None:
            return None
        # Now, and not only for a user whose hash is outdated.
        refuse_model(model, "aauthenticate()")
        manager = model._default_manager
        try:
            if has_own_natural_key(manager):
                user = await manager.aget_by_natural_key(username)
            else:
                user = await aq(manager).aget(**{model.USERNAME_FIELD: username})
        except model.DoesNotExist:
            user = None
        if await is_password_of(user, password, _save_password) and self.user_can_authenticate(
            user
        ):
            return user
        return None

    async def aget_user(self, user_id: Any) -> Any:
        model = get_user_model()
        try:
            user = await aq(model._default_manager).aget(pk=user_id)
        except model.DoesNotExist:
            return None
        return user if self.user_can_authenticate(user) else None

    async def _aget_permissions(self, user_obj: Any, obj: Any, from_name: str) -> set[str]:
        """See _get_permissions()."""
        if not user_obj.is_active or user_obj.is_anonymous or obj is not None:
            return set()
        perm_cache_name = f"_{from_name}_perm_cache"
        if not hasattr(user_obj, perm_cache_name):
            if user_obj.is_superuser:
                perms = Permission.objects.all()
            else:
                perms = getattr(self, f"_get_{from_name}_permissions")(user_obj)
            perms = perms.values_list("content_type__app_label", "codename").order_by()
            found = {f"{label}.{codename}" for label, codename in await aq(perms).alist()}
            setattr(user_obj, perm_cache_name, found)
        cached: set[str] = getattr(user_obj, perm_cache_name)
        return cached
