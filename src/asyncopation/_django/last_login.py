"""Who writes ``last_login``: Django's receiver of ``user_logged_in``, or ``asyncopation.auth.alogin()`` (ADR-0026
Decision 4).

Each ``alogin()`` looks for Django's receiver and puts :func:`update_last_login` in its place. It calls Django's, unless it is
asked about the login of an ``alogin()`` of ours: then it sets the time and leaves the write to that.
"""

from __future__ import annotations

import contextlib
import weakref
from collections.abc import Generator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from django.apps import apps
from django.contrib.auth import alogin
from django.contrib.auth.signals import user_logged_in
from django.db.models import Model
from django.utils import timezone
from django.utils.functional import LazyObject

__all__ = [
    "behind_lazy",
    "django_s_alogin",
    "is_a_model",
    "left_to_us",
    "take_the_place_of_django_s",
    "update_last_login",
]


@dataclass
class _Left:
    """``call``: ``"running"``, then ``"done"``, or ``"failed"`` after an error or a cancel that came before the
    receiver, which its thread may still call."""

    user: Any
    request: Any
    call: str = "running"
    users: list[Any] = field(default_factory=list)

    def is_about(self, user: Any, request: Any) -> bool:
        """Not another login that runs in the same Context: of a receiver, or of a task that was started meanwhile."""
        return user is self.user and request is self.request


# An object and not the user: the receiver runs in a thread, in a copy of the Context.
_left: ContextVar[_Left | None] = ContextVar("asyncopation_last_login", default=None)


def behind_lazy(user: Any) -> Any:
    """The user itself for a ``SimpleLazyObject`` such as ``request.user``, which Django saves through the proxy."""
    while issubclass(type(user), LazyObject):
        _ = user.pk  # loads it, as the first line of Django's login does
        user = user._wrapped
    return user


def is_a_model(user: Any) -> bool:
    """Not ``None`` and not ``AnonymousUser``: Django's login has the better error for these."""
    return isinstance(user, Model)


async def django_s_alogin(request: Any, user: Any, backend: str | None) -> None:
    await alogin(request, user, backend)


@contextlib.contextmanager
def left_to_us(user: Any, request: Any) -> Generator[list[Any]]:
    """Around the login of ``user`` in ``request``: holds the user when Django's receiver would have written, for the
    caller to save afterwards. Every other login inside the block writes for itself."""
    left = _Left(user, request)
    token = _left.set(left)
    try:
        yield left.users
    except BaseException:
        left.call = "done" if left.users else "failed"
        raise
    else:
        left.call = "done"
    finally:
        _left.reset(token)


def update_last_login(sender: Any, user: Any, **kwargs: Any) -> None:
    left = _left.get()
    if left is not None and not left.is_about(user, kwargs.get("request")):
        left = None
    if left is not None and left.call == "running":
        user.last_login = timezone.now()
        left.users.append(behind_lazy(user))
        return
    if left is not None and left.call == "failed":
        # A cancel does not stop the thread of the receivers. The login is over, and so is its block, perhaps: Django's
        # receiver would write what was rolled back. We take it to come once, so what follows is another login. Two limits:
        # a project that connects Django's receiver a second time, and an error or a cancel after which it never comes.
        # Then the first later `login()` of Django's with this user object and this request, in a task that was started
        # meanwhile, is not written. An `alogin()` of ours is.
        left.call = "done"
        return
    from django.contrib.auth.models import update_last_login as django_s

    django_s(sender, user, **kwargs)


def take_the_place_of_django_s() -> None:
    """Exchanges Django's receiver where it stands, so that the order of the receivers stays. Not when the project has
    disconnected it or has put its own there, which may have the name of Django's (``functools.wraps``)."""
    if not apps.is_installed("django.contrib.auth"):
        return  # its models cannot be imported
    from django.contrib.auth.models import update_last_login as django_s

    signal: Any = user_logged_in
    with signal.lock:
        for position, (key, receiver, *rest) in enumerate(signal.receivers):
            function = receiver() if isinstance(receiver, weakref.ReferenceType) else receiver
            if function is django_s:
                signal.receivers[position] = (key, weakref.ref(update_last_login), *rest)
                signal.sender_receivers_cache.clear()
