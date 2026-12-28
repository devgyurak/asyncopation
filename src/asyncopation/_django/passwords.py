"""Hashes of passwords, made in a thread (ADR-0026 Decision 3).

A hash is about 0.4 s of work for the CPU, so the event loop must not do it. The maintainer allowed this thread on
2026-12-28; it runs no query. Only ``asyncopation.auth.backends`` may import this module (import-linter), and no other
one may import Django's hashers (guard A107).
"""

# Ported from django/contrib/auth/base_user.py::AbstractBaseUser.acheck_password @ 6.1.4
# Changes: an outdated hash is made again in the thread of the request, where Django blocks the event loop, and saved by the caller.

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from django.contrib.auth import (
    acheck_password_with_timing_attack_mitigation,  # ty: ignore[missing-module-member] - missing from django-types
)
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.hashers import acheck_password  # ty: ignore[missing-module-member] - missing from django-types
from django.views.decorators.debug import sensitive_variables

from asyncopation._django.threads import as_django_runs_it

__all__ = ["is_password_of"]

_user: Any = AbstractBaseUser


@sensitive_variables("password")
async def is_password_of(
    user: Any, password: str, save_password: Callable[[Any], Awaitable[None]]
) -> bool:
    """Whether ``password`` is the one of ``user``. For ``None`` it costs a hash as well, so that the time does not tell
    whether the user exists. A model with an ``acheck_password()`` of its own is asked. ``save_password`` saves
    the user when the hash was outdated."""
    if user is None or type(user).acheck_password is not _user.acheck_password:
        checked: bool | None = await acheck_password_with_timing_attack_mitigation(user, password)
        return bool(checked)

    @sensitive_variables("raw_password")
    async def setter(raw_password: str) -> None:
        # Without an argument: asgiref's frames would show it in an error report.
        @sensitive_variables("raw_password")
        def make_it_again() -> None:
            user.set_password(raw_password)

        await as_django_runs_it(make_it_again)()
        # Password hash upgrades shouldn't be considered password changes.
        user._password = None
        await save_password(user)

    is_correct: bool = await acheck_password(password, user.password, setter)
    return is_correct
