"""Who writes ``last_login``: Django's receiver of ``user_logged_in``, or ``asyncopation.auth.alogin()`` (ADR-0026
Decision 4).

``AppConfig.ready()`` puts :func:`update_last_login` in the place of Django's receiver. It calls Django's, unless our
``alogin()`` is around it: then it sets the time and leaves the write to that.
"""

from __future__ import annotations

import contextlib
from collections.abc import Generator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from django.apps import apps
from django.contrib.auth import alogin, get_user_model
from django.contrib.auth.signals import user_logged_in
from django.db.models.query_utils import DeferredAttribute
from django.utils import timezone
from django.utils.functional import LazyObject

__all__ = ["behind_lazy", "django_s_alogin", "left_to_us", "receive_logins", "update_last_login"]

_UID = "update_last_login"  # of Django's receiver: a project disconnects it by this name


@dataclass
class _Left:
    users: list[Any] = field(default_factory=list)
    is_open: bool = True


# An object and not the user: the receiver runs in a thread, in a copy of the Context.
_left: ContextVar[_Left | None] = ContextVar("asyncopation_last_login", default=None)


def behind_lazy(user: Any) -> Any:
    """The user itself for a ``SimpleLazyObject`` such as ``request.user``, which Django saves through the proxy."""
    if not issubclass(type(user), LazyObject):
        return user
    _ = user.pk  # loads it, as the first line of Django's login does
    return user._wrapped


async def django_s_alogin(request: Any, user: Any, backend: str | None) -> None:
    await alogin(request, user, backend)


@contextlib.contextmanager
def left_to_us() -> Generator[list[Any]]:
    """The users that log in inside the block, for the caller to save afterwards. A task that is started inside and
    outlives it writes for itself again."""
    left = _Left()
    token = _left.set(left)
    try:
        yield left.users
    finally:
        left.is_open = False
        _left.reset(token)


def update_last_login(sender: Any, user: Any, **kwargs: Any) -> None:
    left = _left.get()
    if left is None or not left.is_open:
        from django.contrib.auth.models import update_last_login as django_s

        django_s(sender, user, **kwargs)
        return
    user.last_login = timezone.now()
    left.users.append(behind_lazy(user))


def receive_logins() -> None:
    """For ``AppConfig.ready()``. The auth app connects its receiver under the same name: when it is ready later, it
    finds ours there and leaves it. When it was ready before, ours comes only if Django's is still connected."""
    names = [config.name for config in apps.get_app_configs()]
    if "django.contrib.auth" not in names:
        return
    if not isinstance(getattr(get_user_model(), "last_login", None), DeferredAttribute):
        return
    signal: Any = user_logged_in
    is_later = names.index("django.contrib.auth") > names.index("asyncopation")
    if is_later or signal.disconnect(dispatch_uid=_UID):
        signal.connect(update_last_login, dispatch_uid=_UID)
